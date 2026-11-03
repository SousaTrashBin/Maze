package maze.facts;

import com.github.javaparser.JavaParser;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.resolution.declarations.ResolvedReferenceTypeDeclaration;
import com.github.javaparser.resolution.model.SymbolReference;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.CombinedTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.JavaParserTypeSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.ReflectionTypeSolver;
import java.nio.file.Path;
import java.util.Set;

/** Service-owned declarations and project-local source resolution. */
final class JavaParserFactory {
  private static final ParserConfiguration.LanguageLevel DEFAULT_LANGUAGE_LEVEL =
      ParserConfiguration.LanguageLevel.JAVA_21;

  private JavaParserFactory() {}

  static JavaParser create(JavaSourceInputs inputs) throws Exception {
    CombinedTypeSolver solver = new CombinedTypeSolver(new ReflectionTypeSolver(true));
    var config =
        new ParserConfiguration()
            .setLanguageLevel(DEFAULT_LANGUAGE_LEVEL)
            .setSymbolResolver(new JavaSymbolSolver(solver));
    // Resolve only JDK classes and captured project-local sources.
    Set<Path> ownedSources = new java.util.HashSet<>(inputs.sourceFiles());
    ownedSources.addAll(inputs.resolutionFiles());
    for (Path path : inputs.sourceRoots()) {
      solver.add(new OwnedSourceTypeSolver(path, ownedSources, config));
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
