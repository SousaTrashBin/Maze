package maze.facts;

import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.expr.AnnotationExpr;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Qualified route identity is independent of the narrower scalar response model. */
final class ProviderResponseFacts {
  private static final String SPRING = "org.springframework.web.bind.annotation.";
  private static final Map<String, String> METHODS = Map.ofEntries(
      Map.entry(SPRING + "GetMapping", "GET"), Map.entry(SPRING + "PostMapping", "POST"),
      Map.entry(SPRING + "PutMapping", "PUT"), Map.entry(SPRING + "PatchMapping", "PATCH"),
      Map.entry(SPRING + "DeleteMapping", "DELETE"), Map.entry("jakarta.ws.rs.GET", "GET"),
      Map.entry("jakarta.ws.rs.POST", "POST"), Map.entry("jakarta.ws.rs.PUT", "PUT"),
      Map.entry("jakarta.ws.rs.PATCH", "PATCH"), Map.entry("jakarta.ws.rs.DELETE", "DELETE"),
      Map.entry("jakarta.ws.rs.HEAD", "HEAD"), Map.entry("jakarta.ws.rs.OPTIONS", "OPTIONS"));
  private static final Set<String> SCALARS = Set.of(
      "java.lang.String", "boolean", "java.lang.Boolean", "byte", "short", "int", "long",
      "java.lang.Byte", "java.lang.Short", "java.lang.Integer", "java.lang.Long",
      "float", "double", "java.lang.Float", "java.lang.Double");
  private ProviderResponseFacts() {}

  private static boolean owner(ClassOrInterfaceDeclaration cls, MethodDeclaration method) {
    if (cls.getAnnotations().stream().anyMatch(a -> Set.of(
        SPRING + "RestController", "jakarta.ws.rs.Path").contains(AstValues.qualified(a)))) return true;
    boolean controller = cls.getAnnotations().stream()
        .anyMatch(a -> AstValues.qualified(a).equals("org.springframework.stereotype.Controller"));
    boolean responseBody = java.util.stream.Stream.concat(
        cls.getAnnotations().stream(), method.getAnnotations().stream())
        .anyMatch(a -> AstValues.qualified(a).equals(SPRING + "ResponseBody"));
    return controller && responseBody;
  }

  private static boolean route(AnnotationExpr a) {
    String n = AstValues.qualified(a);
    return METHODS.containsKey(n) || n.equals(SPRING + "RequestMapping") || n.equals("jakarta.ws.rs.Path");
  }

  static boolean unresolvedPaths(List<String> paths) {
    return paths != null && paths.stream().anyMatch(p -> p.contains("${"));
  }

  private static boolean routesKnown(List<AnnotationExpr> annotations) {
    if (unresolvedPaths(RouteAnnotations.paths(annotations))) return false;
    long mappings = annotations.stream().filter(a -> route(a) && !AstValues.qualified(a).equals("jakarta.ws.rs.Path")).count();
    if (mappings > 1) return false;
    for (var a : annotations) {
      String simple = AstValues.simple(a);
      if ((simple.endsWith("Mapping") || simple.equals("Path") || METHODS.containsValue(simple)) && !route(a)) return false;
      if (!route(a)) continue;
      var attrs = AstValues.attributes(a);
      if (attrs.containsKey("path") && attrs.containsKey("value")) return false;
      for (String key : List.of("path", "value", "headers", "params"))
        if (attrs.containsKey(key) && AstValues.strings(attrs.get(key)) == null) return false;
    }
    return true;
  }

  private static List<String> mappingMethods(AnnotationExpr a) {
    String n = AstValues.qualified(a);
    if (METHODS.containsKey(n)) return List.of(METHODS.get(n));
    if (!n.equals(SPRING + "RequestMapping")) return null;
    var value = AstValues.attributes(a).get("method");
    if (value == null) return null;
    var values = value.isArrayInitializerExpr() ? value.asArrayInitializerExpr().getValues() : List.of(value);
    var result = new java.util.ArrayList<String>();
    for (var v : values) {
      String text = v.toString();
      String prefix = SPRING + "RequestMethod.";
      if (!text.startsWith(prefix)) {
        var unit = v.findCompilationUnit().orElseThrow();
        boolean imported = unit.getImports().stream().anyMatch(i -> !i.isStatic() && !i.isAsterisk() && i.getNameAsString().equals(SPRING + "RequestMethod"));
        if (!imported || !text.startsWith("RequestMethod.")) return null;
        text = prefix + text.substring("RequestMethod.".length());
      }
      String verb = text.substring(prefix.length());
      if (!Set.of("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE").contains(verb) || result.contains(verb)) return null;
      result.add(verb);
    }
    return result.isEmpty() ? null : result;
  }

