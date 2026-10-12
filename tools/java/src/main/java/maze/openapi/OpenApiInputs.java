package maze.openapi;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

/** Ordered compiled inputs, with application ownership separate from dependencies. */
record OpenApiInputs(Framework framework, int applicationInputCount, List<Path> paths) {
  private static final int INPUT_OFFSET = 2;

  enum Framework {
    SPRING("spring", "Spring"),
    QUARKUS("quarkus", "JAX-RS");

    private final String argument;
    private final String scanner;

    Framework(String argument, String scanner) {
      this.argument = argument;
      this.scanner = scanner;
    }

    String scanner() {
      return scanner;
    }

    static Framework parse(String value) {
      for (Framework framework : values()) {
        if (framework.argument.equals(value)) return framework;
      }
      throw new IllegalArgumentException("Expected framework and class directories/jars");
    }
  }

  static OpenApiInputs read(String[] args) {
    if (args.length < INPUT_OFFSET + 1) {
      throw new IllegalArgumentException("Expected framework and class directories/jars");
    }
    Framework framework = Framework.parse(args[0]);
    int count = Integer.parseInt(args[1]);
    if (count < 1 || count > args.length - INPUT_OFFSET) {
      throw new IllegalArgumentException("Invalid application input count");
    }
    List<Path> paths = new ArrayList<>();
    for (int index = INPUT_OFFSET; index < args.length; index++) paths.add(Path.of(args[index]));
    return new OpenApiInputs(framework, count, List.copyOf(paths));
  }
}
