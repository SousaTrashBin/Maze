package maze.facts;

import com.google.gson.JsonParser;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/** Validated per-service inputs; direct callers retain source-only discovery. */
record JavaSourceInputs(
    Path root, List<Path> sourceRoots, List<Path> sourceFiles, List<Path> resolutionFiles) {
  private static final Set<String> IGNORED_DIRECTORIES =
      Set.of(
          "target",
          "build",
          "tests",
          "test",
          "node_modules",
          "infra",
          "helm",
          "ci",
          "pipeline",
          "docs",
          "scripts",
          "deploy",
          "workloads",
          "__pycache__");

  static JavaSourceInputs read(String[] args) throws Exception {
    Path root = Path.of(args[0]).toRealPath();
    List<Path> sourceRoots = new ArrayList<>();
    List<Path> sourceFiles = new ArrayList<>();
    List<Path> resolutionFiles = new ArrayList<>();
    if (args.length == 2) {
      var input = JsonParser.parseString(Files.readString(Path.of(args[1]))).getAsJsonObject();
      for (var entry : input.getAsJsonArray("source_roots"))
        sourceRoots.add(Path.of(entry.getAsString()).toRealPath());
      for (var entry : input.getAsJsonArray("sources"))
        sourceFiles.add(Path.of(entry.getAsString()).toRealPath());
      Path resolutionRoot = input.has("resolution_root")
          ? Path.of(input.get("resolution_root").getAsString()).toRealPath() : root;
      if (input.has("resolution_sources"))
        for (var entry : input.getAsJsonArray("resolution_sources"))
          resolutionFiles.add(Path.of(entry.getAsString()).toRealPath());
      if (sourceRoots.stream().anyMatch(p -> !p.startsWith(resolutionRoot) || !Files.isDirectory(p))
          || resolutionFiles.stream().anyMatch(p -> !p.startsWith(resolutionRoot) || !Files.isRegularFile(p) || !p.toString().endsWith(".java"))
          || sourceFiles.stream().anyMatch(p -> !p.startsWith(root) || !Files.isRegularFile(p)))
        throw new IllegalArgumentException("Invalid service-owned Java sources");
    } else if (args.length == 1) {
      // Direct analyzer tests can discover source beneath their own root.
      try (var paths = Files.walk(root)) {
        var files = paths.filter(p -> !ignored(root.relativize(p))).sorted().toList();
        sourceRoots.addAll(
            files.stream()
                .filter(p -> p.endsWith(Path.of("src/main/java")) && Files.isDirectory(p))
                .toList());
        sourceFiles.addAll(
            files.stream()
                .filter(p -> p.toString().endsWith(".java") && Files.isRegularFile(p))
                .toList());
      }
    } else
      throw new IllegalArgumentException("Expected service root and optional validated inputs");
    return new JavaSourceInputs(
        root, List.copyOf(sourceRoots), List.copyOf(sourceFiles), List.copyOf(resolutionFiles));
  }

  static boolean ignored(Path path) {
    for (Path part : path) {
      if (part.toString().startsWith(".") || IGNORED_DIRECTORIES.contains(part.toString()))
        return true;
    }
    return false;
  }
}
