package maze.facts;

import static maze.facts.AstValues.annotationFacts;
import static maze.facts.AstValues.line;
import static maze.facts.AstValues.simple;
import static maze.facts.RouteAnnotations.paths;
import static maze.facts.RouteAnnotations.uncertain;
import static maze.facts.RouteAnnotations.versioned;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import com.github.javaparser.ast.nodeTypes.NodeWithAnnotations;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Declared HTTP endpoints, clients, response types and source coverage. */
final class HttpDeclarationExtractor {
  private static final Set<String> CONTROLLER_ANNOTATIONS =
      Set.of("RestController", "Controller", "Path");
  private static final Set<String> ENDPOINT_ANNOTATIONS =
      Set.of(
          "GET",
          "POST",
          "PUT",
          "PATCH",
          "DELETE",
          "HEAD",
          "OPTIONS",
          "RequestMapping",
          "GetMapping",
          "PostMapping",
          "PutMapping",
          "PatchMapping",
          "DeleteMapping");
  private static final Set<String> RESPONSE_BODY_ANNOTATIONS =
      Set.of("RestController", "Path", "ResponseBody");
  private static final Set<String> CLIENT_ANNOTATIONS = Set.of("FeignClient", "RegisterRestClient");
  private static final Set<String> REPOSITORY_TYPES = Set.of(
      "org.springframework.data.repository.Repository", "org.springframework.data.repository.CrudRepository",
      "org.springframework.data.repository.ListCrudRepository", "org.springframework.data.repository.PagingAndSortingRepository",
      "org.springframework.data.jpa.repository.JpaRepository",
      "org.springframework.data.repository.ListPagingAndSortingRepository",
      "org.springframework.data.repository.reactive.ReactiveCrudRepository",
      "org.springframework.data.repository.reactive.ReactiveSortingRepository",
      "org.springframework.data.mongodb.repository.MongoRepository",
      "org.springframework.data.mongodb.repository.ReactiveMongoRepository",
      "org.springframework.data.r2dbc.repository.R2dbcRepository",
      "org.springframework.data.neo4j.repository.Neo4jRepository",
      "org.springframework.data.neo4j.repository.GraphRepository",
      "org.springframework.data.cassandra.repository.CassandraRepository",
      "org.springframework.data.elasticsearch.repository.ElasticsearchRepository");
  private static final Set<String> UNSUPPORTED_HTTP_PACKAGES =
      Set.of(
          "io.micronaut",
          "io.helidon",
          "io.javalin",
          "org.eclipse.vertx",
          "java.net.http",
          "okhttp3",
          "org.apache.http",
          "org.apache.hc",
          "jakarta.ws.rs.client",
          "javax.ws.rs.client",
          "org.springframework.web.servlet.function",
          "org.springframework.web.reactive.function.server");

  private HttpDeclarationExtractor() {}

  static void extract(
      CompilationUnit unit, String file, FactDocument facts, JavaSourceInputs inputs,
      List<CompilationUnit> units) {
    collectControllers(unit, file, facts);
    collectInheritedControllers(unit, file, facts, inputs, units);
    SpringDataRestExtractor.extract(unit, file, facts, inputs);
    collectUnsupportedImports(unit, file, facts);
    collectClients(unit, file, facts, inputs);
    collectResilienceCustomizations(unit, file, facts);
    collectResponses(unit, file, facts);
  }

