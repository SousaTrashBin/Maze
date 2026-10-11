package maze.facts;

import static maze.facts.AstValues.attributes;
import static maze.facts.AstValues.mediaStrings;
import static maze.facts.AstValues.simple;
import static maze.facts.AstValues.strings;

import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import java.util.List;
import java.util.Set;

/** Routing annotations and conservative media/version facts. */
final class RouteAnnotations {
  private static final Set<String> MEDIA_ANNOTATIONS = Set.of("Produces", "Consumes");
  private static final Set<String> ROUTING_ANNOTATIONS =
      Set.of(
          "Path",
          "Produces",
          "Consumes",
          "RequestMapping",
          "GetMapping",
          "PostMapping",
          "PutMapping",
          "PatchMapping",
          "DeleteMapping");
  private static final Set<String> MEDIA_ATTRIBUTES = Set.of("consumes", "produces");

  private RouteAnnotations() {}

  static List<String> paths(List<AnnotationExpr> annotations) {
    for (var annotation : annotations) {
      String name = simple(annotation);
      if (name.equals("Path") || name.endsWith("Mapping")) {
        var values = attributes(annotation);
        return strings(values.getOrDefault("path", values.get("value")));
      }
    }
    return List.of("");
  }

  static boolean versioned(List<AnnotationExpr> annotations) {
    for (var annotation : annotations) {
      if (!routing(annotation)) continue;
      for (String key :
          MEDIA_ANNOTATIONS.contains(simple(annotation))
              ? List.of("value")
              : List.of("headers", "consumes", "produces")) {
        var expression = attributes(annotation).get(key);
        if (expression == null) continue;
        var values = key.equals("headers") ? strings(expression) : mediaStrings(expression);
        if (values == null) continue;
        for (String value : values) {
          if (key.equals("headers")
              && value.matches("(?i)^(?:X-API-Version|API-Version|Version)\\s*=\\s*[^!\\s]+$"))
            return true;
          if (!key.equals("headers") && value.matches("(?i).*[/;.+-]v[0-9]+(?:[.+; -].*|$)"))
            return true;
        }
      }
    }
    return false;
  }

  static boolean uncertain(List<AnnotationExpr> annotations) {
    for (var annotation : annotations) {
      if (!routing(annotation)) continue;
      for (String key : List.of("path", "value", "headers", "consumes", "produces")) {
        var expression = attributes(annotation).get(key);
        boolean media =
            MEDIA_ANNOTATIONS.contains(simple(annotation)) || MEDIA_ATTRIBUTES.contains(key);
        if (expression != null && (media ? mediaStrings(expression) : strings(expression)) == null)
          return true;
      }
    }
    return false;
  }

  static boolean routing(AnnotationExpr annotation) {
    return ROUTING_ANNOTATIONS.contains(simple(annotation));
  }

  static Expression consumes(List<AnnotationExpr> annotations) {
    for (var annotation : annotations) {
      if (simple(annotation).equals("Consumes")) return attributes(annotation).get("value");
      if (routing(annotation) && attributes(annotation).containsKey("consumes"))
        return attributes(annotation).get("consumes");
    }
    return null;
  }
}
