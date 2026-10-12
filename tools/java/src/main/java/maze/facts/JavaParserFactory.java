package maze.facts;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.resolution.declarations.ResolvedReferenceTypeDeclaration;
import com.github.javaparser.resolution.model.SymbolReference;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.CombinedTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JarTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JavaParserTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.ReflectionTypeSolver;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.Set;

/** Service-owned source and ordered dependency solvers; target classes are never loaded. */
final class JavaParserFactory {
  private static final ParserConfiguration.LanguageLevel DEFAULT_LANGUAGE_LEVEL =
      ParserConfiguration.LanguageLevel.JAVA_21;
  private static final String MODULE_DESCRIPTOR = "module-info";

  private JavaParserFactory() {}

  static JavaParser create(JavaSourceInputs inputs) throws Exception {
    CombinedTypeSolver solver = new CombinedTypeSolver(new ReflectionTypeSolver(true));
    var config =
        new ParserConfiguration()
            .setLanguageLevel(DEFAULT_LANGUAGE_LEVEL)
            .setSymbolResolver(new JavaSymbolSolver(solver));
    // JDK first, then service-local source, then the explicit ordered dependency classpath.
    Set<Path> ownedSources = Set.copyOf(inputs.sourceFiles());
    for (Path path : inputs.sourceRoots()) {
      solver.add(new OwnedSourceTypeSolver(path, ownedSources, config));
    }
    Set<String> dependencyClasses = new HashSet<>();
    for (Path path : inputs.dependencies()) {
      JarTypeSolver jar = new JarTypeSolver(path);
      for (String name : jar.getKnownClasses()) {
        if (name.equals(MODULE_DESCRIPTOR)) continue;
        if (!dependencyClasses.add(name))
          throw new IllegalArgumentException("Ambiguous dependency class: " + name);
      }
      solver.add(jar);
      // Decode class structure now so damaged bytecode cannot become source uncertainty.
      for (String name : jar.getKnownClasses())
        if (!name.equals(MODULE_DESCRIPTOR)) jar.solveType(name);
    }
    return new JavaParser(config);
  }

  private static final class OwnedSourceTypeSolver extends JavaParserTypeSolver {
    private final Set<Path> ownedSources;

    private OwnedSourceTypeSolver(
        Path sourceRoot, Set<Path> ownedSources, ParserConfiguration config) {
      super(sourceRoot, config);
      this.ownedSources = ownedSources;
    }

    @Override
    public SymbolReference<ResolvedReferenceTypeDeclaration> tryToSolveType(String name) {
      var result = super.tryToSolveType(name);
      if (result.isSolved()) {
        var source =
            result
                .getCorrespondingDeclaration()
                .toAst()
                .flatMap(Node::findCompilationUnit)
                .flatMap(CompilationUnit::getStorage)
                .map(storage -> storage.getPath().toAbsolutePath().normalize());
        if (source.isEmpty() || !ownedSources.contains(source.get()))
          return SymbolReference.unsolved();
      }
      return result;
    }
  }
}