  static List<String> methods(ClassOrInterfaceDeclaration cls, MethodDeclaration method) {
    // Inherited mappings are not resolved here; local paths cannot qualify an operation.
    if (!cls.getExtendedTypes().isEmpty() || !cls.getImplementedTypes().isEmpty()) return null;
    if (method.isStatic() || !owner(cls, method) || !routesKnown(cls.getAnnotations()) || !routesKnown(method.getAnnotations())) return null;
    var annotations = method.getAnnotations().stream().filter(a -> METHODS.containsKey(AstValues.qualified(a)) || AstValues.qualified(a).equals(SPRING + "RequestMapping")).toList();
    if (annotations.size() != 1) return null;
    if (AstValues.qualified(annotations.get(0)).startsWith("jakarta.ws.rs.") && !method.isPublic()) return null;
    var values = mappingMethods(annotations.get(0));
    // Spring method declarations override class method restrictions; absence inherits them.
    if (values == null && AstValues.qualified(annotations.get(0)).equals(SPRING + "RequestMapping")
        && !AstValues.attributes(annotations.get(0)).containsKey("method")) {
      for (var a : cls.getAnnotations()) if (AstValues.qualified(a).equals(SPRING + "RequestMapping")) values = mappingMethods(a);
    }
    return values;
  }

  private static boolean scalarSafe(ClassOrInterfaceDeclaration cls, MethodDeclaration method) {
    if (methods(cls, method) == null || !cls.getExtendedTypes().isEmpty() || !cls.getImplementedTypes().isEmpty()) return false;
    for (var a : cls.getAnnotations()) {
      String n = AstValues.qualified(a);
      if (!Set.of(SPRING + "RestController", SPRING + "RequestMapping", "jakarta.ws.rs.Path", "jakarta.ws.rs.Produces", "jakarta.ws.rs.Consumes").contains(n)) return false;
    }
    for (var a : method.getAnnotations()) {
      String n = AstValues.qualified(a);
      if (!METHODS.containsKey(n) && !Set.of(SPRING + "RequestMapping", "jakarta.ws.rs.Path", "jakarta.ws.rs.Produces", "jakarta.ws.rs.Consumes").contains(n)) return false;
    }
    return true;
  }

  static String responseType(ClassOrInterfaceDeclaration cls, MethodDeclaration method) {
    if (!scalarSafe(cls, method)) return null;
    String value = AstValues.type(method.getType());
    return SCALARS.contains(value) ? value : null;
  }

  private record Media(boolean present, List<String> values) {}
  private static Media explicitMedia(List<AnnotationExpr> annotations, boolean declared) {
    for (var a : annotations) {
      String n = AstValues.qualified(a);
      var attrs = AstValues.attributes(a);
      if (n.equals("jakarta.ws.rs.Produces")) return new Media(true,
          declared ? AstValues.mediaStrings(attrs.get("value")) : AstValues.strings(attrs.get("value")));
      if ((METHODS.containsKey(n) || n.equals(SPRING + "RequestMapping")) && attrs.containsKey("produces"))
        return new Media(true, declared ? AstValues.mediaStrings(attrs.get("produces")) : AstValues.strings(attrs.get("produces")));
    }
    return new Media(false, null);
  }

  static List<String> media(ClassOrInterfaceDeclaration cls, MethodDeclaration method) {
    if (!scalarSafe(cls, method)) return null;
    Media value = explicitMedia(method.getAnnotations(), false);
    if (!value.present()) value = explicitMedia(cls.getAnnotations(), false);
    return value.values() != null && value.values().equals(List.of("application/json")) ? value.values() : null;
  }

  static List<String> declaredMedia(ClassOrInterfaceDeclaration cls, MethodDeclaration method) {
    Media value = explicitMedia(method.getAnnotations(), true);
    if (!value.present()) value = explicitMedia(cls.getAnnotations(), true);
    var values = value.values();
    return values == null || values.isEmpty() || values.stream().anyMatch(String::isBlank)
        ? null : values.stream().distinct().toList();
  }
}
