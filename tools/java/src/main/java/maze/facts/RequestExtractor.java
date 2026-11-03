package maze.facts;

import static maze.facts.AstValues.attributes;
import static maze.facts.AstValues.line;
import static maze.facts.AstValues.mediaStrings;
import static maze.facts.AstValues.simple;
import static maze.facts.AstValues.type;
import static maze.facts.RouteAnnotations.consumes;
import static maze.facts.RouteAnnotations.uncertain;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/** Request-body declarations, call payloads and validation metadata. */
final class RequestExtractor {
  private static final Set<String> JAX_BODY_METHODS = Set.of("POST", "PUT", "PATCH");
  private static final Set<String> BODY_ANNOTATIONS = Set.of("RequestBody", "RestBody");
  private static final Set<String> VALIDATION_ANNOTATIONS = Set.of("Valid", "Validated");
  private static final Set<String> DYNAMIC_HEADER_ANNOTATIONS =
      Set.of("ClientHeaderParam", "Headers");
  private static final Set<String> HEADER_PARAMETERS =
      Set.of("RequestHeader", "HeaderParam", "RestHeader");
  private static final Set<String> FORM_PARAMETERS =
      Set.of("RequestPart", "FormParam", "RestForm", "MultipartForm");
  private static final Set<String> SAFE_BODY_ANNOTATIONS =
      Set.of("RequestBody", "RestBody", "Valid", "Validated", "Nullable", "NotNull");

  private static final Set<String> NON_BODY_PARAMETERS =
      Set.of(
          "PathParam",
          "QueryParam",
          "HeaderParam",
          "CookieParam",
          "MatrixParam",
          "FormParam",
          "BeanParam",
          "Context",
          "Suspended",
          "RestPath",
          "RestQuery",
          "RestHeader",
          "RestCookie",
          "RestForm",
          "MultipartForm",
          "RequestParam",
          "PathVariable",
          "ModelAttribute",
          "RequestHeader",
          "RequestPart");
  private static final Set<String> SIMPLE_PAYLOAD_TYPES =
      Set.of(
          "String",
          "byte[]",
          "int",
          "long",
          "boolean",
          "double",
          "float",
          "Integer",
          "Long",
          "Boolean",
          "Double",
          "Float",
          "short",
          "Short",
          "char",
          "Character",
          "UUID",
          "LocalDate",
          "LocalDateTime",
          "ZonedDateTime",
          "Date",
          "InputStream",
          "Reader",
          "File",
          "Path",
          "ByteBuffer");
  private static final Set<String> BOUND_CLIENT_PARAMETERS =
      Set.of(
          "RequestParam",
          "PathVariable",
          "RequestHeader",
          "CookieValue",
          "RequestPart",
          "SpringQueryMap",
          "QueryMap",
          "ModelAttribute",
          "PathParam",
          "QueryParam",
          "HeaderParam",
          "CookieParam",
          "MatrixParam",
          "FormParam",
          "BeanParam",
          "Context",
          "Suspended",
          "RestPath",
          "RestQuery",
          "RestHeader",
          "RestCookie",
          "RestForm",
          "MultipartForm");
  private static final Set<String> SERIALIZATION_ANNOTATIONS =
      Set.of(
          "RegisterProvider",
          "RegisterProviders",
          "JsonView",
          "CustomSerialization",
          "CustomDeserialization");

  private RequestExtractor() {}

  static void payloads(
      ClassOrInterfaceDeclaration cls,
      MethodDeclaration method,
      String file,
      List<FactDocument.Payload> facts) {
    boolean jax =
        cls.getAnnotations().stream().anyMatch(a -> simple(a).equals("Path"))
            && method.getAnnotations().stream().anyMatch(a -> JAX_BODY_METHODS.contains(simple(a)));
    Expression media = consumes(method.getAnnotations());
    if (media == null) media = consumes(cls.getAnnotations());
    var types = media == null ? List.<String>of() : mediaStrings(media);
    Boolean json =
        types == null
            ? null
            : types.isEmpty()
                || types.stream()
                    .anyMatch(
                        t ->
                            t.equals("*/*") || t.equals("application/json") || t.contains("+json"));
    for (var parameter : method.getParameters()) {
      boolean explicit =
          parameter.getAnnotations().stream().anyMatch(a -> BODY_ANNOTATIONS.contains(simple(a)));
      if (!explicit
          && (!jax
              || parameter.getAnnotations().stream()
                  .anyMatch(a -> NON_BODY_PARAMETERS.contains(simple(a))))) continue;
      String kind = parameter.getType().asString();
      String simpleType = kind.substring(kind.lastIndexOf('.') + 1);
      if (SIMPLE_PAYLOAD_TYPES.contains(simpleType)) continue;
      boolean valid =
          parameter.getAnnotations().stream()
                  .anyMatch(a -> VALIDATION_ANNOTATIONS.contains(simple(a)))
              || parameter.getType().getAnnotations().stream()
                  .anyMatch(a -> VALIDATION_ANNOTATIONS.contains(simple(a)));
      facts.add(
          new FactDocument.Payload(
              file, line(parameter), parameter.getNameAsString(), kind, valid, json));
    }
  }

