package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.type.ClassOrInterfaceType;
import com.github.javaparser.ast.type.Type;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Bounded source inventory of Spring Data REST conventions, never runtime availability. */
final class SpringDataRestExtractor {
  private static final String RESOURCE = "org.springframework.data.rest.core.annotation.RepositoryRestResource";
  private static final String REST = "org.springframework.data.rest.core.annotation.RestResource";
  private static final String NO_REPOSITORY = "org.springframework.data.repository.NoRepositoryBean";
  private static final String REPOSITORY = "org.springframework.data.repository.Repository";
  private static final String CRUD = "org.springframework.data.repository.CrudRepository";
  private static final String LIST_CRUD = "org.springframework.data.repository.ListCrudRepository";
  private static final String PAGING = "org.springframework.data.repository.PagingAndSortingRepository";
  private static final String JPA = "org.springframework.data.jpa.repository.JpaRepository";
  private static final Set<String> ROOTS = Set.of(REPOSITORY, CRUD, LIST_CRUD, PAGING, JPA);
  private static final Set<String> CRUD_NAMES = Set.of("findAll", "findById", "save", "delete", "deleteById");
  private static final Set<String> METADATA = Set.of(RESOURCE, REST, NO_REPOSITORY,
      "org.springframework.stereotype.Repository", "java.lang.Deprecated", "java.lang.SuppressWarnings",
      "java.lang.FunctionalInterface", "java.lang.Override");
  private static final Set<String> METHOD_METADATA = Set.of(
      "org.springframework.data.jpa.repository.Query", "org.springframework.data.jpa.repository.Modifying",
      "org.springframework.data.jpa.repository.EntityGraph", "org.springframework.data.jpa.repository.Lock",
      "org.springframework.data.jpa.repository.QueryHints", "org.springframework.transaction.annotation.Transactional");
  private static final Set<String> IDS = Set.of("java.lang.Long", "java.lang.Integer", "java.lang.String",
      "java.lang.Short", "java.lang.Byte", "java.util.UUID", "java.math.BigInteger");

  private record Source(String file, TypeDeclaration<?> declaration) {}
  private record Method(String file, MethodDeclaration declaration, List<String> parameters,
      Map<String, String> bindings) {}
  private record Pair(String domain, String id) {}
  private static final class Model {
    final Set<Pair> pairs = new HashSet<>();
    final Map<String, Method> methods = new LinkedHashMap<>();
    final List<FactDocument.Witness> witnesses = new ArrayList<>();
    final List<FactDocument.Guard> conditions = new ArrayList<>();
    final Set<String> ambiguousMethods = new HashSet<>();
    boolean crud;
    boolean paging;
  }

