package maze.facts;

import static maze.facts.AstValues.line;
import static maze.facts.AstValues.type;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.expr.LambdaExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.stmt.DoStmt;
import com.github.javaparser.ast.stmt.ForEachStmt;
import com.github.javaparser.ast.stmt.ForStmt;
import com.github.javaparser.ast.stmt.WhileStmt;
import com.github.javaparser.printer.DefaultPrettyPrinter;
import com.github.javaparser.printer.configuration.DefaultConfigurationOption;
import com.github.javaparser.printer.configuration.DefaultPrinterConfiguration;
import com.github.javaparser.printer.configuration.DefaultPrinterConfiguration.ConfigOption;
import java.util.List;
import java.util.Set;

/** Imperative-loop sites and bounded Spring HTTP calls. */
final class HttpCallExtractor {
  private static final Set<String> HTTP_METHODS =
      Set.of(
          "getForObject",
          "getForEntity",
          "postForObject",
          "postForEntity",
          "put",
          "delete",
          "headForHeaders",
          "optionsForAllow",
          "exchange",
          "execute",
          "patchForObject",
          "retrieve",
          "exchangeToMono",
          "exchangeToFlux",
          "bodyToMono",
          "bodyToFlux");
  private static final Set<String> BODY_METHODS = Set.of("postForObject", "postForEntity", "put");
  private static final Set<String> GET_RESPONSE_METHODS = Set.of("getForObject", "getForEntity");
  private static final Set<String> POST_RESPONSE_METHODS = Set.of("postForObject", "postForEntity");

  private HttpCallExtractor() {}

  // Comments are source evidence, not part of a serialized argument expression.
  private static final DefaultPrettyPrinter HTTP_ARGUMENT_PRINTER =
      new DefaultPrettyPrinter(
          new DefaultPrinterConfiguration()
              .removeOption(new DefaultConfigurationOption(ConfigOption.PRINT_COMMENTS))
              .removeOption(new DefaultConfigurationOption(ConfigOption.PRINT_JAVADOC)));

  static void extract(CompilationUnit unit, String file, FactDocument facts, List<CompilationUnit> units) {
    collectLoops(unit, file, facts);
    collectCalls(unit, file, facts, units);
  }

