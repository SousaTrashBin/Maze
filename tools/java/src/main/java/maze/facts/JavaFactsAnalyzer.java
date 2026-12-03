package maze.facts;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.stmt.Statement;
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
    // Resolve source method names only. Library calls cannot extend in-service flow.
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
        List<String> calls = new ArrayList<>();
        List<String> loopCalls = new ArrayList<>();
        resolvedCalls(method, owner.get(), sourceMethodNames, calls, loopCalls);
        int statements = method.getBody()
            .map(body -> body.findAll(Statement.class, statement -> !statement.isBlockStmt()).size())
            .orElse(0);
        facts.sourceMethods.add(new FactDocument.SourceMethod(
            file, AstValues.line(method), method.getEnd().map(end -> end.line).orElse(AstValues.line(method)),
            owner.get(), method.getNameAsString(), method.getParameters().size(), signature,
            calls, loopCalls, statements,
            supertypes.computeIfAbsent(declaring, JavaFactsAnalyzer::ancestors),
            method.getAnnotations().stream().anyMatch(a -> a.getName().getIdentifier().equals("ModelAttribute"))
                // Spring MVC does not run a mapped handler as preparation for other handlers.
                && method.getAnnotations().stream().noneMatch(a -> java.util.Set.of(
                    "RequestMapping", "GetMapping", "PostMapping", "PutMapping", "PatchMapping", "DeleteMapping")
                    .contains(a.getName().getIdentifier()))));
      }
      DataAccessExtractor.extract(unit, file, facts, List.copyOf(units.values()));
      MessagingExtractor.messaging(unit, file, facts.messages);
      HttpDeclarationExtractor.extract(unit, file, facts, inputs, List.copyOf(units.values()));
      HttpCallExtractor.extract(unit, file, facts, List.copyOf(units.values()));
      HttpServiceInterfaceExtractor.extract(unit, file, facts);
      GrpcCallExtractor.extract(unit, file, facts, sourceClasses);
      GrpcBindingExtractor.extract(unit, file, facts, sourceClasses);
      ExternalImplementationExtractor.extract(unit, file, facts, sourceClasses);
      EnergyRemoteExtractor.extract(unit, file, facts, List.copyOf(units.values()));
      DtoExtractor.extract(unit, file, facts);
    }
    return facts;
  }

  /** Record each callee in source order. Unresolved calls use the source receiver and argument count. */
  private static void resolvedCalls(
      MethodDeclaration method, String enclosing, Set<String> sourceNames,
      List<String> calls, List<String> loopCalls) {
    for (MethodCallExpr call : method.findAll(MethodCallExpr.class)) {
      if (!sourceNames.contains(call.getNameAsString())) continue;
      String callee = callee(call, enclosing);
      if (callee == null) continue;
      calls.add(callee);
      // loop_calls feed only the energy profile, so iterating lambdas count as loops here.
      if (HttpCallExtractor.inLoop(call) || HttpCallExtractor.inIteration(call)) loopCalls.add(callee);
    }
  }

  private static String callee(MethodCallExpr call, String enclosing) {
    try {
      var resolved = call.resolve();
      return resolved.declaringType().getQualifiedName() + "#" + resolved.getName() + "/"
          + resolved.getNumberOfParams();
    } catch (RuntimeException unresolved) {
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
    return type == null ? null : type + "#" + call.getNameAsString() + "/" + call.getArguments().size();
  }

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