  private static void collectControllers(CompilationUnit unit, String file, FactDocument facts) {
    for (ClassOrInterfaceDeclaration cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
      if (cls.isInterface()
          || cls.getAnnotations().stream()
              .noneMatch(a -> CONTROLLER_ANNOTATIONS.contains(simple(a)))) continue;
      List<String> fields = new ArrayList<>();
      for (var field : cls.getFields())
        if (!field.isStatic())
          for (var variable : field.getVariables()) fields.add(variable.getType().asString());
      facts.controllers.add(
          new FactDocument.Controller(file, line(cls), cls.getNameAsString(), fields,
              repositoryFields(cls)));
      var prefixes = paths(cls.getAnnotations());
      for (var method : cls.getMethods()) {
        if (method.getAnnotations().stream()
            .noneMatch(a -> ENDPOINT_ANNOTATIONS.contains(simple(a)))) continue;
        RequestExtractor.payloads(cls, method, file, facts.payloads);
        boolean api =
            cls.getAnnotations().stream()
                    .anyMatch(a -> RESPONSE_BODY_ANNOTATIONS.contains(simple(a)))
                || method.getAnnotations().stream().anyMatch(a -> simple(a).equals("ResponseBody"))
                || method.getType().getAnnotations().stream()
                    .anyMatch(a -> simple(a).equals("ResponseBody"));
        var suffixes = paths(method.getAnnotations());
        List<String> routes = new ArrayList<>();
        boolean unresolved = ProviderResponseFacts.unresolvedPaths(prefixes)
            || ProviderResponseFacts.unresolvedPaths(suffixes);
        if (!unresolved && prefixes != null && suffixes != null)
          for (String prefix : prefixes)
            for (String suffix : suffixes) {
              String base = prefix.replaceFirst("^/", "");
              String tail = suffix.replaceFirst("^/", "");
              // Trim only the join boundary, never the declared route's terminal slash.
              String joined = suffix.isEmpty() ? base : base.replaceFirst("/$", "") + "/" + tail;
              routes.add("/" + joined.replaceFirst("^/", ""));
            }
        var methods = ProviderResponseFacts.methods(cls, method);
        (api ? facts.endpoints : facts.viewEndpoints).add(
            new FactDocument.Endpoint(
                file,
                line(method),
                routes,
                versioned(cls.getAnnotations()) || versioned(method.getAnnotations()),
                unresolved || uncertain(cls.getAnnotations()) || uncertain(method.getAnnotations()),
                methods,
                ProviderResponseFacts.responseType(cls, method),
                ProviderResponseFacts.media(cls, method),
                methods == null ? null : ProviderResponseFacts.declaredMedia(cls, method)));
      }
    }
  }

  private static List<FactDocument.RepositoryField> repositoryFields(ClassOrInterfaceDeclaration cls) {
    List<FactDocument.RepositoryField> fields = new ArrayList<>();
    for (var field : cls.getFields()) {
      if (field.isStatic()) continue;
      for (var variable : field.getVariables()) {
        String qualified;
        try {
          qualified = knownRepository(variable.getType());
          if (qualified == null) {
            var type = variable.getType().resolve();
            if (!type.isReferenceType()) continue;
            var reference = type.asReferenceType();
            var declaration = reference.getTypeDeclaration().flatMap(d -> d.toAst()).orElse(null);
            if (!(declaration instanceof ClassOrInterfaceDeclaration repository)
                || !repositoryType(repository, new HashSet<>())) continue;
            qualified = reference.getQualifiedName();
          }
        } catch (RuntimeException unresolved) { continue; }
        List<FactDocument.RepositoryCall> calls = new ArrayList<>();
        for (var call : cls.findAll(MethodCallExpr.class)) {
          if (!AstValues.ancestor(call, ClassOrInterfaceDeclaration.class).filter(c -> c == cls).isPresent()
              || call.getScope().isEmpty() || anonymousBody(call, cls)) continue;
          var scope = call.getScope().get();
          Node declaration;
          try {
            if (scope.isNameExpr()) declaration = scope.asNameExpr().resolve().toAst().orElse(null);
            else if (scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr())
              declaration = scope.asFieldAccessExpr().resolve().toAst().orElse(null);
            else continue;
          } catch (RuntimeException unresolved) { continue; }
          if (declaration instanceof FieldDeclaration resolved && resolved.getVariables().size() == 1)
            declaration = resolved.getVariable(0);
          if (declaration != variable) continue;
          var position = call.getName().getBegin().orElseThrow();
          calls.add(new FactDocument.RepositoryCall(position.line, position.column, call.getNameAsString()));
        }
        fields.add(new FactDocument.RepositoryField(variable.getNameAsString(), qualified, line(variable), calls));
      }
    }
    return fields;
  }

  private static boolean anonymousBody(Node call, Node controller) {
    for (Node parent = call.getParentNode().orElse(null); parent != null && parent != controller;
         parent = parent.getParentNode().orElse(null))
      if (parent instanceof ObjectCreationExpr creation && creation.getAnonymousClassBody().isPresent()
          && creation.getAnonymousClassBody().get().stream().anyMatch(member -> member.isAncestorOf(call)))
        return true;
    return false;
  }

