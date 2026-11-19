package maze.facts;

import com.google.gson.annotations.SerializedName;
import java.util.ArrayList;
import java.util.List;

/** Typed wire facts. Null values intentionally encode unknown information. */
final class FactDocument {
  final List<DtoFact> dtos = new ArrayList<>();
  final List<Response> responses = new ArrayList<>();
  final List<Controller> controllers = new ArrayList<>();
  final List<Endpoint> endpoints = new ArrayList<>();

  // Spring MVC view handlers: requests that do work but return no API body; energy only.
  @SerializedName("view_endpoints")
  final List<Endpoint> viewEndpoints = new ArrayList<>();

  @SerializedName("external_implementations")
  final List<ExternalImplementation> externalImplementations = new ArrayList<>();

  record NamedLine(String name, int line) {}

  record ExternalImplementation(String file, int line, String type, List<String> interfaces,
      List<NamedLine> methods) {}

  // Energy-only remote work; the shared messaging and gRPC facts keep their own, stricter rules.
  @SerializedName("energy_messages")
  final List<EnergyMessage> energyMessages = new ArrayList<>();

  @SerializedName("energy_rpc")
  final List<EnergyRpc> energyRpc = new ArrayList<>();

  /** role send|receive, kind kafka|smallrye; names are topics (kafka) or channels (smallrye). */
  record EnergyMessage(String file, int line, int column, String role, String kind, List<String> names) {}

  /** role client (one call site, method) or provider (class, its methods). */
  record EnergyRpc(String file, int line, int column, String role, String service, String method,
      List<NamedLine> methods) {}
  final List<LoopCall> loops = new ArrayList<>();

  // Calls run per element by an iterating lambda; energy-only, never chatty-call candidates.
  final List<LoopCall> iterations = new ArrayList<>();
  final List<Message> messages = new ArrayList<>();
  final List<Payload> payloads = new ArrayList<>();
  final List<Request> requests = new ArrayList<>();

  @SerializedName("http_calls")
  final List<HttpCall> httpCalls = new ArrayList<>();

  @SerializedName("grpc_calls")
  final List<GrpcCall> grpcCalls = new ArrayList<>();

  @SerializedName("grpc_bindings")
  final List<GrpcBinding> grpcBindings = new ArrayList<>();

  @SerializedName("source_sizes")
  final List<SourceSize> sourceSizes = new ArrayList<>();

  record SourceSize(String file, @SerializedName("code_lines") Integer codeLines, String status) {}

  @SerializedName("source_methods")
  final List<SourceMethod> sourceMethods = new ArrayList<>();

  final List<Client> clients = new ArrayList<>();
  final List<Coverage> customizations = new ArrayList<>();
  final List<Coverage> coverage = new ArrayList<>();

  enum ResponseKind {
    @SerializedName("declaration")
    DECLARATION,
    @SerializedName("call")
    CALL
  }

  enum HttpReceiverKind {
    @SerializedName("webclient")
    WEBCLIENT,
    @SerializedName("restclient")
    RESTCLIENT,
    @SerializedName("http_service")
    HTTP_SERVICE,
    @SerializedName("supported")
    SUPPORTED,
    @SerializedName("other")
    OTHER,
    @SerializedName("unknown")
    UNKNOWN
  }

  sealed interface DtoFact permits Dto, ParseProblem {}

  record Dto(String file, int line, String name, List<Field> fields, List<String> limits,
      @SerializedName("ignores_unknown") Boolean ignoresUnknown)
      implements DtoFact {}

  record ParseProblem(String file, int line, String problem) implements DtoFact {}

  record Shape(String kind, String name, Shape element) {}

  record Field(String name, String type, int line,
      @SerializedName("wire_name") String wireName,
      Boolean serialize, Boolean deserialize, boolean jackson, Shape shape, List<String> limits,
      List<String> aliases,
      @SerializedName("omit_null") Boolean omitNull,
      @SerializedName("rejects_null") Boolean rejectsNull,
      @SerializedName("required_on_input") Boolean requiredOnInput) {}

