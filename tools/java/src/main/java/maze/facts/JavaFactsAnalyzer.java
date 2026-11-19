package maze.facts;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.google.gson.GsonBuilder;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.StringJoiner;

/** Coordinates parsing and independent extractors, preserving the JSON protocol. */
public final class JavaFactsAnalyzer {
  private JavaFactsAnalyzer() {}

  private static FactDocument analyze(String[] args) throws Exception {
    JavaSourceInputs inputs = JavaSourceInputs.read(args);
    JavaParser parser = JavaParserFactory.create(inputs);
    FactDocument facts = new FactDocument();
    Set<String> sourceClasses = new HashSet<>();
    var units = new LinkedHashMap<Path, CompilationUnit>();
    for (Path path : inputs.sourceFiles()) {
      String file = inputs.root().relativize(path).toString().replace('\\', '/');
      var result = parser.parse(path);
      SourceSizeExtractor.extract(file, result.getResult().orElse(null), result.isSuccessful(), facts);
      if (!result.isSuccessful() || result.getResult().isEmpty()) {
        facts.dtos.add(new FactDocument.ParseProblem(file, 1, "JavaParser could not parse source"));
        continue;
      }
      units.put(path, result.getResult().get());
    }
    for (CompilationUnit unit : units.values()) {
      for (TypeDeclaration<?> declaration : unit.findAll(TypeDeclaration.class)) {
        var name = declaration.getFullyQualifiedName();
        if (name.isPresent() && !sourceClasses.add(name.get()))
          throw new IllegalArgumentException("Ambiguous source class: " + name.get());
      }
    }
    // Only calls to source-declared method names are resolved; library calls cannot extend
    // an in-service operation flow and resolving them is the expensive part.
    Set<String> sourceMethodNames = new HashSet<>();
    for (CompilationUnit unit : units.values())
      for (MethodDeclaration method : unit.findAll(MethodDeclaration.class))
        sourceMethodNames.add(method.getNameAsString());
    Map<TypeDeclaration<?>, List<String>> supertypes = new HashMap<>();
    for (var entry : units.entrySet()) {
      String file = inputs.root().relativize(entry.getKey()).toString().replace('\\', '/');
      CompilationUnit unit = entry.getValue();
      for (MethodDeclaration method : unit.findAll(MethodDeclaration.class)) {
        if (!(method.getParentNode().orElse(null) instanceof TypeDeclaration<?> declaring))
          continue;
        var owner = declaring.getFullyQualifiedName();
        if (owner.isEmpty()) continue;
        String signature = null;
        try {
          StringJoiner parameters = new StringJoiner(",", method.getNameAsString() + "(", ")");
          for (var parameter : method.getParameters())
            parameters.add(parameter.getType().resolve().erasure().describe()
                + (parameter.isVarArgs() ? "[]" : ""));
          signature = parameters.toString();
        } catch (RuntimeException unresolved) {
          // Unresolved parameter types retain method ownership without guessing a signature.
        }
        facts.sourceMethods.add(new FactDocument.SourceMethod(
            file, AstValues.line(method), method.getEnd().map(end -> end.line).orElse(AstValues.line(method)),
            owner.get(), method.getNameAsString(), method.getParameters().size(), signature,
            resolvedCalls(method, owner.get(), sourceMethodNames),
            supertypes.computeIfAbsent(declaring, JavaFactsAnalyzer::ancestors)));
      }
      MessagingExtractor.messaging(unit, file, facts.messages);
      HttpDeclarationExtractor.extract(unit, file, facts, inputs, List.copyOf(units.values()));
      HttpCallExtractor.extract(unit, file, facts, List.copyOf(units.values()));
      HttpServiceInterfaceExtractor.extract(unit, file, facts);
      GrpcCallExtractor.extract(unit, file, facts, sourceClasses);
      GrpcBindingExtractor.extract(unit, file, facts, sourceClasses);
      DtoExtractor.extract(unit, file, facts);
    }
    return facts;
  }

  /**
   * Callees as "declaring.Type#name/argumentCount". Full resolution needs every argument type;
   * library types (e.g. Spring) are not solver inputs, so on failure the receiver's source type,
   * or the enclosing type for unqualified/this calls, names the callee by argument count.
   */
  private static List<String> resolvedCalls(
      MethodDeclaration method, String enclosing, Set<String> sourceNames) {
    Set<String> calls = new java.util.TreeSet<>();
    for (MethodCallExpr call : method.findAll(MethodCallExpr.class)) {
      if (!sourceNames.contains(call.getNameAsString())) continue;
      try {
        var resolved = call.resolve();
        calls.add(resolved.declaringType().getQualifiedName() + "#" + resolved.getName() + "/"
            + resolved.getNumberOfParams());
        continue;
      } catch (RuntimeException unresolved) {
        // Fall back to the receiver type below.
      }
      String type = null;
      var scope = call.getScope();
      if (scope.isEmpty() || scope.get().isThisExpr()) {
        type = enclosing;
      } else {
        try {
          var receiver = scope.get().calculateResolvedType();
          if (receiver.isReferenceType()) type = receiver.asReferenceType().getQualifiedName();
        } catch (RuntimeException unresolved) {
          // Unknown receivers leave the edge out; callers treat missing edges as unknown flow.
        }
      }
      if (type != null)
        calls.add(type + "#" + call.getNameAsString() + "/" + call.getArguments().size());
    }
    return new ArrayList<>(calls);
  }

  /** Qualified ancestors of a declared type, for interface/superclass dispatch. */
  private static List<String> ancestors(TypeDeclaration<?> declaring) {
    Set<String> names = new java.util.TreeSet<>();
    try {
      for (var ancestor : declaring.resolve().getAllAncestors())
        names.add(ancestor.getQualifiedName());
    } catch (RuntimeException unresolved) {
      if (declaring instanceof com.github.javaparser.ast.body.ClassOrInterfaceDeclaration type) {
        for (var reference : type.getImplementedTypes()) {
          try { names.add(reference.resolve().asReferenceType().getQualifiedName()); }
          catch (RuntimeException ignored) { /* unresolved supertype stays unknown */ }
        }
        for (var reference : type.getExtendedTypes()) {
          try { names.add(reference.resolve().asReferenceType().getQualifiedName()); }
          catch (RuntimeException ignored) { /* unresolved supertype stays unknown */ }
        }
      }
    }
    names.remove("java.lang.Object");
    return new ArrayList<>(names);
  }

  public static String toJson(String[] args) throws Exception {
    return new GsonBuilder().serializeNulls().create().toJson(analyze(args));
  }
}