  static String knownRepository(com.github.javaparser.ast.type.Type type) {
    if (!type.isClassOrInterfaceType()) return null;
    String spelling = type.asClassOrInterfaceType().getNameWithScope();
    return REPOSITORY_TYPES.stream()
        .filter(known -> ProgrammaticRequestFacts.qualified(spelling, known, type)).findFirst().orElse(null);
  }

  static boolean repositoryType(ClassOrInterfaceDeclaration cls, Set<String> seen) {
    String name = cls.getFullyQualifiedName().orElse(cls.getNameAsString());
    if (seen.size() >= 16 || !seen.add(name)) return false;
    if (cls.getAnnotations().stream().anyMatch(a -> AstValues.qualified(a).equals("org.springframework.stereotype.Repository")))
      return true;
    var parents = new ArrayList<>(cls.getExtendedTypes());
    parents.addAll(cls.getImplementedTypes());
    for (var parent : parents) {
      if (knownRepository(parent) != null) return true;
      try {
        var declaration = parent.resolve().asReferenceType().getTypeDeclaration().flatMap(d -> d.toAst()).orElse(null);
        if (declaration instanceof ClassOrInterfaceDeclaration source && repositoryType(source, seen)) return true;
      } catch (RuntimeException unresolved) { /* Unresolved ancestry is not repository proof. */ }
    }
    return false;
  }

  private static final String SPRING = "org.springframework.web.bind.annotation.";
  private static final Set<String> PROVIDER_MARKERS = Set.of(
      "java.lang.Override", "java.lang.Deprecated", "java.lang.SuppressWarnings",
      "javax.annotation.Generated", "javax.annotation.processing.Generated", "jakarta.annotation.Generated",
      "jakarta.enterprise.context.ApplicationScoped", "javax.enterprise.context.ApplicationScoped",
      "jakarta.enterprise.context.RequestScoped", "javax.enterprise.context.RequestScoped",
      "jakarta.enterprise.context.Dependent", "javax.enterprise.context.Dependent",
      "jakarta.inject.Singleton", "javax.inject.Singleton",
      "org.springframework.stereotype.Controller", SPRING + "RestController", SPRING + "ResponseBody");
  private record ProviderInterface(String file, ClassOrInterfaceDeclaration declaration) {}
  private record ProviderMethod(ProviderInterface owner, MethodDeclaration declaration) {}

  private static boolean jax(String name) {
    return name.startsWith("jakarta.ws.rs.") || name.startsWith("javax.ws.rs.");
  }

  private static boolean providerMapping(AnnotationExpr annotation, boolean spring) {
    String name = AstValues.qualified(annotation);
    String local = simple(annotation);
    return spring ? name.equals(SPRING + local) && ENDPOINT_ANNOTATIONS.contains(local)
        : (name.equals("jakarta.ws.rs." + local) || name.equals("javax.ws.rs." + local))
            && (ENDPOINT_ANNOTATIONS.contains(local) || local.equals("Path"));
  }

  private static boolean providerMetadata(NodeWithAnnotations<?> node) {
    return node.getAnnotations().stream().allMatch(annotation -> {
      String name = AstValues.qualified(annotation);
      return PROVIDER_MARKERS.contains(name) || providerMapping(annotation, true)
          || jax(name) && Set.of("Produces", "Consumes").contains(simple(annotation))
          || providerMapping(annotation, false)
          || name.startsWith("org.eclipse.microprofile.openapi.annotations.")
          || name.startsWith("io.swagger.v3.oas.annotations.");
    });
  }

  private static boolean providerMetadata(NodeWithAnnotations<?> node, boolean spring) {
    return providerMetadata(node) && node.getAnnotations().stream().noneMatch(a -> {
      String name = AstValues.qualified(a);
      return spring ? jax(name) : name.startsWith(SPRING);
    });
  }

  private static boolean responseBody(NodeWithAnnotations<?> node) {
    return node.getAnnotations().stream().anyMatch(a ->
        Set.of(SPRING + "RestController", SPRING + "ResponseBody").contains(AstValues.qualified(a)));
  }