  record Response(String file, int first, int last, String type, ResponseKind kind, int column,
      List<String> media) {
    Response(String file, int first, int last, String type, ResponseKind kind, int column) {
      this(file, first, last, type, kind, column, null);
    }
  }

  record RepositoryCall(int line, int column, String name) {}

  record RepositoryField(String name, String type, int line, List<RepositoryCall> calls) {}

  record Controller(String file, int line, String name, List<String> fields,
      List<RepositoryField> repositories) {}

  record Endpoint(
      String file, int line, List<String> paths, boolean versioned, boolean uncertain,
      List<String> methods,
      @SerializedName("response_type") String responseType,
      @SerializedName("response_media") List<String> responseMedia,
      @SerializedName("declared_media") List<String> declaredMedia,
      String origin, List<Witness> witnesses, List<Guard> conditions) {
    Endpoint(String file, int line, List<String> paths, boolean versioned, boolean uncertain,
        List<String> methods, String responseType, List<String> responseMedia,
        List<String> declaredMedia) {
      this(file, line, paths, versioned, uncertain, methods, responseType, responseMedia, declaredMedia,
          "direct_source", List.of(), List.of());
    }
  }

  record Witness(String file, int line, String reason) {}
  record Guard(String kind, String expression) {}

  record LoopCall(String file, int line, int column, String name) {}

  record Message(
      String file,
      int line,
      String framework,
      String role,
      List<String> names,
      List<String> limits) {}

  record Payload(
      String file, int line, String parameter, String type, boolean validated, Boolean json) {}

  record Request(
      String file,
      int first,
      int column,
      int last,
      ResponseKind kind,
      String type,
      Boolean present,
      List<String> media) {}

  record HttpDestination(String value, String kind, @SerializedName("path_known") boolean pathKnown, int line) {}

  record HttpCall(
      String file,
      int line,
      int column,
      String name,
      HttpReceiverKind receiver,
      List<String> arguments,
      String destination,
      String method,
      List<HttpDestination> destinations,
      @SerializedName("default_uri_handler") boolean defaultUriHandler,
      @SerializedName("service_route") HttpServiceRoute serviceRoute) {}

  record HttpServiceRoute(String group, String route) {}

  record SourceMethod(
      String file,
      int line,
      @SerializedName("end_line") int endLine,
      @SerializedName("declaring_type") String declaringType,
      String name,
      @SerializedName("parameter_count") int parameterCount,
      String signature,
      List<String> calls,
      // Subset of calls whose site sits inside a loop, one entry per site.
      @SerializedName("loop_calls") List<String> loopCalls,
      int statements,
      List<String> supertypes,
      // Spring MVC runs a controller's @ModelAttribute methods before each of its handlers.
      @SerializedName("model_attribute") boolean modelAttribute) {}

  @SerializedName("data_access")
  final List<DataAccess> dataAccess = new ArrayList<>();

  record DataAccess(String file, int line, int column, String kind, String receiver) {}

  record GrpcCall(String file, int line, int column, String name, String kind,
      @SerializedName("service_type") String serviceType,
      @SerializedName("deadline_line") Integer deadlineLine) {}

  record GrpcBinding(String file, int line, int column, String name, String role,
      @SerializedName("service_type") String serviceType,
      @SerializedName("client_name") String clientName,
      List<GrpcCall> calls, List<String> limits) {}

  record Annotation(String name, @SerializedName("qualified_name") String qualifiedName, int line, @SerializedName("end_line") int endLine, String arguments) {}

  record ClientMethod(
      String file,
      int first,
      int last,
      int column,
      String name,
      List<Annotation> annotations,
      String parameters,
      @SerializedName("return_type") String returnType) {}

  record Client(String file, int line, List<Annotation> annotations, List<ClientMethod> methods,
      @SerializedName("qualified_name") String qualifiedName, boolean inherited) {}

  record Coverage(String file, int line, String detail) {}
}