  private SpringDataRestExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts, JavaSourceInputs inputs) {
    var candidates = unit.findAll(ClassOrInterfaceDeclaration.class).stream()
        .filter(c -> c.isInterface() && !c.getExtendedTypes().isEmpty()
            && c.getTypeParameters().isEmpty() && annotation(c, NO_REPOSITORY) == null).toList();
    if (candidates.isEmpty()) return;
    Map<String, Source> sources = new HashMap<>();
    String configuration = null;
    try {
      var parser = JavaParserFactory.create(inputs);
      for (Path path : inputs.sourceFiles()) {
        var parsed = parser.parse(path);
        if (!parsed.isSuccessful() || parsed.getResult().isEmpty())
          throw new IllegalArgumentException("Owned repository context contains unparsed Java source");
        var sourceUnit = parsed.getResult().get();
        String relative = inputs.root().relativize(path).toString().replace('\\', '/');
        for (TypeDeclaration<?> declaration : sourceUnit.findAll(TypeDeclaration.class)) {
          var name = declaration.getFullyQualifiedName();
          if (name.isPresent() && sources.putIfAbsent(name.get(), new Source(relative, declaration)) != null)
            throw new IllegalArgumentException("Ambiguous owned repository source types");
        }
        if (customConfiguration(sourceUnit)) configuration = "Custom Spring Data REST exposure configuration in " + relative;
      }
      // Resource configuration changes conventions even when it is not in the repository's Java file.
      Path resources = inputs.root().resolve("src/main/resources");
      if (Files.isDirectory(resources)) {
        try (var paths = Files.walk(resources)) {
          for (Path path : paths.filter(Files::isRegularFile).toList()) {
            String name = path.getFileName().toString();
            if (name.startsWith("application") && (name.endsWith(".properties") || name.endsWith(".yml") || name.endsWith(".yaml"))) {
              String content = Files.readString(path);
              if (content.contains("spring.data.rest") || content.contains("data:") && content.contains("rest:"))
                configuration = "Spring Data REST resource configuration in " + inputs.root().relativize(path);
            }
          }
        }
      }
    } catch (Exception failure) {
      for (var candidate : candidates)
        if (annotation(candidate, RESOURCE) != null || directRoot(candidate))
          coverage(facts, file, candidate, "Repository inference unavailable: " + failure.getMessage());
      return;
    }
    for (var candidate : candidates) {
      boolean[] spring = {false};
      try {
        Model model = new Model();
        collect(candidate, file, Map.of(), sources, model, new HashSet<>(), spring);
        if (!spring[0]) continue;
        if (disabled(annotation(candidate, RESOURCE)) || disabled(annotation(candidate, REST))) continue;
        if (configuration != null) throw new IllegalArgumentException(configuration + "; effective routes remain unknown");
        if (model.pairs.size() != 1) throw new IllegalArgumentException("Repository domain/ID types are not unique and concrete");
        if (!model.ambiguousMethods.isEmpty())
          throw new IllegalArgumentException("Repository has ambiguous inherited method declarations");
        Pair pair = model.pairs.iterator().next();
        Source domain = sources.get(pair.domain());
        if (domain == null || !concrete(domain.declaration())
            || !IDS.contains(pair.id()) && (!sources.containsKey(pair.id()) || !concrete(sources.get(pair.id()).declaration())))
          throw new IllegalArgumentException("Repository domain/ID types require unique concrete owned declarations or standard IDs");
        AnnotationExpr resource = annotation(candidate, RESOURCE);
        if (resource == null) resource = annotation(candidate, REST);
        String path = literalPath(resource);
        if (path == null || path.isEmpty())
          throw new IllegalArgumentException("Repository default pluralized domain path is not proven; declare a literal resource path");
        emit(candidate, file, "/" + path, pair, model, facts);
      } catch (IllegalArgumentException unresolved) {
        if (spring[0] || annotation(candidate, RESOURCE) != null || directRoot(candidate))
          coverage(facts, file, candidate, unresolved.getMessage());
      }
    }
  }

  private static boolean concrete(TypeDeclaration<?> declaration) {
    return declaration.isRecordDeclaration()
        ? declaration.asRecordDeclaration().getTypeParameters().isEmpty()
        : declaration.isClassOrInterfaceDeclaration()
            && !declaration.asClassOrInterfaceDeclaration().isInterface()
            && !declaration.asClassOrInterfaceDeclaration().isAbstract()
            && declaration.asClassOrInterfaceDeclaration().getTypeParameters().isEmpty();
  }

  private static boolean directRoot(ClassOrInterfaceDeclaration declaration) {
    return declaration.getExtendedTypes().stream().anyMatch(t -> ROOTS.contains(qualified(t.getNameWithScope(), t)));
  }

  private static void collect(ClassOrInterfaceDeclaration declaration, String file,
      Map<String, String> bindings, Map<String, Source> sources, Model model,
      Set<String> visiting, boolean[] spring) {
    String identity = declaration.getFullyQualifiedName().orElseThrow();
    if (!visiting.add(identity)) throw new IllegalArgumentException("Cyclic or competing repository ancestry");
    for (var parent : declaration.getExtendedTypes()) {
      String name = qualified(parent.getNameWithScope(), parent);
      List<String> arguments = parent.getTypeArguments().map(a -> a.stream()
          .map(t -> type(t, bindings)).toList()).orElse(List.of());
      if (ROOTS.contains(name)) {
        spring[0] = true;
        if (arguments.size() != 2 || arguments.stream().anyMatch(String::isEmpty))
          throw new IllegalArgumentException("Repository domain/ID generic arguments are unresolved");
        model.pairs.add(new Pair(arguments.get(0), arguments.get(1)));
        model.crud |= Set.of(CRUD, LIST_CRUD, JPA).contains(name);
        model.paging |= Set.of(PAGING, JPA).contains(name);
      } else {
        Source source = sources.get(name);
        if (source == null || !source.declaration().isClassOrInterfaceDeclaration()
            || !source.declaration().asClassOrInterfaceDeclaration().isInterface())
          throw new IllegalArgumentException("Repository ancestry includes unresolved or non-owned interfaces");
        var owner = source.declaration().asClassOrInterfaceDeclaration();
        if (annotation(owner, RESOURCE) != null || annotation(owner, REST) != null)
          throw new IllegalArgumentException("Inherited repository-level exposure metadata is not modeled");
        if (owner.getTypeParameters().size() != arguments.size())
          throw new IllegalArgumentException("Repository parent generic arguments are ambiguous");
        Map<String, String> substituted = new HashMap<>();
        for (int i = 0; i < arguments.size(); i++) substituted.put(owner.getTypeParameters().get(i).getNameAsString(), arguments.get(i));
        Model inherited = new Model();
        collect(owner, source.file(), substituted, sources, inherited, visiting, spring);
        model.pairs.addAll(inherited.pairs);
        model.crud |= inherited.crud;
        model.paging |= inherited.paging;
        model.witnesses.addAll(inherited.witnesses);
        model.conditions.addAll(inherited.conditions);
        model.ambiguousMethods.addAll(inherited.ambiguousMethods);
        for (var entry : inherited.methods.entrySet()) {
          Method previous = model.methods.putIfAbsent(entry.getKey(), entry.getValue());
          if (previous != null && (!previous.file().equals(entry.getValue().file())
              || AstValues.line(previous.declaration()) != AstValues.line(entry.getValue().declaration())))
            model.ambiguousMethods.add(entry.getKey());
        }
      }
    }
    model.witnesses.add(new FactDocument.Witness(file, AstValues.line(declaration), "Spring Data repository declaration and generic ancestry"));
    for (var annotation : declaration.getAnnotations()) {
      String name = AstValues.qualified(annotation);
      FactDocument.Guard guard = guard(annotation);
      if (guard != null) model.conditions.add(guard);
      else if (!METADATA.contains(name))
        throw new IllegalArgumentException("Repository has custom or unresolved declaration annotations");
    }
    Map<String, Method> local = new HashMap<>();
    for (var method : declaration.getMethods()) {
      if (method.isStatic() || method.isPrivate()) continue;
      var parameters = method.getParameters().stream().map(p -> type(p.getType(), bindings)).toList();
      String key = method.getNameAsString() + "(" + String.join(",", parameters) + ")";
      if (local.putIfAbsent(key, new Method(file, method, parameters, Map.copyOf(bindings))) != null)
        throw new IllegalArgumentException("Repository has competing method declarations");
    }
    // A declaration in the child replaces its source parent's declaration of the same signature.
    model.methods.putAll(local);
    model.ambiguousMethods.removeAll(local.keySet());
    visiting.remove(identity);
  }

  private static String type(Type type, Map<String, String> bindings) {
    if (!type.isClassOrInterfaceType()) return "";
    ClassOrInterfaceType reference = type.asClassOrInterfaceType();
    if (reference.getTypeArguments().isPresent()) return "";
    return bindings.getOrDefault(reference.getNameWithScope(), qualified(reference.getNameWithScope(), reference));
  }

  private static String qualified(String name, Node node) {
    if (name.contains(".")) return name;
    var unit = node.findCompilationUnit().orElseThrow();
    Set<String> local = new HashSet<>();
    for (TypeDeclaration<?> declaration : unit.findAll(TypeDeclaration.class))
      if (declaration.getNameAsString().equals(name))
        local.add(declaration.getFullyQualifiedName().orElse(""));
    if (local.size() == 1) return local.iterator().next();
    var imports = unit.getImports().stream().filter(i -> !i.isStatic() && !i.isAsterisk() && i.getName().getIdentifier().equals(name))
        .map(i -> i.getNameAsString()).distinct().toList();
    if (imports.size() == 1) return imports.get(0);
    if (imports.size() > 1) return "";
    if (Set.of("Long", "Integer", "String", "Short", "Byte").contains(name)) return "java.lang." + name;
    // Wildcard imports require successful symbol resolution; never pick one by textual resemblance.
    try {
      if (node instanceof ClassOrInterfaceType reference) return reference.resolve().asReferenceType().getQualifiedName();
    } catch (RuntimeException unresolved) {
      // Same-package source names are checked against the owned inventory before use.
    }
    return unit.getPackageDeclaration().map(p -> p.getNameAsString() + "." + name).orElse(name);
  }

  private static AnnotationExpr annotation(com.github.javaparser.ast.nodeTypes.NodeWithAnnotations<?> node, String name) {
    return node.getAnnotations().stream().filter(a -> name.equals(AstValues.qualified(a))).findFirst().orElse(null);
  }

  private static boolean disabled(AnnotationExpr annotation) {
    if (annotation == null) return false;
    Expression exported = AstValues.attributes(annotation).get("exported");
    if (exported == null) return false;
    if (!exported.isBooleanLiteralExpr()) throw new IllegalArgumentException("Repository exported expression is not a boolean literal");
    return !exported.asBooleanLiteralExpr().getValue();
  }

  private static String literalPath(AnnotationExpr annotation) {
    if (annotation == null) return null;
    Expression path = AstValues.attributes(annotation).get("path");
    if (path == null) return null;
    if (!path.isStringLiteralExpr()) throw new IllegalArgumentException("Repository resource path is not literal");
    String value = path.asStringLiteralExpr().asString();
    if (value.startsWith("/")) value = value.substring(1);
    if (value.isEmpty() || value.contains("/") || value.contains("{") || value.contains("}") || value.contains("$") || value.contains("?"))
      throw new IllegalArgumentException("Repository resource path is outside bounded single-segment paths");
    return value;
  }

  private static void emit(ClassOrInterfaceDeclaration repository, String file, String path, Pair pair,
      Model model, FactDocument facts) {
    Set<String> enabled = new HashSet<>();
    if (model.crud) enabled.addAll(CRUD_NAMES);
    if (model.paging) enabled.add("findAll");
    Set<String> disabled = new HashSet<>();
    List<Method> queries = new ArrayList<>();
    for (Method method : model.methods.values()) {
      var declaration = method.declaration();
      String name = declaration.getNameAsString();
      AnnotationExpr rest = annotation(declaration, REST);
      if (declaration.getBody().isPresent() && !CRUD_NAMES.contains(name)) continue;
      boolean hidden = disabled(rest);
      if (hidden) {
        if (CRUD_NAMES.contains(name)) {
          if (!crudSignature(method, pair))
            throw new IllegalArgumentException("Disabled repository CRUD override has an unsupported signature");
          disabled.add(name);
        }
        continue;
      }
      for (var annotation : declaration.getAnnotations()) {
        String qualified = AstValues.qualified(annotation);
        if (guard(annotation) == null && !METADATA.contains(qualified) && !METHOD_METADATA.contains(qualified))
          throw new IllegalArgumentException("Repository method has custom or unresolved exposure annotations");
      }
      if (CRUD_NAMES.contains(name)) {
        if (!crudSignature(method, pair))
          throw new IllegalArgumentException("Repository CRUD override has an unresolved or unsupported signature");
        enabled.add(name);
      } else if (query(declaration)) {
        if (queries.stream().anyMatch(q -> q.declaration().getNameAsString().equals(name)))
          throw new IllegalArgumentException("Repository query overload routes are ambiguous");
        queries.add(method);
      } else if (!Set.of("count", "existsById", "saveAll", "findAllById", "deleteAll", "deleteAllById", "flush", "saveAndFlush", "saveAllAndFlush", "deleteAllInBatch", "deleteAllByIdInBatch", "deleteInBatch", "getOne", "getById", "getReferenceById").contains(name))
        coverage(facts, method.file(), declaration, "Repository method is outside supported CRUD/query operation conventions");
    }
    enabled.removeAll(disabled);
    List<String> collection = new ArrayList<>();
    if (enabled.contains("findAll")) collection.addAll(List.of("GET", "HEAD"));
    if (enabled.contains("save")) collection.add("POST");
    List<String> item = new ArrayList<>();
    if (enabled.contains("findById")) item.addAll(List.of("GET", "HEAD"));
    if (enabled.contains("save")) item.addAll(List.of("PUT", "PATCH"));
    // Partial delete suppression cannot prove which overload Spring will select.
    if ((enabled.contains("delete") || enabled.contains("deleteById")) && !disabled.contains("delete") && !disabled.contains("deleteById")) item.add("DELETE");
    else if ((enabled.contains("delete") || enabled.contains("deleteById"))
        && disabled.contains("delete") != disabled.contains("deleteById")) {
      Method suppressed = model.methods.values().stream()
          .filter(m -> Set.of("delete", "deleteById").contains(m.declaration().getNameAsString())
              && disabled.contains(m.declaration().getNameAsString())).findFirst().orElseThrow();
      coverage(facts, suppressed.file(), suppressed.declaration(),
          "Partial delete overload suppression leaves DELETE exposure uncertain; no DELETE operation inferred");
    }
    Set<String> paths = new HashSet<>();
    for (Method method : queries) {
      String suffix = literalPath(annotation(method.declaration(), REST));
      if (suffix == null) suffix = method.declaration().getNameAsString();
      if (!paths.add(suffix)) throw new IllegalArgumentException("Repository query resource paths are ambiguous");
    }
    endpoint(file, repository, path, collection, model, null,
        operationMethods(model, enabled, Set.of("findAll", "save")), facts);
    endpoint(file, repository, path + "/{id}", item, model, null,
        operationMethods(model, enabled, Set.of("findById", "save", "delete", "deleteById")), facts);
    if (!queries.isEmpty()) endpoint(file, repository, path + "/search", List.of("GET", "HEAD"), model, null, List.of(), facts);
    for (Method method : queries) {
      String suffix = literalPath(annotation(method.declaration(), REST));
      if (suffix == null) suffix = method.declaration().getNameAsString();
      endpoint(file, repository, path + "/search/" + suffix, List.of("GET", "HEAD"), model, method, List.of(method), facts);
    }
    if (collection.isEmpty() && item.isEmpty() && queries.isEmpty())
      coverage(facts, file, repository, "Repository declares no supported exported CRUD or query operations");
  }

  private static boolean crudSignature(Method method, Pair pair) {
    String name = method.declaration().getNameAsString();
    var parameters = method.parameters();
    if (name.equals("findAll")) return parameters.isEmpty() || parameters.size() == 1
        && Set.of("org.springframework.data.domain.Pageable", "org.springframework.data.domain.Sort").contains(parameters.get(0));
    if (parameters.size() != 1) return false;
    String expected = Set.of("findById", "deleteById").contains(name) ? pair.id() : pair.domain();
    if (parameters.get(0).equals(expected)) return true;
    return name.equals("save") && method.declaration().getTypeParameters().stream().anyMatch(t ->
        parameters.get(0).endsWith("." + t.getNameAsString()) && t.getTypeBound().stream().anyMatch(b -> type(b, method.bindings()).equals(expected)));
  }

  private static boolean query(MethodDeclaration method) {
    String name = method.getNameAsString();
    return Set.of("find", "read", "get", "query", "search", "stream", "count", "exists").stream()
        .anyMatch(prefix -> name.startsWith(prefix) && name.indexOf("By", prefix.length()) >= prefix.length())
        || method.getAnnotations().stream().anyMatch(a -> AstValues.qualified(a).equals("org.springframework.data.jpa.repository.Query"));
  }

  private static FactDocument.Guard guard(AnnotationExpr annotation) {
    String name = AstValues.qualified(annotation);
    if (name.equals("org.springframework.context.annotation.Profile"))
      return new FactDocument.Guard("profile", annotation.toString());
    if (name.equals("org.springframework.context.annotation.Conditional")
        || name.startsWith("org.springframework.boot.autoconfigure.condition."))
      return new FactDocument.Guard("custom", annotation.toString());
    return null;
  }

  private static List<Method> operationMethods(Model model, Set<String> enabled, Set<String> names) {
    return model.methods.values().stream().filter(m ->
        enabled.contains(m.declaration().getNameAsString()) && names.contains(m.declaration().getNameAsString())).toList();
  }

  private static void endpoint(String file, ClassOrInterfaceDeclaration repository, String path,
      List<String> methods, Model model, Method query, List<Method> guardedMethods, FactDocument facts) {
    if (methods.isEmpty()) return;
    List<FactDocument.Witness> witnesses = new ArrayList<>(model.witnesses);
    if (query != null) witnesses.add(new FactDocument.Witness(query.file(), AstValues.line(query.declaration()), "Declared repository query method"));
    List<FactDocument.Guard> conditions = new ArrayList<>(model.conditions);
    for (Method method : guardedMethods)
      for (var annotation : method.declaration().getAnnotations()) {
        FactDocument.Guard guard = guard(annotation);
        if (guard != null) conditions.add(guard);
      }
    facts.endpoints.add(new FactDocument.Endpoint(file, AstValues.line(repository), List.of(path), false,
        !conditions.isEmpty(), methods, null, List.of("application/hal+json"), null,
        "framework_convention", witnesses.stream().distinct().toList(), conditions.stream().distinct().toList()));
  }

  private static boolean customConfiguration(CompilationUnit unit) {
    Set<String> customization = Set.of("RepositoryRestConfigurer", "RepositoryRestConfiguration", "ExposureConfiguration", "RepositoryDetectionStrategy");
    return unit.findAll(ClassOrInterfaceType.class).stream().anyMatch(t ->
        customization.contains(t.getNameAsString()) && qualified(t.getNameWithScope(), t).startsWith("org.springframework.data.rest."))
        || unit.findAll(AnnotationExpr.class).stream().anyMatch(a -> Set.of(
            "org.springframework.data.rest.webmvc.config.RepositoryRestMvcConfiguration",
            "org.springframework.data.rest.webmvc.config.EnableSpringDataWebSupport").contains(AstValues.qualified(a)));
  }

  private static void coverage(FactDocument facts, String file, Node node, String detail) {
    facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(node), "Spring Data REST: " + detail));
  }
}