  private static String providerSignature(MethodDeclaration method) {
    if (!method.getTypeParameters().isEmpty()) return null;
    List<String> parameters = new ArrayList<>();
    for (var parameter : method.getParameters()) {
      String name = AstValues.contractType(parameter.getType());
      if (name.startsWith("?")) return null;
      try {
        parameters.add(parameter.getType().resolve().erasure().describe() + (parameter.isVarArgs() ? "[]" : ""));
      } catch (RuntimeException unresolved) { return null; }
    }
    return method.getNameAsString() + "(" + String.join(",", parameters) + ")";
  }

  private static void providerCoverage(FactDocument facts, String file, com.github.javaparser.ast.Node node, String detail) {
    facts.coverage.add(new FactDocument.Coverage(file, line(node), "Inherited provider: " + detail));
  }

  private static boolean providerPrefix(ClassOrInterfaceDeclaration cls, boolean spring) {
    return cls.getAnnotations().stream().anyMatch(a -> AstValues.qualified(a).equals(spring
        ? SPRING + "RequestMapping" : "jakarta.ws.rs.Path")
        || !spring && AstValues.qualified(a).equals("javax.ws.rs.Path"));
  }

  private static List<String> providerRoutes(ClassOrInterfaceDeclaration prefix, MethodDeclaration method) {
    var prefixes = paths(prefix.getAnnotations());
    var suffixes = paths(method.getAnnotations());
    if (prefixes == null || suffixes == null || ProviderResponseFacts.unresolvedPaths(prefixes)
        || ProviderResponseFacts.unresolvedPaths(suffixes) || uncertain(prefix.getAnnotations()) || uncertain(method.getAnnotations())) return null;
    List<String> routes = new ArrayList<>();
    for (String prefixValue : prefixes) for (String suffix : suffixes) {
      String base = prefixValue.replaceFirst("^/", "");
      String tail = suffix.replaceFirst("^/", "");
      String joined = suffix.isEmpty() ? base : base.replaceFirst("/$", "") + "/" + tail;
      routes.add("/" + joined.replaceFirst("^/", ""));
    }
    return routes;
  }

  private static CompilationUnit providerMappingContext(com.github.javaparser.ast.Node source) {
    var context = new CompilationUnit();
    for (var imported : source.findCompilationUnit().orElseThrow().getImports()) context.addImport(imported.clone());
    return context;
  }

  private static List<String> providerMethods(ClassOrInterfaceDeclaration prefix,
      MethodDeclaration method, boolean spring) {
    // Reuse qualified mapping checks without treating inherited return schemas as proven wire types.
    var owner = prefix.clone();
    providerMappingContext(prefix).addType(owner);
    owner.getImplementedTypes().clear();
    owner.getExtendedTypes().clear();
    owner.getAnnotations().clear();
    owner.addMarkerAnnotation(spring ? SPRING + "RestController" : "jakarta.ws.rs.Path");
    for (var annotation : prefix.getAnnotations())
      if (spring && AstValues.qualified(annotation).equals(SPRING + "RequestMapping")) {
        var copy = annotation.clone();
        copy.setName(AstValues.qualified(annotation));
        owner.addAnnotation(copy);
      }
    var mapped = method.clone();
    providerMappingContext(method).addClass("MazeProviderMapping").addMember(mapped);
    mapped.setPublic(true);
    for (int i = 0; i < mapped.getAnnotations().size(); i++) {
      String name = AstValues.qualified(method.getAnnotation(i));
      if (!name.isEmpty()) mapped.getAnnotation(i).setName(name.replace("javax.ws.rs.", "jakarta.ws.rs."));
    }
    return ProviderResponseFacts.methods(owner, mapped);
  }

  private static boolean directProvider(ClassOrInterfaceDeclaration cls) {
    return cls.getAnnotations().stream().anyMatch(a -> Set.of(SPRING + "RestController",
        "org.springframework.stereotype.Controller", "jakarta.ws.rs.Path", "javax.ws.rs.Path").contains(AstValues.qualified(a)));
  }

  private static ProviderInterface providerInterface(com.github.javaparser.ast.type.ClassOrInterfaceType type,
      Map<String, ProviderInterface> sources) {
    try { return sources.get(type.resolve().asReferenceType().getQualifiedName()); }
    catch (RuntimeException unresolved) { return null; }
  }

