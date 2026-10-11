import maze.facts.JavaFactsAnalyzer;

/** Stable process entry point for MAZE source facts. */
public final class MazeJavaFacts {
  private MazeJavaFacts() {}

  public static void main(String[] args) throws Exception {
    System.out.print(JavaFactsAnalyzer.toJson(args));
  }
}
