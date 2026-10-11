package maze.facts;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.google.gson.GsonBuilder;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.Set;

/** Coordinates parsing and independent extractors, preserving the JSON protocol. */
public final class JavaFactsAnalyzer {
  private JavaFactsAnalyzer() {}

  private static FactDocument analyze(String[] args) throws Exception {
    JavaSourceInputs inputs = JavaSourceInputs.read(args);
    JavaParser parser = JavaParserFactory.create(inputs);
    FactDocument facts = new FactDocument();
    Set<String> sourceClasses = new HashSet<>();
    for (Path path : inputs.sourceFiles()) {
      String file = inputs.root().relativize(path).toString().replace('\\', '/');
      var result = parser.parse(path);
      if (!result.isSuccessful() || result.getResult().isEmpty()) {
        facts.dtos.add(new FactDocument.ParseProblem(file, 1, "JavaParser could not parse source"));
        continue;
      }
      CompilationUnit unit = result.getResult().get();
      for (TypeDeclaration<?> declaration : unit.findAll(TypeDeclaration.class)) {
        var name = declaration.getFullyQualifiedName();
        if (name.isPresent() && !sourceClasses.add(name.get()))
          throw new IllegalArgumentException("Ambiguous source class: " + name.get());
      }
      MessagingExtractor.messaging(unit, file, facts.messages);
      HttpDeclarationExtractor.extract(unit, file, facts);
      HttpCallExtractor.extract(unit, file, facts);
      DtoExtractor.extract(unit, file, facts);
    }
    return facts;
  }

  public static String toJson(String[] args) throws Exception {
    return new GsonBuilder().serializeNulls().create().toJson(analyze(args));
  }
}