  static void request(
      List<FactDocument.Request> facts,
      String file,
      Node node,
      FactDocument.ResponseKind kind,
      String type,
      Boolean present,
      List<String> media) {
    var identity =
        node instanceof MethodCallExpr call ? call.getName() : ((MethodDeclaration) node).getName();
    facts.add(
        new FactDocument.Request(
            file,
            node instanceof MethodCallExpr ? identity.getBegin().orElseThrow().line : line(node),
            identity.getBegin().orElseThrow().column,
            node.getEnd().map(p -> p.line).orElse(line(node)),
            kind,
            type,
            present,
            media));
  }

  static void clientRequest(
      MethodDeclaration method, String file, List<FactDocument.Request> facts) {
    var parent = method.getParentNode().orElse(null);
    if (!(parent instanceof ClassOrInterfaceDeclaration cls) || !cls.isInterface()) return;
    clientRequest(cls, method, file, facts);
  }

  static void clientRequest(
      ClassOrInterfaceDeclaration cls, MethodDeclaration method, String file,
      List<FactDocument.Request> facts) {
    boolean spring = cls.getAnnotations().stream().anyMatch(a -> simple(a).equals("FeignClient"));
    boolean jax =
        cls.getAnnotations().stream().anyMatch(a -> simple(a).equals("RegisterRestClient"));
    if (!spring && !jax) return;
    List<Parameter> bodies = new ArrayList<>();
    boolean uncertain =
        cls.getAnnotations().stream()
                .anyMatch(
                    a ->
                        SERIALIZATION_ANNOTATIONS.contains(simple(a))
                            || simple(a).equals("FeignClient")
                                && attributes(a).containsKey("configuration"))
            || method.getAnnotations().stream()
                .anyMatch(a -> SERIALIZATION_ANNOTATIONS.contains(simple(a)))
            || cls.getMethods().stream()
                .anyMatch(
                    m ->
                        m.getAnnotations().stream()
                            .anyMatch(a -> simple(a).equals("ClientObjectMapper")));
    boolean dynamicMedia =
        cls.getAnnotations().stream().anyMatch(a -> DYNAMIC_HEADER_ANNOTATIONS.contains(simple(a)))
            || method.getAnnotations().stream()
                .anyMatch(a -> DYNAMIC_HEADER_ANNOTATIONS.contains(simple(a)));
    for (var parameter : method.getParameters()) {
      if (parameter.getAnnotations().stream().anyMatch(a -> HEADER_PARAMETERS.contains(simple(a))))
        dynamicMedia = true;
      if (parameter.getAnnotations().stream().anyMatch(a -> FORM_PARAMETERS.contains(simple(a))))
        uncertain = true;
      if (parameter.getAnnotations().stream()
          .anyMatch(a -> BOUND_CLIENT_PARAMETERS.contains(simple(a)))) continue;
      if (parameter.getAnnotations().stream()
          .anyMatch(a -> !SAFE_BODY_ANNOTATIONS.contains(simple(a)))) uncertain = true;
      bodies.add(parameter);
    }
    Expression media = consumes(method.getAnnotations());
    if (media == null) media = consumes(cls.getAnnotations());
    request(
        facts,
        file,
        method,
        FactDocument.ResponseKind.DECLARATION,
        bodies.size() == 1
            ? AstValues.contractType(bodies.get(0).getType()) + (bodies.get(0).isVarArgs() ? "[]" : "")
            : null,
        uncertain || bodies.size() > 1 ? null : !bodies.isEmpty(),
        media == null || dynamicMedia ? null : mediaStrings(media));
  }
}
