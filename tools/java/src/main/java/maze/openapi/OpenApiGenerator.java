package maze.openapi;

import io.smallrye.config.SmallRyeConfigBuilder;
import io.smallrye.openapi.api.SmallRyeOpenAPI;

/** Annotation-derived schemas using only MAZE's pinned tooling class loader. */
public final class OpenApiGenerator {
  private static final String SCAN_CLASSES_PROPERTY = "mp.openapi.scan.classes";

  private OpenApiGenerator() {}

  public static String toJson(String[] args) throws Exception {
    OpenApiInputs inputs = OpenApiInputs.read(args);
    ClassIndexer.OwnedIndex owned = ClassIndexer.index(inputs);
    // No application jars, ServiceLoader providers, enum methods, filters or
    // model readers can execute through the tooling-only loader.
    ClassLoader tooling = OpenApiGenerator.class.getClassLoader();
    SmallRyeOpenAPI api =
        SmallRyeOpenAPI.builder()
            .withConfig(
                new SmallRyeConfigBuilder()
                    .withDefaultValue(
                        SCAN_CLASSES_PROPERTY, String.join(",", owned.applicationClasses()))
                    .build())
            .withApplicationClassLoader(tooling)
            .withScannerClassLoader(tooling)
            .withScannerFilter(name -> name.equals(inputs.framework().scanner()))
            .withIndex(owned.index())
            .enableModelReader(false)
            .enableStandardStaticFiles(false)
            .enableStandardFilter(false)
            .build();
    return api.toJSON();
  }
}
