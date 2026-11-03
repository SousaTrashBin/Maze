package maze.facts;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/** Qualified annotation policy for the bounded default Jackson model. */
final class DtoPolicy {
  private DtoPolicy() {}

  record Property(String wireName, Boolean serialize, Boolean deserialize, boolean jackson,
      List<String> limits, List<String> aliases, Boolean omitNull, Boolean rejectsNull,
      Boolean requiredOnInput) {}

  static Property property(String name, List<AnnotationExpr> annotations,
      Boolean defaultOmitNull, boolean record) {
    String wireName = name;
    Boolean serialize = true, deserialize = true;
    boolean jackson = false, ignored = false;
    Boolean omitNull = defaultOmitNull, rejectsNull = false, requiredOnInput = false;
    List<String> limits = new ArrayList<>();
    Set<String> names = new LinkedHashSet<>(), accessModes = new LinkedHashSet<>();
    Set<Boolean> ignoreModes = new LinkedHashSet<>();
    Set<String> aliases = new LinkedHashSet<>();
    Set<Boolean> nullModes = new LinkedHashSet<>(), inclusionModes = new LinkedHashSet<>();
    for (var annotation : annotations) {
      String qualified = AstValues.qualified(annotation);
      var values = AstValues.attributes(annotation);
      if (qualified.equals("com.fasterxml.jackson.annotation.JsonIgnore")) {
        jackson = true;
        var value = values.get("value");
        if (value == null) ignoreModes.add(true);
        else if (value.isBooleanLiteralExpr()) ignoreModes.add(value.asBooleanLiteralExpr().getValue());
        else limits.add("JsonIgnore value is not a literal boolean");
        ignored = ignoreModes.contains(true);
      } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonProperty")) {
        jackson = true;
        if (values.keySet().stream().anyMatch(k -> !Set.of("value", "access", "required").contains(k)))
          limits.add("JsonProperty attributes beyond name/access/required are not modeled");
        var required = values.get("required");
        if (required != null) {
          if (!required.isBooleanLiteralExpr()) limits.add("JsonProperty required is not literal");
          else if (record) requiredOnInput = required.asBooleanLiteralExpr().getValue();
        }
        var value = values.get("value");
        if (value != null) {
          if (value.isStringLiteralExpr()) {
            String renamed = value.asStringLiteralExpr().asString();
            if (!renamed.isEmpty()) names.add(renamed);
          } else limits.add("JsonProperty name is not a literal string");
        }
        var access = values.get("access");
        if (access != null) {
          String owner = "";
          try { owner = access.calculateResolvedType().describe(); }
          catch (RuntimeException unresolved) {
            String spelling = access.toString();
            if (spelling.startsWith("com.fasterxml.jackson.annotation.JsonProperty.Access."))
              owner = "com.fasterxml.jackson.annotation.JsonProperty.Access";
            else if (spelling.startsWith("JsonProperty.Access.")
                && annotation.findCompilationUnit().orElseThrow().getImports().stream()
                    .anyMatch(i -> !i.isAsterisk() && !i.isStatic()
                        && i.getNameAsString().equals("com.fasterxml.jackson.annotation.JsonProperty")))
              owner = "com.fasterxml.jackson.annotation.JsonProperty.Access";
          }
          String mode = access.isFieldAccessExpr() ? access.asFieldAccessExpr().getNameAsString() : "";
          if (!owner.equals("com.fasterxml.jackson.annotation.JsonProperty.Access")
              || !Set.of("AUTO", "READ_WRITE", "READ_ONLY", "WRITE_ONLY").contains(mode))
            limits.add("JsonProperty access identity is unresolved");
          else {
            accessModes.add(mode);
            serialize = !mode.equals("WRITE_ONLY");
            deserialize = !mode.equals("READ_ONLY");
          }
        }
      } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonInclude")) {
        jackson = true;
        omitNull = inclusion(annotation, limits);
        if (omitNull != null) inclusionModes.add(omitNull);
      } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonSetter")) {
        jackson = true;
        if (record) limits.add("Record JsonSetter policy is version-dependent and not modeled");
        var selected = enumValue(values.get("nulls"),
            "com.fasterxml.jackson.annotation.Nulls", Set.of("FAIL", "SET"), annotation);
        if (selected == null || values.keySet().stream().anyMatch(k -> !k.equals("nulls")))
          limits.add("JsonSetter null policy is unresolved or unsupported");
        else nullModes.add(selected.equals("FAIL"));
      } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonAlias")) {
        jackson = true;
        if (values.keySet().stream().anyMatch(k -> !k.equals("value")))
          limits.add("JsonAlias attributes beyond literal input names are not modeled");
        var value = values.get("value");
        var selected = value == null ? List.<String>of() : AstValues.strings(value);
        if (selected == null || selected.stream().anyMatch(String::isEmpty))
          limits.add("JsonAlias input names are not nonempty string literals");
        else aliases.addAll(selected);
      } else limits.add("Field annotation/serialization policy is not modeled: " + annotation.getNameAsString());
    }
    if (names.size() > 1 || accessModes.size() > 1 || ignoreModes.size() > 1
        || nullModes.size() > 1 || inclusionModes.size() > 1)
      limits.add("Conflicting Jackson property names/access require an unmodeled precedence choice");
    if (!names.isEmpty()) wireName = names.iterator().next();
    if (ignored) { serialize = false; deserialize = false; }
    if (!nullModes.isEmpty()) rejectsNull = nullModes.iterator().next();
    if (!limits.isEmpty()) { omitNull = null; rejectsNull = null; requiredOnInput = null; }
    if (!limits.isEmpty()) { serialize = null; deserialize = null; }
    return new Property(wireName, serialize, deserialize, jackson, limits,
        List.copyOf(aliases), omitNull, rejectsNull, requiredOnInput);
  }

  static String enumValue(Expression value, String owner, Set<String> allowed, Node node) {
    if (value == null || !value.isFieldAccessExpr()) return null;
    var field = value.asFieldAccessExpr();
    String name = field.getNameAsString();
    if (!allowed.contains(name)) return null;
    try {
      if (value.calculateResolvedType().describe().equals(owner)) return name;
    } catch (RuntimeException unresolved) {
      // Explicit imports retain enum identity when annotation JARs are unavailable.
    }
    String scope = field.getScope().toString();
    if (scope.equals(owner)) return name;
    var unit = node.findCompilationUnit().orElseThrow();
    String simple = owner.substring(owner.lastIndexOf('.') + 1);
    String parent = owner.substring(0, owner.lastIndexOf('.'));
    String parentSimple = parent.substring(parent.lastIndexOf('.') + 1);
    if (unit.getImports().stream().anyMatch(i -> !i.isStatic() && !i.isAsterisk()
        && (i.getNameAsString().equals(owner) && scope.equals(simple)
            || i.getNameAsString().equals(parent) && scope.equals(parentSimple + "." + simple))))
      return name;
    return null;
  }

  static Boolean inclusion(AnnotationExpr annotation, List<String> limits) {
    var values = AstValues.attributes(annotation);
    String value = enumValue(values.get("value"),
        "com.fasterxml.jackson.annotation.JsonInclude.Include", Set.of("ALWAYS", "NON_NULL"), annotation);
    if (value == null || values.keySet().stream().anyMatch(k -> !k.equals("value"))) {
      limits.add("Jackson inclusion policy is outside ALWAYS/NON_NULL");
      return null;
    }
    return value.equals("NON_NULL");
  }
}