  private static boolean providerInterfaceEvidence(ClassOrInterfaceDeclaration declaration) {
    return declaration.getAnnotations().stream().anyMatch(a -> providerMapping(a, true) || providerMapping(a, false))
        || declaration.getMethods().stream().flatMap(m -> m.getAnnotations().stream())
            .anyMatch(a -> providerMapping(a, true) || providerMapping(a, false));
  }

  private static boolean providerCandidate(ClassOrInterfaceDeclaration cls, Set<Path> owned) {
    if (directProvider(cls)) return true;
    for (var implemented : cls.getImplementedTypes()) {
      try {
        var ast = implemented.resolve().asReferenceType().getTypeDeclaration().flatMap(type -> type.toAst());
        if (ast.isEmpty() || !(ast.get() instanceof ClassOrInterfaceDeclaration declaration)) continue;
        var source = declaration.findCompilationUnit().flatMap(CompilationUnit::getStorage);
        if (source.isPresent() && owned.contains(source.get().getPath().toAbsolutePath().normalize())
            && providerInterfaceEvidence(declaration)) return true;
      } catch (RuntimeException unresolved) { /* No owned HTTP declaration establishes provider intent. */ }
    }
    return false;
  }

  private static void collectInheritedControllers(CompilationUnit unit, String file,
      FactDocument facts, JavaSourceInputs inputs, List<CompilationUnit> units) {
    Set<Path> owned = Set.copyOf(inputs.sourceFiles());
    var implementations = unit.findAll(ClassOrInterfaceDeclaration.class).stream()
        .filter(cls -> !cls.isInterface() && !cls.isAbstract() && !cls.getImplementedTypes().isEmpty()
            && providerCandidate(cls, owned)).toList();
    if (implementations.isEmpty()) return;
    Map<String, ProviderInterface> sources = new HashMap<>();
    try {
      for (var sourceUnit : units) {
        Path path = sourceUnit.getStorage().orElseThrow().getPath().toAbsolutePath().normalize();
        if (!owned.contains(path)) throw new IllegalArgumentException("Interface inventory includes non-owned sources");
        String relative = inputs.root().relativize(path).toString().replace('\\', '/');
        for (var declaration : sourceUnit.findAll(ClassOrInterfaceDeclaration.class)) {
          if (!declaration.isInterface()) continue;
          String name = declaration.getFullyQualifiedName().orElseThrow();
          if (sources.putIfAbsent(name, new ProviderInterface(relative, declaration)) != null)
            throw new IllegalArgumentException("Owned interface identities are ambiguous");
        }
      }
    } catch (Exception failure) {
      for (var cls : implementations)
        if (directProvider(cls)) providerCoverage(facts, file, cls, "Owned interface inventory is unavailable");
      return;
    }
    for (var cls : implementations) {
      if (!directProvider(cls) && cls.getImplementedTypes().stream()
          .noneMatch(type -> {
            var source = providerInterface(type, sources);
            return source != null && providerInterfaceEvidence(source.declaration());
          })) continue;
      boolean spring = cls.getAnnotations().stream().anyMatch(a -> Set.of(
          SPRING + "RestController", "org.springframework.stereotype.Controller").contains(AstValues.qualified(a)));
      if (!cls.getExtendedTypes().isEmpty() || !cls.getTypeParameters().isEmpty() || !providerMetadata(cls, spring)) {
        providerCoverage(facts, file, cls, "Superclass, generic or custom provider registration is not modeled");
        continue;
      }
      Map<String, List<ProviderMethod>> inherited = new HashMap<>();
      boolean complete = true;
      for (var implemented : cls.getImplementedTypes()) {
        ProviderInterface source = providerInterface(implemented, sources);
        if (source == null || implemented.getTypeArguments().isPresent()
            || !source.declaration().getTypeParameters().isEmpty()
            || !source.declaration().getExtendedTypes().isEmpty()
            || !providerMetadata(source.declaration(), spring)
            || source.declaration().getMethods().stream().anyMatch(m -> m.getBody().isPresent())) {
          complete = false;
          continue;
        }
        for (var declaration : source.declaration().getMethods()) {
          if (declaration.isStatic() || declaration.isPrivate()) continue;
          String signature = providerSignature(declaration);
          if (signature == null) { complete = false; continue; }
          inherited.computeIfAbsent(signature, ignored -> new ArrayList<>()).add(new ProviderMethod(source, declaration));
        }
      }
      boolean localPrefix = providerPrefix(cls, spring);
      if (!localPrefix && cls.getImplementedTypes().size() > 1
          && cls.getImplementedTypes().stream().map(type -> providerInterface(type, sources))
              .anyMatch(source -> source != null && providerPrefix(source.declaration(), spring))) complete = false;
      if (!complete) providerCoverage(facts, file, cls,
          "Ancestry requires unique owned direct interfaces and concrete signatures; foreign, generic, default and custom methods remain unknown");
      for (var method : cls.getMethods()) {
        if (!method.isPublic() || method.isStatic() || method.getBody().isEmpty()) continue;
        boolean ownMapping = method.getAnnotations().stream().anyMatch(a -> providerMapping(a, spring));
        if (ownMapping) {
          if (spring && !responseBody(cls) && !responseBody(method)) continue;
          if (!providerMetadata(method, spring) || !localPrefix && !complete) continue;
          String signature = providerSignature(method);
          var candidates = signature == null ? List.<ProviderMethod>of() : inherited.getOrDefault(signature, List.of());
          var inheritedPrefix = !localPrefix && candidates.size() == 1
              && providerPrefix(candidates.get(0).owner().declaration(), spring) ? candidates.get(0).owner() : null;
          if (spring && inheritedPrefix == null && !localPrefix) {
            var roots = cls.getImplementedTypes().stream().map(type -> providerInterface(type, sources))
                .filter(source -> source != null && providerPrefix(source.declaration(), true)).toList();
            if (roots.size() == 1) inheritedPrefix = roots.get(0);
          }
          var prefix = inheritedPrefix == null ? cls : inheritedPrefix.declaration();
          var routes = providerRoutes(prefix, method);
          var verbs = providerMethods(prefix, method, spring);
          if (routes == null || verbs == null || !directProvider(cls) && inheritedPrefix == null) continue;
          List<FactDocument.Witness> witnesses = new ArrayList<>();
          witnesses.add(new FactDocument.Witness(file, line(cls), "Concrete provider implementation"));
          witnesses.add(new FactDocument.Witness(file, line(method), "Concrete HTTP method mapping"));
          if (inheritedPrefix != null)
            witnesses.add(new FactDocument.Witness(inheritedPrefix.file(), line(prefix), "Owned interface route prefix"));
          List<FactDocument.Guard> conditions = !spring && !localPrefix
              ? List.of(new FactDocument.Guard("custom", "Provider registration and interface-level JAX-RS routing are not established by source declarations")) : List.of();
          facts.endpoints.removeIf(endpoint -> endpoint.file().equals(file) && endpoint.line() == line(method));
          facts.endpoints.add(new FactDocument.Endpoint(file, line(method), routes,
              versioned(prefix.getAnnotations()) || versioned(method.getAnnotations()), !conditions.isEmpty(),
              verbs, null, null, null, "direct_source", List.copyOf(witnesses), conditions));
          continue;
        }
        if (!complete) continue;
        String signature = providerSignature(method);
        var candidates = signature == null ? List.<ProviderMethod>of() : inherited.getOrDefault(signature, List.of());
        if (candidates.isEmpty()) {
          if (inherited.values().stream().flatMap(List::stream).anyMatch(candidate ->
              candidate.declaration().getNameAsString().equals(method.getNameAsString())
                  && candidate.declaration().getParameters().size() == method.getParameters().size()
                  && candidate.declaration().getAnnotations().stream().anyMatch(a -> providerMapping(a, spring))))
            providerCoverage(facts, file, method, "Implementation signature has no unique owned interface binding");
          continue;
        }
        if (candidates.size() != 1 || !providerMetadata(method, spring)
            || cls.getMethods().stream().filter(m -> signature.equals(providerSignature(m))).count() != 1) {
          providerCoverage(facts, file, method, "Competing interface declarations or custom implementation annotations leave mapping unknown");
          continue;
        }
        var candidate = candidates.get(0);
        var declaration = candidate.declaration();
        var parent = candidate.owner().declaration();
        if (declaration.getAnnotations().stream().noneMatch(a -> providerMapping(a, spring))) {
          if (declaration.getAnnotations().stream().anyMatch(a -> ENDPOINT_ANNOTATIONS.contains(simple(a))))
            providerCoverage(facts, file, method, "Custom or unresolved HTTP annotation is not a supported provider mapping");
          continue;
        }
        if (!providerMetadata(declaration, spring) || !spring && java.util.stream.Stream.concat(
            method.getAnnotations().stream(), method.getParameters().stream().flatMap(p -> p.getAnnotations().stream()))
            .anyMatch(a -> jax(AstValues.qualified(a)))) {
          providerCoverage(facts, file, method, "Custom declarations or concrete JAX-RS annotations suppress inherited mapping");
          continue;
        }
        if (spring && !responseBody(cls) && !responseBody(method) && !responseBody(declaration)) continue;
        var prefix = localPrefix ? cls : parent;
        var verbs = providerMethods(prefix, declaration, spring);
        if (verbs == null) {
          providerCoverage(facts, file, method, "HTTP verb or route declarations are ambiguous or unresolved");
          continue;
        }
        var routes = providerRoutes(prefix, declaration);
        if (routes == null) {
          providerCoverage(facts, file, method, "Inherited route expressions are unresolved");
          continue;
        }
        List<FactDocument.Guard> conditions = !spring && !localPrefix
            ? List.of(new FactDocument.Guard("custom",
                "Provider registration and interface-level JAX-RS routing are not established by source declarations"))
            : List.of();
        facts.endpoints.add(new FactDocument.Endpoint(file, line(method), routes,
            versioned(prefix.getAnnotations()) || versioned(declaration.getAnnotations()), !conditions.isEmpty(),
            verbs, null, null, null, "direct_source", List.of(
                new FactDocument.Witness(file, line(cls), "Concrete provider implementation"),
                new FactDocument.Witness(file, line(method), "Concrete HTTP implementation method"),
                new FactDocument.Witness(candidate.owner().file(), line(parent), "Owned provider interface declaration"),
                new FactDocument.Witness(candidate.owner().file(), line(declaration), "Inherited HTTP method mapping")), conditions));
      }
    }
  }

