import maze.openapi.OpenApiGenerator;

/** Stable process entry point for offline OpenAPI generation. */
public final class MazeOpenApi {
  private MazeOpenApi() {}

  public static void main(String[] args) throws Exception {
    System.out.println(OpenApiGenerator.toJson(args));
  }
}
