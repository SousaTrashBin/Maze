package maze.facts;

import static maze.facts.AstValues.line;
import static maze.facts.AstValues.type;

import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.type.Type;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Logical bean properties under the selected default Jackson model. */
final class DtoProperties {
  private DtoProperties() {}

  private static final class Property {
    final String name;
    final List<VariableDeclarator> fields = new ArrayList<>();
    final List<MethodDeclaration> getters = new ArrayList<>();
    final List<MethodDeclaration> setters = new ArrayList<>();

    Property(String name) {
      this.name = name;
    }

    FactDocument.Field fact(Boolean defaultOmitNull) {
      var annotations = new ArrayList<AnnotationExpr>();
      var limits = new ArrayList<String>();
      var types = new ArrayList<Type>();
      boolean visibleField = false;
      for (var variable : fields) {
        var field = (FieldDeclaration) variable.getParentNode().orElseThrow();
        annotations.addAll(field.getAnnotations());
        types.add(variable.getType());
        visibleField |= field.isPublic();
        if (field.isTransient()) limits.add("Transient bean-field policy is not modeled");
      }
      for (var getter : getters) {
        annotations.addAll(getter.getAnnotations());
        types.add(getter.getType());
      }
      for (var setter : setters) {
        annotations.addAll(setter.getAnnotations());
        types.add(setter.getParameter(0).getType());
      }
      boolean explicit = annotations.stream().anyMatch(a ->
          AstValues.qualified(a).equals("com.fasterxml.jackson.annotation.JsonProperty"));
      if (!visibleField && getters.isEmpty() && setters.isEmpty() && !explicit) {
        return null;
      }
      if (fields.size() > 1 || getters.size() > 1 || setters.size() > 1) {
        limits.add("Conflicting bean accessors or fields require an unmodeled precedence choice");
      }
      if (types.stream().map(AstValues::type).distinct().count() > 1) {
        limits.add("Bean accessor/field types differ between wire directions");
      }
      Type declared = !getters.isEmpty() ? getters.get(0).getType()
          : !fields.isEmpty() ? fields.get(0).getType() : setters.get(0).getParameter(0).getType();
      int location = !fields.isEmpty() ? line(fields.get(0))
          : !getters.isEmpty() ? line(getters.get(0)) : line(setters.get(0));
      var fact = DtoExtractor.field(name, declared, location, annotations, defaultOmitNull, false);
      limits.addAll(fact.limits());
      if (!getters.isEmpty() && setters.isEmpty() && fields.isEmpty()
          && (fact.shape().kind().equals("array")
              || type(declared).startsWith("java.util.")))
        limits.add("Getter-only collection mutation is outside the bean property model");
      boolean accessor = !getters.isEmpty() || !setters.isEmpty();
      Boolean serialize = fact.serialize();
      if (Boolean.TRUE.equals(serialize))
        serialize = visibleField || !getters.isEmpty() || explicit;
      // Default INFER_PROPERTY_MUTATORS permits a visible getter's private backing field.
      Boolean deserialize = fact.deserialize();
      if (Boolean.TRUE.equals(deserialize))
        deserialize = visibleField || !setters.isEmpty()
            || !getters.isEmpty() && !fields.isEmpty() || explicit;
      if (!limits.isEmpty()) {
        serialize = null;
        deserialize = null;
      }
      return new FactDocument.Field(name, type(declared), location, fact.wireName(),
          serialize, deserialize, fact.jackson() || accessor || Boolean.TRUE.equals(defaultOmitNull),
          fact.shape(), limits, fact.aliases(), fact.omitNull(), fact.rejectsNull(), fact.requiredOnInput());
    }
  }

  static List<FactDocument.Field> extract(
      ClassOrInterfaceDeclaration declaration, List<String> limits, Boolean defaultOmitNull) {
    Map<String, Property> properties = new LinkedHashMap<>();
    for (var field : declaration.getFields()) {
      if (field.isStatic()) continue;
      for (var variable : field.getVariables()) {
        properties.computeIfAbsent(variable.getNameAsString(), Property::new).fields.add(variable);
      }
    }
    for (var method : declaration.getMethods()) {
      if (method.getAnnotations().stream().anyMatch(a ->
          AstValues.qualified(a).startsWith("com.fasterxml.jackson.")
              && !Set.of("JsonProperty", "JsonIgnore", "JsonAlias", "JsonGetter", "JsonSetter")
                  .contains(AstValues.simple(a)))) {
        limits.add("Method-level Jackson serialization policy is outside the bean property model");
      }
      boolean annotated = method.getAnnotations().stream()
          .anyMatch(a -> AstValues.qualified(a).startsWith("com.fasterxml.jackson."));
      if (method.isStatic() || !method.isPublic()) {
        if (annotated) limits.add("Nonpublic/static annotated accessor policy is not modeled");
        continue;
      }
      String name = method.getNameAsString();
      String suffix = null;
      boolean getter = false;
      if (method.getParameters().isEmpty() && !method.getType().isVoidType()) {
        if (name.startsWith("get") && name.length() > 3) {
          suffix = name.substring(3);
        } else if (name.startsWith("is") && name.length() > 2
            && List.of("boolean", "java.lang.Boolean").contains(type(method.getType()))) {
          suffix = name.substring(2);
        }
        getter = suffix != null;
      } else if (method.getParameters().size() == 1 && name.startsWith("set") && name.length() > 3) {
        suffix = name.substring(3);
      }
      if (suffix == null) {
        if (annotated) limits.add("Annotated non-bean accessor policy is not modeled");
        continue;
      }
      if (suffix.length() > 1 && Character.isUpperCase(suffix.charAt(0))
          && Character.isUpperCase(suffix.charAt(1)))
        limits.add("Acronym accessor naming requires an explicit Jackson name-mangling model");
      String propertyName = suffix.length() > 1 && Character.isUpperCase(suffix.charAt(0))
          && Character.isUpperCase(suffix.charAt(1)) ? suffix
          : Character.toLowerCase(suffix.charAt(0)) + suffix.substring(1);
      var property = properties.computeIfAbsent(propertyName, Property::new);
      (getter ? property.getters : property.setters).add(method);
    }
    if (declaration.getConstructors().stream().anyMatch(c -> !c.getAnnotations().isEmpty())) {
      limits.add("Annotated constructor/creator policy is outside the bean property model");
    }
    var result = new ArrayList<FactDocument.Field>();
    for (var property : properties.values()) {
      var fact = property.fact(defaultOmitNull);
      if (fact != null) result.add(fact);
      else if (property.fields.stream().anyMatch(v ->
          ((FieldDeclaration) v.getParentNode().orElseThrow()).getAnnotations().stream()
              .anyMatch(a -> AstValues.qualified(a).startsWith("com.fasterxml.jackson."))))
        limits.add("Nonvisible Jackson-annotated field policy is not modeled");
    }
    return result;
  }
}
