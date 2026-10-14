package maze.facts;

import static maze.facts.AstValues.annotationFacts;
import static maze.facts.AstValues.line;
import static maze.facts.AstValues.simple;
import static maze.facts.AstValues.type;
import static maze.facts.RouteAnnotations.paths;
import static maze.facts.RouteAnnotations.uncertain;
import static maze.facts.RouteAnnotations.versioned;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import java.util.ArrayList;
import java.util.List;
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
          "org.springframework.web.service.annotation",
          "org.springframework.web.servlet.function",
          "org.springframework.web.reactive.function.server");

  private HttpDeclarationExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts) {
    collectControllers(unit, file, facts);
    collectUnsupportedImports(unit, file, facts);
    collectClients(unit, file, facts);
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
          new FactDocument.Controller(file, line(cls), cls.getNameAsString(), fields));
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
        if (!api) continue;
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
        facts.endpoints.add(
            new FactDocument.Endpoint(
                file,
                line(method),
                routes,
                versioned(cls.getAnnotations()) || versioned(method.getAnnotations()),
                unresolved || uncertain(cls.getAnnotations()) || uncertain(method.getAnnotations()),
                ProviderResponseFacts.methods(cls, method),
                ProviderResponseFacts.responseType(cls, method),
                ProviderResponseFacts.media(cls, method)));
      }
    }
  }

  private static void collectUnsupportedImports(
      CompilationUnit unit, String file, FactDocument facts) {
    for (var imported : unit.getImports()) {
      String name = imported.getNameAsString();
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

  private static void collectClients(CompilationUnit unit, String file, FactDocument facts) {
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
                "Inherited client methods are not extracted; only directly declared operations are"
                    + " checked."));
      List<FactDocument.ClientMethod> methods = new ArrayList<>();
      for (var method : cls.getMethods()) {
        if (method.getBody().isPresent()) continue;
        methods.add(
            new FactDocument.ClientMethod(
                line(method),
                method.getEnd().orElseThrow().line,
                method.getName().getBegin().orElseThrow().column,
                method.getNameAsString(),
                annotationFacts(method.getAnnotations()),
                String.join(", ", method.getParameters().stream().map(p -> p.toString()).toList()),
                method.getType().asString()));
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
              type(response),
              FactDocument.ResponseKind.DECLARATION,
              method.getName().getBegin().orElseThrow().column));
    }
  }
}
