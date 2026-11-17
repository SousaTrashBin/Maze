package maze.facts;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.google.gson.GsonBuilder;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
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
            file, AstValues.line(method), owner.get(), method.getNameAsString(),
            method.getParameters().size(), signature));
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

  public static String toJson(String[] args) throws Exception {
    return new GsonBuilder().serializeNulls().create().toJson(analyze(args));
  }
}
