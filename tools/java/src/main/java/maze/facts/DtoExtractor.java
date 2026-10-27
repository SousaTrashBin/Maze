package maze.facts;

import static maze.facts.AstValues.line;
import static maze.facts.AstValues.type;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.resolution.types.ResolvedType;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/** Service-owned bean/record properties with bounded Jackson projections and concrete types. */
final class DtoExtractor {
  private DtoExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts) {
    String packageName = unit.getPackageDeclaration().map(p -> p.getNameAsString()).orElse("");
    for (TypeDeclaration<?> declaration : unit.getTypes()) {
      if (declaration.isClassOrInterfaceDeclaration()
          && declaration.asClassOrInterfaceDeclaration().isInterface()) continue;
      if (!declaration.isClassOrInterfaceDeclaration() && !declaration.isRecordDeclaration())
        continue;
      List<FactDocument.Field> fields = new ArrayList<>();
      List<String> limits = new ArrayList<>();
      Boolean omitNull = false, ignoresUnknown = null;
      for (var annotation : declaration.getAnnotations()) {
        String qualified = AstValues.qualified(annotation);
        if (qualified.equals("com.fasterxml.jackson.annotation.JsonInclude")) {
          omitNull = DtoPolicy.inclusion(annotation, limits);
        } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonIgnoreProperties")) {
          var values = AstValues.attributes(annotation);
          var ignored = values.get("ignoreUnknown");
          if (values.size() == 1 && ignored != null && ignored.isBooleanLiteralExpr()
              && ignored.asBooleanLiteralExpr().getValue()) ignoresUnknown = true;
          else limits.add("Unknown-property annotation policy is not modeled");
        } else limits.add("Class annotations/serialization policy are not modeled");
      }
      if (declaration.isClassOrInterfaceDeclaration()) {
        var cls = declaration.asClassOrInterfaceDeclaration();
        if (!cls.getExtendedTypes().isEmpty() || !cls.getTypeParameters().isEmpty())
          limits.add("Inheritance/generic DTO declarations are unsupported");
        fields.addAll(DtoProperties.extract(cls, limits, omitNull));
        if (fields.stream().noneMatch(f -> Boolean.TRUE.equals(f.serialize()))
            && fields.stream().noneMatch(f -> f.serialize() == null))
          limits.add("Default Jackson serialization has no visible properties; empty-bean behavior is not modeled");
      } else {
        var rec = declaration.asRecordDeclaration();
        if (!rec.getTypeParameters().isEmpty() || !rec.getMethods().isEmpty()
            || rec.getMembers().stream().anyMatch(m ->
                m.isConstructorDeclaration() || m.isCompactConstructorDeclaration()))
          limits.add("Generic/customized records are unsupported");
        for (Parameter field : rec.getParameters()) {
          fields.add(
              field(field.getNameAsString(), field.getType(), line(field), field.getAnnotations(), omitNull, true));
        }
      }
      var names = fields.stream().filter(f -> !Boolean.FALSE.equals(f.serialize())
          || !Boolean.FALSE.equals(f.deserialize())).map(FactDocument.Field::wireName).toList();
      if (names.stream().distinct().count() != names.size())
        limits.add("Duplicate wire property names are ambiguous");
      facts.dtos.add(
          new FactDocument.Dto(
              file,
              line(declaration),
              packageName.isEmpty()
                  ? declaration.getNameAsString()
                  : packageName + "." + declaration.getNameAsString(),
              fields,
              limits, ignoresUnknown));
    }
  }

  static FactDocument.Field field(String name, com.github.javaparser.ast.type.Type declared,
      int line, List<AnnotationExpr> annotations) {
    return field(name, declared, line, annotations, false, false);
  }

  static FactDocument.Field field(String name, com.github.javaparser.ast.type.Type declared,
      int line, List<AnnotationExpr> annotations, Boolean defaultOmitNull, boolean record) {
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
        omitNull = DtoPolicy.inclusion(annotation, limits);
        if (omitNull != null) inclusionModes.add(omitNull);
      } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonSetter")) {
        jackson = true;
        if (record) limits.add("Record JsonSetter policy is version-dependent and not modeled");
        var selected = DtoPolicy.enumValue(values.get("nulls"),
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
    FactDocument.Shape shape;
    try { shape = shape(declared.resolve(), 0); }
    catch (RuntimeException unresolved) { shape = new FactDocument.Shape("unknown", type(declared), null); }
    return new FactDocument.Field(name, type(declared), line, wireName,
        serialize, deserialize, jackson || !Boolean.FALSE.equals(defaultOmitNull), shape, limits,
        List.copyOf(aliases), omitNull, rejectsNull, requiredOnInput);
  }

  private static FactDocument.Shape shape(ResolvedType type, int depth) {
    if (depth >= 64) return new FactDocument.Shape("unknown", type.describe(), null);
    if (type.isArray()) return new FactDocument.Shape("array", type.describe(), shape(type.asArrayType().getComponentType(), depth + 1));
    if (type.isReferenceType()) {
      var reference = type.asReferenceType();
      var parameters = reference.typeParametersValues();
      if (Set.of("java.util.List", "java.util.Set").contains(reference.getQualifiedName())) {
        if (parameters.size() == 1)
          return new FactDocument.Shape("array", type.describe(), shape(parameters.get(0), depth + 1));
        return new FactDocument.Shape("unknown", type.describe(), null);
      }
      if (!parameters.isEmpty()) return new FactDocument.Shape("unknown", type.describe(), null);
    }
    return new FactDocument.Shape(type.isPrimitive() || type.isReferenceType() ? "named" : "unknown", type.describe(), null);
  }
}