  private static void collectUnsupportedImports(
      CompilationUnit unit, String file, FactDocument facts) {
    for (var imported : unit.getImports()) {
      String name = imported.getNameAsString();
      if (name.equals("org.springframework.web.service.annotation")
          || name.startsWith("org.springframework.web.service.annotation.")) {
        facts.coverage.add(new FactDocument.Coverage(file, line(imported),
            "Spring HTTP Service provider mappings and payloads remain outside the method-only proxy model."));
      }
      if (UNSUPPORTED_HTTP_PACKAGES.stream()
          .anyMatch(prefix -> name.equals(prefix) || name.startsWith(prefix + ".")))
        facts.coverage.add(
            new FactDocument.Coverage(
                file,
                line(imported),
                "Source uses an HTTP framework/client API outside supported Spring/Quarkus"
                    + " extraction; calls or endpoints may be omitted."));
    }
  }

  private static void collectClients(
      CompilationUnit unit, String file, FactDocument facts, JavaSourceInputs inputs) {
    for (var cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
      if (!cls.getAnnotations().stream().anyMatch(a -> CLIENT_ANNOTATIONS.contains(simple(a))))
        continue;
      if (!cls.isInterface()) {
        facts.coverage.add(
            new FactDocument.Coverage(
                file,
                line(cls),
                "Recognized client annotation is not on an interface; client operations are not"
                    + " extracted."));
        continue;
      }
      if (!cls.getExtendedTypes().isEmpty())
        facts.coverage.add(
            new FactDocument.Coverage(
                file,
                line(cls),
                "Inherited client methods require unique owned source declarations; class-level"
                    + " routing, ambiguous/external ancestry and generic substitution remain bounded."));
      List<FactDocument.ClientMethod> methods = new ArrayList<>();
      List<InheritedClientMethods.SourceMethod> declarations = new ArrayList<>();
      for (var method : cls.getMethods()) {
        if (method.getBody().isPresent()) continue;
        declarations.add(new InheritedClientMethods.SourceMethod(file, method));
      }
      declarations.addAll(InheritedClientMethods.extract(cls, file, inputs, facts));
      for (var declaration : declarations) {
        var method = declaration.method();
        methods.add(
            new FactDocument.ClientMethod(
                declaration.file(),
                line(method),
                method.getEnd().orElseThrow().line,
                method.getName().getBegin().orElseThrow().column,
                method.getNameAsString(),
                annotationFacts(method.getAnnotations()),
                String.join(", ", method.getParameters().stream().map(p -> p.toString()).toList()),
                method.getType().asString()));
        if (method.getParentNode().orElse(null) != cls)
          RequestExtractor.clientRequest(cls, method, declaration.file(), facts.requests);
      }
      facts.clients.add(
          new FactDocument.Client(file, line(cls), annotationFacts(cls.getAnnotations()), methods,
              cls.getFullyQualifiedName().orElse(""), !cls.getExtendedTypes().isEmpty()));
    }
  }