  private static void collectLoops(CompilationUnit unit, String file, FactDocument facts) {
    for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
      if (inLoop(call)) {
        var position = call.getName().getBegin().orElseThrow();
        facts.loops.add(
            new FactDocument.LoopCall(file, position.line, position.column, call.getNameAsString()));
      } else if (inIteration(call)) {
        var position = call.getName().getBegin().orElseThrow();
        facts.iterations.add(
            new FactDocument.LoopCall(file, position.line, position.column, call.getNameAsString()));
      }
    }
  }

  /** Whether a loop statement encloses the call within its method or lambda. */
  static boolean inLoop(MethodCallExpr call) {
    Node ancestor = call.getParentNode().orElse(null);
    while (ancestor != null
        && !(ancestor instanceof MethodDeclaration)
        && !(ancestor instanceof LambdaExpr)) {
      if (ancestor instanceof ForStmt
          || ancestor instanceof ForEachStmt
          || ancestor instanceof WhileStmt
          || ancestor instanceof DoStmt) return true;
      ancestor = ancestor.getParentNode().orElse(null);
    }
    return false;
  }

  /**
   * Energy-only: whether the call runs once per element although inLoop says no. It sits in a
   * lambda passed to an iteration method (forEach, or a stream/Multi/Flux operator), or in a
   * lambda inside a loop. Lambdas given to Optional, Mono or Uni run once. Kept apart from loops
   * so chatty-call checks keep their statement-loop scope.
   */
  static boolean inIteration(MethodCallExpr call) {
    if (inLoop(call)) return false;
    Node ancestor = call.getParentNode().orElse(null);
    boolean lambda = false;
    while (ancestor != null && !(ancestor instanceof MethodDeclaration)) {
      if (lambda && (ancestor instanceof ForStmt || ancestor instanceof ForEachStmt
          || ancestor instanceof WhileStmt || ancestor instanceof DoStmt)) return true;
      if (ancestor instanceof LambdaExpr expression) {
        lambda = true;
        if (expression.getParentNode().orElse(null) instanceof MethodCallExpr owner && iterates(owner))
          return true;
      }
      ancestor = ancestor.getParentNode().orElse(null);
    }
    return false;
  }

  private static final Set<String> ALWAYS_ITERATES = Set.of("forEach", "forEachOrdered", "removeIf", "replaceAll");
  private static final Set<String> OPERATORS = Set.of(
      "map", "flatMap", "filter", "peek", "anyMatch", "allMatch", "noneMatch", "mapToObj", "mapToInt",
      "mapToLong", "mapToDouble", "concatMap", "onItem", "transform");
  private static final Set<String> SOURCES = Set.of(
      "stream", "parallelStream", "fromIterable", "fromArray", "fromStream", "items", "iterable", "range");

  private static boolean iterates(MethodCallExpr owner) {
    String name = owner.getNameAsString();
    if (ALWAYS_ITERATES.contains(name)) return true;
    if (!OPERATORS.contains(name)) return false;
    for (var scope = owner.getScope().orElse(null); scope != null; ) {
      if (scope.isMethodCallExpr()) {
        var link = scope.asMethodCallExpr();
        if (SOURCES.contains(link.getNameAsString())) return true;
        scope = link.getScope().orElse(null);
      } else {
        return scope.isNameExpr() && Set.of("Stream", "IntStream", "LongStream", "Multi", "Flux")
            .contains(scope.asNameExpr().getNameAsString());
      }
    }
    return false;
  }

  private static void collectCalls(CompilationUnit unit, String file, FactDocument facts, List<CompilationUnit> units) {
    for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
      String name = call.getNameAsString();
      FluentHttpDestination.Destination fluent = FluentHttpDestination.request(call, units);
      if (fluent != null) {
        var position = call.getName().getBegin().orElseThrow();
        facts.httpCalls.add(new FactDocument.HttpCall(file, position.line, position.column,
            name, fluent.receiver(), call.getArguments().stream().map(HTTP_ARGUMENT_PRINTER::print).toList(),
            fluent.value(), fluent.method(), fluent.value() == null ? List.of()
                : List.of(new FactDocument.HttpDestination(fluent.value(), "proven", true, position.line)),
            false, null));
        continue;
      }
      if (FluentHttpDestination.intermediate(call, units)) continue;
      if (!HTTP_METHODS.contains(name)) continue;
      FactDocument.HttpReceiverKind receiver = HttpReceiverResolver.httpReceiver(call);
      String method = receiver == FactDocument.HttpReceiverKind.SUPPORTED
          ? ProgrammaticRequestFacts.method(call) : null;
      var position = call.getName().getBegin().orElseThrow();
      facts.httpCalls.add(
          new FactDocument.HttpCall(
              file,
              position.line,
              position.column,
              name,
              receiver,
              call.getArguments().stream().map(HTTP_ARGUMENT_PRINTER::print).toList(),
              receiver == FactDocument.HttpReceiverKind.SUPPORTED && !call.getArguments().isEmpty()
                  ? HttpDestination.value(call.getArgument(0)) : null,
              method,
              receiver == FactDocument.HttpReceiverKind.SUPPORTED && !call.getArguments().isEmpty()
                  ? HttpAlternatives.values(call.getArgument(0)) : List.of(),
              receiver == FactDocument.HttpReceiverKind.SUPPORTED && ProgrammaticRequestFacts.defaultUriHandler(call),
              null));
      if (receiver != FactDocument.HttpReceiverKind.SUPPORTED) continue;
      if (!ProgrammaticRequestFacts.policySupported(call)) {
        facts.coverage.add(new FactDocument.Coverage(file, position.line,
            "Programmatic HTTP client customization, construction or escape is outside the default converter model; request/response conversion remains unresolved."));
        continue;
      }
      ProgrammaticRequestFacts.Body body = null;
      if (BODY_METHODS.contains(name) && call.getArguments().size() > 1 || method != null) {
        body = ProgrammaticRequestFacts.body(call.getArgument(method == null ? 1 : 2), call);
        RequestExtractor.request(
            facts.requests,
            file,
            call,
            FactDocument.ResponseKind.CALL,
            body.type(),
            body.present(),
            body.media());
      }
      int argument =
          method != null ? 3 : GET_RESPONSE_METHODS.contains(name) ? 1 : POST_RESPONSE_METHODS.contains(name) ? 2 : -1;
      if (argument < 0
          || call.getArguments().size() <= argument
          || !call.getArgument(argument).isClassExpr()) continue;
      facts.responses.add(
          new FactDocument.Response(
              file,
              position.line,
              call.getEnd().map(p -> p.line).orElse(line(call)),
              type(call.getArgument(argument).asClassExpr().getType()),
              FactDocument.ResponseKind.CALL,
              position.column,
              body == null ? null : body.accept()));
    }
  }
}
