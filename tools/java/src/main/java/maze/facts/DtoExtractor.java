package maze.facts;

import static maze.facts.AstValues.line;
import static maze.facts.AstValues.type;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.resolution.types.ResolvedType;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/** Service-owned fields/records with bounded Jackson projections and concrete types. */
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
      if (!declaration.getAnnotations().isEmpty())
        limits.add("Class annotations/serialization policy are not modeled");
      if (declaration.isClassOrInterfaceDeclaration()) {
        var cls = declaration.asClassOrInterfaceDeclaration();
        if (!cls.getExtendedTypes().isEmpty() || !cls.getTypeParameters().isEmpty())
          limits.add("Inheritance/generic DTO declarations are unsupported");
        for (FieldDeclaration field : cls.getFields()) {
          if (field.isStatic()) continue;
          if (!field.isPublic() || field.isTransient()) {
            limits.add("Only public unannotated non-transient DTO fields are supported");
            continue;
          }
          for (VariableDeclarator variable : field.getVariables()) {
            fields.add(
                field(variable.getNameAsString(), variable.getType(), line(variable), field.getAnnotations()));
          }
        }
        if (!cls.getMethods().isEmpty())
          limits.add("DTO accessors/custom serialization methods are not modeled");
      } else {
        var rec = declaration.asRecordDeclaration();
        if (!rec.getTypeParameters().isEmpty() || !rec.getMethods().isEmpty())
          limits.add("Generic/customized records are unsupported");
        for (Parameter field : rec.getParameters()) {
          fields.add(
              field(field.getNameAsString(), field.getType(), line(field), field.getAnnotations()));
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
              limits));
    }
  }

  private static FactDocument.Field field(String name, com.github.javaparser.ast.type.Type declared,
      int line, List<AnnotationExpr> annotations) {
    String wireName = name;
    Boolean serialize = true, deserialize = true;
    boolean jackson = false, ignored = false;
    List<String> limits = new ArrayList<>();
    for (var annotation : annotations) {
      String qualified = AstValues.qualified(annotation);
      var values = AstValues.attributes(annotation);
      if (qualified.equals("com.fasterxml.jackson.annotation.JsonIgnore")) {
        jackson = true;
        var value = values.get("value");
        if (value == null) ignored = true;
        else if (value.isBooleanLiteralExpr()) ignored |= value.asBooleanLiteralExpr().getValue();
        else limits.add("JsonIgnore value is not a literal boolean");
      } else if (qualified.equals("com.fasterxml.jackson.annotation.JsonProperty")) {
        jackson = true;
        if (values.keySet().stream().anyMatch(k -> !Set.of("value", "access").contains(k)))
          limits.add("JsonProperty attributes beyond name/access are not modeled");
        var value = values.get("value");
        if (value != null) {
          if (value.isStringLiteralExpr()) {
            String renamed = value.asStringLiteralExpr().asString();
            if (!renamed.isEmpty()) wireName = renamed;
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
          else { serialize = !mode.equals("WRITE_ONLY"); deserialize = !mode.equals("READ_ONLY"); }
        }
      } else limits.add("Field annotation/serialization policy is not modeled: " + annotation.getNameAsString());
    }
    if (ignored) { serialize = false; deserialize = false; }
    if (!limits.isEmpty()) { serialize = null; deserialize = null; }
    FactDocument.Shape shape;
    try { shape = shape(declared.resolve(), 0); }
    catch (RuntimeException unresolved) { shape = new FactDocument.Shape("unknown", type(declared), null); }
    return new FactDocument.Field(name, type(declared), line, wireName,
        serialize, deserialize, jackson, shape, limits);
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
