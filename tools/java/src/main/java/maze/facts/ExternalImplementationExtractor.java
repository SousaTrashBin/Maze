package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/**
 * Source classes implementing an interface that is not in the source tree, such as one an OpenAPI
 * generator writes at build time. Interfaces are qualified by explicit import or the class's own
 * package; method names and lines let a declared spec bind operations to source handlers.
 */
final class ExternalImplementationExtractor {
  private ExternalImplementationExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts, Set<String> sourceClasses) {
    for (ClassOrInterfaceDeclaration cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
      if (cls.isInterface()) continue;
      List<String> external = new ArrayList<>();
      for (var parent : cls.getImplementedTypes()) {
        String simple = parent.getNameAsString();
        String qualified = parent.getScope().isPresent()
            ? parent.getNameWithScope()
            : unit.getImports().stream()
                .filter(i -> !i.isStatic() && !i.isAsterisk() && i.getName().getIdentifier().equals(simple))
                .map(i -> i.getNameAsString()).findFirst()
                .orElse(unit.getPackageDeclaration().map(p -> p.getNameAsString() + ".").orElse("") + simple);
        if (!sourceClasses.contains(qualified)) external.add(qualified);
      }
      if (external.isEmpty()) continue;
      List<FactDocument.NamedLine> methods = new ArrayList<>();
      for (var method : cls.getMethods())
        if (!method.isStatic() && method.getBegin().isPresent())
          methods.add(new FactDocument.NamedLine(method.getNameAsString(), method.getBegin().get().line));
      facts.externalImplementations.add(new FactDocument.ExternalImplementation(
          file, cls.getBegin().map(p -> p.line).orElse(1),
          cls.getFullyQualifiedName().orElse(cls.getNameAsString()), external, methods));
    }
  }
}
