package maze.facts;

import static maze.facts.AstValues.line;
import static maze.facts.AstValues.type;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.resolution.types.ResolvedType;
import java.util.ArrayList;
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
      int line, List<AnnotationExpr> annotations, Boolean defaultOmitNull, boolean record) {
    var policy = DtoPolicy.property(name, annotations, defaultOmitNull, record);
    FactDocument.Shape shape;
    try { shape = shape(declared.resolve(), 0); }
    catch (RuntimeException unresolved) { shape = new FactDocument.Shape("unknown", type(declared), null); }
    return new FactDocument.Field(name, type(declared), line, policy.wireName(),
        policy.serialize(), policy.deserialize(), policy.jackson() || !Boolean.FALSE.equals(defaultOmitNull),
        shape, policy.limits(), policy.aliases(), policy.omitNull(), policy.rejectsNull(), policy.requiredOnInput());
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
