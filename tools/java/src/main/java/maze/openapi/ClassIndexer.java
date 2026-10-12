package maze.openapi;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Set;
import java.util.TreeSet;
import java.util.jar.JarFile;
import org.jboss.jandex.IndexView;
import org.jboss.jandex.Indexer;

/** Indexes bytecode streams without class loading or executing target code. */
final class ClassIndexer {
  private static final String CLASS_SUFFIX = ".class";
  private static final String MODULE_DESCRIPTOR = "module-info.class";
  private static final String VERSIONED_ENTRY_PREFIX = "META-INF/versions/";

  record OwnedIndex(IndexView index, Set<String> applicationClasses) {}

  private final Indexer indexer = new Indexer();
  private final Set<String> applicationClasses = new TreeSet<>();
  private final Set<String> indexedClasses = new TreeSet<>();

  private ClassIndexer() {}

  static OwnedIndex index(OpenApiInputs inputs) throws IOException {
    ClassIndexer scanner = new ClassIndexer();
    for (int index = 0; index < inputs.paths().size(); index++) {
      Path input = inputs.paths().get(index);
      boolean application = index < inputs.applicationInputCount();
      if (Files.isDirectory(input)) scanner.indexDirectory(input, application);
      else scanner.indexJar(input, application);
    }
    if (scanner.applicationClasses.isEmpty()) {
      throw new IllegalArgumentException("No application classes to scan");
    }
    // Retain lexical ordering for the SmallRye configuration as in the original helper.
    return new OwnedIndex(scanner.indexer.complete(), scanner.applicationClasses);
  }

  private void indexDirectory(Path input, boolean application) throws IOException {
    try (var paths = Files.walk(input)) {
      for (Path file :
          paths
              .filter(
                  p ->
                      p.toString().endsWith(CLASS_SUFFIX)
                          && !p.getFileName().toString().equals(MODULE_DESCRIPTOR))
              .sorted()
              .toList()) {
        try (InputStream stream = Files.newInputStream(file)) {
          indexClass(stream, application);
        }
      }
    }
  }

  private void indexJar(Path input, boolean application) throws IOException {
    try (JarFile jar = new JarFile(input.toFile())) {
      for (var entry : jar.stream().filter(e -> e.getName().endsWith(CLASS_SUFFIX)).toList()) {
        // Versioned entries need an explicit effective-JDK selection; reject them.
        if (entry.getName().startsWith(VERSIONED_ENTRY_PREFIX)) {
          throw new IllegalArgumentException("Multi-release jars are unsupported");
        }
        if (entry.getName().equals(MODULE_DESCRIPTOR)) continue;
        try (InputStream stream = jar.getInputStream(entry)) {
          indexClass(stream, application);
        }
      }
    }
  }

  private void indexClass(InputStream stream, boolean application) throws IOException {
    String name = indexer.indexWithSummary(stream).name().toString();
    if (!indexedClasses.add(name)) {
      throw new IllegalArgumentException("Duplicate indexed class: " + name);
    }
    if (application) applicationClasses.add(name);
  }
}