  private static void collectResilienceCustomizations(CompilationUnit unit, String file, FactDocument facts) {
    // Custom client components can invalidate the modeled standard-client defaults.
    for (var imported : unit.getImports()) {
      String name = imported.getNameAsString();
      if (Set.of("feign.Request", "feign.Request.Options", "feign.Feign", "feign.Feign.Builder",
          "feign.Capability", "feign.Client", "org.eclipse.microprofile.rest.client.RestClientBuilder",
          "io.quarkus.rest.client.reactive.QuarkusRestClientBuilder", "io.vertx.core.http.HttpClientOptions",
          "io.smallrye.faulttolerance.api.ApplyGuard", "io.smallrye.faulttolerance.api.FaultTolerance",
          "jakarta.ws.rs.ext.ContextResolver", "javax.ws.rs.ext.ContextResolver",
          "org.eclipse.microprofile.rest.client.spi.RestClientListener",
          "org.eclipse.microprofile.rest.client.spi.RestClientBuilderListener",
          "io.quarkus.rest.client.reactive.ClientHeadersFactory").contains(name)
          || imported.isAsterisk() && Set.of("feign", "io.smallrye.faulttolerance.api").contains(name))
        facts.customizations.add(new FactDocument.Coverage(file, line(imported),
            "Resilience customization: imported client options, builder, transport or programmatic guard; effective protection is unknown."));
    }
    for (var type : unit.findAll(com.github.javaparser.ast.type.ClassOrInterfaceType.class)) {
      if (Set.of("feign.Request.Options", "feign.Feign.Builder", "feign.Capability", "feign.Client",
          "io.vertx.core.http.HttpClientOptions").contains(type.asString()))
        facts.customizations.add(new FactDocument.Coverage(file, line(type),
            "Resilience customization: fully qualified client component; effective protection is unknown."));
    }
    for (var annotation : unit.findAll(com.github.javaparser.ast.expr.AnnotationExpr.class)) {
      if (Set.of("EnableFeignClients", "FeignClient").contains(simple(annotation))
          && AstValues.attributes(annotation).keySet().stream()
              .anyMatch(k -> Set.of("configuration", "defaultConfiguration").contains(k)))
        facts.customizations.add(new FactDocument.Coverage(file, line(annotation),
            "Resilience customization: explicit Feign configuration; effective protection is unknown."));
    }
  }

  private static void collectResponses(CompilationUnit unit, String file, FactDocument facts) {
    for (MethodDeclaration method : unit.findAll(MethodDeclaration.class)) {
      if (method.getAnnotations().isEmpty()) continue;
      RequestExtractor.clientRequest(method, file, facts.requests);
      var response = method.getType();
      if (response.isClassOrInterfaceType()) {
        var wrapper = response.asClassOrInterfaceType();
        if (wrapper.getNameAsString().equals("ResponseEntity")
            && wrapper.getTypeArguments().isPresent()
            && wrapper.getTypeArguments().get().size() == 1)
          response = wrapper.getTypeArguments().get().get(0);
      }
      facts.responses.add(
          new FactDocument.Response(
              file,
              line(method),
              method.getEnd().map(p -> p.line).orElse(line(method)),
              AstValues.contractType(response),
              FactDocument.ResponseKind.DECLARATION,
              method.getName().getBegin().orElseThrow().column));
    }
  }
}
