import com.google.gson.JsonArray;
import com.google.gson.JsonParser;
import java.nio.file.Files;
import java.nio.file.Path;
import maze.facts.JavaFactsAnalyzer;

/** Stable process entry point for MAZE source facts. */
public final class MazeJavaFacts {
  private MazeJavaFacts() {}

  public static void main(String[] args) throws Exception {
    if (args.length == 2 && args[0].equals("--batch")) {
      var requests = JsonParser.parseString(Files.readString(Path.of(args[1]))).getAsJsonArray();
      var results = new JsonArray();
      for (var request : requests) {
        var row = request.getAsJsonArray();
        var arguments = new String[row.size()];
        for (int i = 0; i < row.size(); i++) {
          var value = row.get(i);
          if (!value.isJsonPrimitive() || !value.getAsJsonPrimitive().isString())
            throw new IllegalArgumentException("Expected source argument strings");
          arguments[i] = value.getAsString();
        }
        results.add(JsonParser.parseString(JavaFactsAnalyzer.toJson(arguments)));
      }
      System.out.print(results);
      return;
    }
    System.out.print(JavaFactsAnalyzer.toJson(args));
  }
}
