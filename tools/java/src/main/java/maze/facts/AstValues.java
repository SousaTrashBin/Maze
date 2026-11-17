package maze.facts;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.CallableDeclaration;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

/** Bounded literal, annotation and resolved-type values shared by extractors. */
final class AstValues {
  private static final Set<String> MEDIA_TYPE_OWNERS =
      Set.of(
          "jakarta.ws.rs.core.MediaType",
          "javax.ws.rs.core.MediaType",
          "org.springframework.http.MediaType");
  private static final Map<String, String> MEDIA_TYPES =
      Map.of(
          "APPLICATION_JSON",
          "application/json",
          "APPLICATION_XML",
          "application/xml",
          "TEXT_XML",
          "text/xml",
          "TEXT_PLAIN",
          "text/plain",
          "TEXT_HTML",
          "text/html",
          "APPLICATION_OCTET_STREAM",
          "application/octet-stream",
          "MULTIPART_FORM_DATA",
          "multipart/form-data",
          "APPLICATION_FORM_URLENCODED",
          "application/x-www-form-urlencoded",
          "WILDCARD",
          "*/*",
          "ALL",
          "*/*");

  private AstValues() {}

  static int line(Node node) {
    return node.getBegin().map(p -> p.line).orElse(1);
  }

  static String type(com.github.javaparser.ast.type.Type type) {
    try {
      return type.resolve().describe();
    } catch (RuntimeException unresolved) {
      return "?" + type.asString();
    }
  }

  static String contractType(com.github.javaparser.ast.type.Type type) {
    try {
      var resolved = type.resolve();
      return (unboundType(resolved) ? "?" : "") + resolved.describe();
    } catch (RuntimeException unresolved) {
      return "?" + type.asString();
    }
  }

  private static boolean unboundType(com.github.javaparser.resolution.types.ResolvedType type) {
    if (type.isTypeVariable() || type.isWildcard()) return true;
    if (type.isArray()) return unboundType(type.asArrayType().getComponentType());
    return type.isReferenceType()
        && type.asReferenceType().typeParametersValues().stream().anyMatch(AstValues::unboundType);
  }

  static List<FactDocument.Annotation> annotationFacts(List<AnnotationExpr> annotations) {
    return annotations.stream()
        .map(
            a ->
                new FactDocument.Annotation(
                    simple(a),
                    qualified(a),
                    line(a),
                    a.getEnd().orElseThrow().line,
                    String.join(
                        ", ",
                        attributes(a).entrySet().stream()
                            .sorted(Map.Entry.comparingByKey())
                            .map(e -> e.getKey() + "=" + e.getValue().toString())
                            .toList())))
        .toList();
  }

  static String qualified(AnnotationExpr annotation) {
    String name = annotation.getNameAsString();
    var unit = annotation.findCompilationUnit().orElseThrow();
    if (unit.findAll(com.github.javaparser.ast.body.TypeDeclaration.class).stream()
        .anyMatch(t -> t.getNameAsString().equals(name))) return "";
    if (name.contains(".")) return name;
    var imports = unit.getImports().stream()
        .filter(i -> !i.isStatic() && !i.isAsterisk()
            && i.getName().getIdentifier().equals(name))
        .map(i -> i.getNameAsString()).distinct().toList();
    if (imports.size() == 1) return imports.get(0);
    try { return annotation.resolve().getQualifiedName(); }
    catch (RuntimeException unresolved) { return ""; }
  }

  static String simple(AnnotationExpr annotation) {
    return annotation.getName().getIdentifier();
  }

  static Map<String, Expression> attributes(AnnotationExpr annotation) {
    Map<String, Expression> result = new HashMap<>();
    if (annotation.isSingleMemberAnnotationExpr())
      result.put("value", annotation.asSingleMemberAnnotationExpr().getMemberValue());
    if (annotation.isNormalAnnotationExpr())
      for (var pair : annotation.asNormalAnnotationExpr().getPairs())
        result.put(pair.getNameAsString(), pair.getValue());
    return result;
  }

  static List<String> strings(Expression expression) {
    if (expression == null) return List.of("");
    if (expression.isStringLiteralExpr())
      return List.of(expression.asStringLiteralExpr().asString());
    if (expression.isArrayInitializerExpr()) {
      List<String> values = new ArrayList<>();
      for (var value : expression.asArrayInitializerExpr().getValues()) {
        if (!value.isStringLiteralExpr()) return null;
        values.add(value.asStringLiteralExpr().asString());
      }
      return values;
    }
    return null;
  }

  static List<String> mediaStrings(Expression expression) {
    if (expression == null || expression.isStringLiteralExpr()) return strings(expression);
    if (expression.isArrayInitializerExpr()) {
      List<String> result = new ArrayList<>();
      for (var element : expression.asArrayInitializerExpr().getValues()) {
        var values = mediaStrings(element);
        if (values == null) return null;
        result.addAll(values);
      }
      return result;
    }
    try {
      var declaration = expression.isFieldAccessExpr() ? expression.asFieldAccessExpr().resolve()
          : expression.isNameExpr() ? expression.asNameExpr().resolve() : null;
      if (declaration != null && declaration.toAst().isPresent()) return null;
    } catch (RuntimeException unresolved) {
      // External library constants are qualified by their explicit imports below.
    }
    String name =
        expression.isFieldAccessExpr()
            ? expression.asFieldAccessExpr().getNameAsString()
            : expression.isNameExpr() ? expression.asNameExpr().getNameAsString() : "";
    String scope =
        expression.isFieldAccessExpr() ? expression.asFieldAccessExpr().getScope().toString() : "";
    var unit = expression.findCompilationUnit();
    boolean known =
        MEDIA_TYPE_OWNERS.contains(scope)
            || (unit.isPresent()
                && unit.get().getImports().stream()
                    .anyMatch(
                        i ->
                            (!i.isStatic()
                                    && ((scope.equals("MediaType")
                                            && MEDIA_TYPE_OWNERS.contains(i.getNameAsString()))
                                        || (i.isAsterisk()
                                            && MEDIA_TYPE_OWNERS.stream()
                                                .anyMatch(
                                                    o ->
                                                        o.equals(
                                                            i.getNameAsString() + "." + scope)))))
                                || (i.isStatic()
                                    && scope.isEmpty()
                                    && MEDIA_TYPE_OWNERS.stream()
                                        .anyMatch(
                                            o ->
                                                i.getNameAsString().equals(o + "." + name)
                                                    || i.isAsterisk()
                                                        && i.getNameAsString().equals(o)))));
    if (!known) return null;
    String value = MEDIA_TYPES.get(name.replaceFirst("_VALUE$", ""));
    return value == null ? null : List.of(value);
  }

  static <N extends Node> Optional<N> ancestor(Node node, Class<N> kind) {
    for (Node parent = node.getParentNode().orElse(null);
        parent != null;
        parent = parent.getParentNode().orElse(null)) {
      if (kind.isInstance(parent)) return Optional.of(kind.cast(parent));
    }
    return Optional.empty();
  }

  static Optional<CallableDeclaration<?>> enclosingCallable(Node node) {
    for (Node parent = node.getParentNode().orElse(null);
        parent != null;
        parent = parent.getParentNode().orElse(null)) {
      if (parent instanceof CallableDeclaration<?> callable) return Optional.of(callable);
    }
    return Optional.empty();
  }
}
