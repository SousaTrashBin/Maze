package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.ConstructorDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AssignExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.FieldAccessExpr;
import com.github.javaparser.ast.expr.LambdaExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.NameExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import com.github.javaparser.ast.nodeTypes.NodeWithAnnotations;
import com.github.javaparser.ast.stmt.Statement;
import com.github.javaparser.ast.type.ClassOrInterfaceType;
import java.util.List;
import java.util.Set;

/** Source-qualified Spring fluent client factories and nonescaping immutable bindings. */
final class FluentHttpDestination {
  private enum Client {
    WEB("org.springframework.web.reactive.function.client.WebClient", FactDocument.HttpReceiverKind.WEBCLIENT),
    REST("org.springframework.web.client.RestClient", FactDocument.HttpReceiverKind.RESTCLIENT);

    final String type;
    final FactDocument.HttpReceiverKind receiver;

    Client(String type, FactDocument.HttpReceiverKind receiver) {
      this.type = type;
      this.receiver = receiver;
    }

    boolean terminal(String name) {
      return name.equals("retrieve") || (this == WEB
          ? Set.of("exchangeToMono", "exchangeToFlux").contains(name) : name.equals("exchange"));
    }
  }

  private static final Set<String> TERMINALS = Set.of("retrieve", "exchange", "exchangeToMono", "exchangeToFlux");
  private static final Set<String> VERBS = Set.of("get", "post", "put", "patch", "delete", "head", "options", "method");
  private static final Set<String> HEADERS = Set.of("header", "headers", "accept", "acceptCharset", "contentType", "contentLength", "body", "bodyValue");
  private enum Phase { BUILDER, CLIENT, REQUEST, RESPONSE }
  private record State(Client client, Phase phase, boolean clean, String base, String uri, String method) {
    State uncertain() {
      return new State(client, phase, false, base, uri, method);
    }

    State phase(Phase next) {
      return new State(client, next, clean, base, uri, method);
    }
  }

  record Destination(FactDocument.HttpReceiverKind receiver, String value, String method) {}

  private FluentHttpDestination() {}

  static Destination request(MethodCallExpr call, List<CompilationUnit> units) {
    String name = call.getNameAsString();
    if (!TERMINALS.contains(name) || call.getScope().isEmpty()) return null;
    State state = read(call.getScope().get(), 0, units);
    if (state == null || !state.client().terminal(name) || state.phase() != Phase.REQUEST) return null;
    int count = call.getArguments().size();
    if (name.equals("retrieve")) {
      if (count != 0 || state.client() == Client.REST && !completesRetrieve(call)) return null;
    } else if (count != 1 && !(state.client() == Client.REST && count == 2)) {
      return null;
    }
    return new Destination(state.client().receiver, destination(state), state.clean() ? state.method() : null);
  }

  private static boolean completesRetrieve(MethodCallExpr retrieve) {
    Node scope = retrieve;
    while (scope.getParentNode().orElse(null) instanceof MethodCallExpr next
        && next.getScope().orElse(null) == scope) {
      int count = next.getArguments().size();
      switch (next.getNameAsString()) {
        case "body", "toEntity": return count == 1;
        case "toBodilessEntity": return count == 0;
        case "onStatus":
          if (count != 1 && count != 2) return false;
          scope = next;
          break;
        default: return false;
      }
    }
    return false;
  }

  private static String destination(State state) {
    String value = state.uri();
    if (value == null || !state.clean() || value.startsWith("//")) return null;
    if (value.matches("https?://[^/\\s?#{}]+(?:[/\\?#].*)?")) return value;
    if (value.contains(":") || state.base() == null
        || !state.base().matches("https?://[^/\\s?#{}]+(?:/[^?#{}]*)?")) return null;
    return state.base().replaceAll("/+$", "") + "/" + value.replaceAll("^/+", "");
  }

  static boolean intermediate(MethodCallExpr call, List<CompilationUnit> units) {
    String name = call.getNameAsString();
    if (!Set.of("put", "delete", "retrieve", "bodyToMono", "bodyToFlux").contains(name) || call.getScope().isEmpty())
      return false;
    Expression scope = call.getScope().get();
    State state = read(scope, 0, units);
    if (VERBS.contains(name)) return state != null && state.phase() == Phase.CLIENT;
    if (name.equals("retrieve"))
      return state != null && state.client() == Client.REST && state.phase() == Phase.REQUEST;
    if (state != null && state.client() == Client.WEB && state.phase() == Phase.RESPONSE) return true;
    var lambda = AstValues.ancestor(call, LambdaExpr.class);
    if (lambda.isEmpty() || !(lambda.get().getParentNode().orElse(null) instanceof MethodCallExpr exchange)
        || !Set.of("exchangeToMono", "exchangeToFlux").contains(exchange.getNameAsString())
        || !scope.isNameExpr() || lambda.get().getParameters().size() != 1
        || !lambda.get().getParameter(0).getNameAsString().equals(scope.asNameExpr().getNameAsString())) return false;
    return request(exchange, units) != null;
  }

  private static Client client(Node node, String spelling) {
    if (node instanceof MethodCallExpr call && valueScope(call)) return null;
    for (Client kind : Client.values()) {
      if (ProgrammaticRequestFacts.qualified(spelling, kind.type, node)) return kind;
    }
    return null;
  }

  private static boolean valueScope(MethodCallExpr call) {
    if (call.getScope().isEmpty()) return false;
    Expression root = call.getScope().get();
    while (root.isFieldAccessExpr()) root = root.asFieldAccessExpr().getScope();
    if (!root.isNameExpr()) return false;
    try {
      root.asNameExpr().resolve();
      return true;
    } catch (RuntimeException typeOrPackage) { return false; }
  }

  private static Node declaration(Expression expression) {
    try {
      Node node = expression.isNameExpr() ? expression.asNameExpr().resolve().toAst().orElse(null)
          : expression.isFieldAccessExpr() ? expression.asFieldAccessExpr().resolve().toAst().orElse(null) : null;
      if (node instanceof FieldDeclaration field && field.getVariables().size() == 1) node = field.getVariable(0);
      if (node instanceof VariableDeclarationExpr local && local.getVariables().size() == 1) node = local.getVariable(0);
      return node;
    } catch (RuntimeException unresolved) { return null; }
  }

  private static boolean stable(VariableDeclarator variable, Expression use) {
    var field = AstValues.ancestor(variable, FieldDeclaration.class);
    Node scope;
    if (field.isPresent()) {
      if (!field.get().isFinal()) return false;
      scope = field.get().getParentNode().orElseThrow();
    } else {
      var callable = AstValues.enclosingCallable(variable);
      if (callable.isEmpty() || !callable.equals(AstValues.enclosingCallable(use))
          || variable.getBegin().orElseThrow().isAfter(use.getBegin().orElseThrow())) return false;
      scope = callable.get();
    }
    for (NameExpr reference : scope.findAll(NameExpr.class)) {
      if (!reference.getNameAsString().equals(variable.getNameAsString())) continue;
      Node bound = declaration(reference);
      if (bound != null && !bound.equals(variable)) continue;
      if (!(reference.getParentNode().orElse(null) instanceof MethodCallExpr call)
          || call.getScope().orElse(null) != reference
          || !(VERBS.contains(call.getNameAsString()) || call.getNameAsString().equals("build"))) return false;
    }
    for (FieldAccessExpr reference : scope.findAll(FieldAccessExpr.class)) {
      if (!reference.getNameAsString().equals(variable.getNameAsString()) || !reference.getScope().isThisExpr()) continue;
      AssignExpr assignment = assignedField(variable);
      if (assignment != null && assignment.getTarget() == reference) continue;
      if (!(reference.getParentNode().orElse(null) instanceof MethodCallExpr call)
          || call.getScope().orElse(null) != reference
          || !(VERBS.contains(call.getNameAsString()) || call.getNameAsString().equals("build"))) return false;
    }
    return true;
  }

  private static Client builder(Node node, String type) {
    if (type.endsWith(".Builder")) return client(node, type.substring(0, type.length() - 8));
    for (Client kind : Client.values()) {
      if (ProgrammaticRequestFacts.qualified(type, kind.type + ".Builder", node)) return kind;
    }
    return null;
  }

  private static boolean annotated(Node node, String annotation) {
    return node instanceof NodeWithAnnotations<?> annotated
        && annotated.getAnnotations().stream().anyMatch(a -> AstValues.qualified(a).equals(annotation));
  }

  private static boolean injected(Client kind, List<CompilationUnit> units) {
    var beans = units.stream().flatMap(u -> u.findAll(MethodDeclaration.class).stream())
        .filter(m -> builder(m, m.getType().asString()) == kind)
        .filter(m -> annotated(m, "org.springframework.context.annotation.Bean"))
        .toList();
    if (beans.isEmpty()) return bootBuilder(kind, units);
    if (beans.size() != 1) return false;
    MethodDeclaration bean = beans.get(0);
    var owner = AstValues.ancestor(bean, ClassOrInterfaceDeclaration.class);
    if (owner.isEmpty() || !(annotated(owner.get(), "org.springframework.context.annotation.Configuration")
        || annotated(owner.get(), "org.springframework.boot.autoconfigure.SpringBootApplication"))
        || !loadBalancedFactory(bean)
        || bean.getAnnotations().stream().anyMatch(a -> !a.isMarkerAnnotationExpr())
        || !bean.getParameters().isEmpty() || bean.getBody().isEmpty()
        || bean.getBody().get().getStatements().size() != 1
        || !bean.getBody().get().getStatement(0).isReturnStmt()) return false;
    var returned = bean.getBody().get().getStatement(0).asReturnStmt().getExpression();
    if (returned.isEmpty() || !returned.get().isMethodCallExpr()) return false;
    MethodCallExpr factory = returned.get().asMethodCallExpr();
    if (!factory.getNameAsString().equals("builder") || !factory.getArguments().isEmpty()
        || factory.getScope().isEmpty() || client(factory, factory.getScope().get().toString()) != kind) return false;
    // A singleton builder mutated or leaked by another injected consumer is also uncertain.
    for (CompilationUnit unit : units) {
      if (unit.findAll(MethodCallExpr.class).stream().anyMatch(c -> c.getNameAsString().equals(bean.getNameAsString()))
          || unit.findAll(com.github.javaparser.ast.expr.MethodReferenceExpr.class).stream()
              .anyMatch(r -> r.getIdentifier().equals(bean.getNameAsString()))) return false;
      for (Parameter parameter : unit.findAll(Parameter.class)) {
        if (builder(parameter, parameter.getType().asString()) != kind) continue;
        VariableDeclarator field = constructorField(parameter);
        if (field == null || !stableInjected(field, kind, false)) return false;
      }
      for (FieldDeclaration field : unit.findAll(FieldDeclaration.class)) {
        for (VariableDeclarator declared : field.getVariables()) {
          if (builder(declared, declared.getType().asString()) == kind && declared.getInitializer().isEmpty()
              && !stableInjected(declared, kind, false)) return false;
        }
      }
    }
    return true;
  }

  // shortcut: Boot auto-configuration is identified from source markers; customizers and explicit
  // application exclusions need framework configuration resolution to recover the resulting URI.
  private static boolean bootBuilder(Client kind, List<CompilationUnit> units) {
    String customizer = kind == Client.WEB ? "WebClientCustomizer" : "RestClientCustomizer";
    boolean boot = false;
    for (CompilationUnit unit : units) {
      if (unit.findAll(ClassOrInterfaceType.class).stream().anyMatch(t -> t.getNameAsString().equals(customizer)))
        return false;
      for (ClassOrInterfaceDeclaration type : unit.findAll(ClassOrInterfaceDeclaration.class)) {
        for (var annotation : type.getAnnotations()) {
          if (AstValues.qualified(annotation).equals("org.springframework.boot.autoconfigure.SpringBootApplication")) {
            if (!annotation.isMarkerAnnotationExpr()) return false;
            boot = true;
          }
        }
      }
    }
    return boot;
  }

  private static AssignExpr fieldAssignment(Statement statement) {
    if (!statement.isExpressionStmt()) return null;
    Expression expression = statement.asExpressionStmt().getExpression();
    if (!expression.isAssignExpr()) return null;
    AssignExpr assignment = expression.asAssignExpr();
    return assignment.getOperator() == AssignExpr.Operator.ASSIGN && assignment.getTarget().isFieldAccessExpr()
        && assignment.getTarget().asFieldAccessExpr().getScope().isThisExpr() ? assignment : null;
  }

  private static boolean componentConstructor(ConstructorDeclaration constructor) {
    var owner = AstValues.ancestor(constructor, ClassOrInterfaceDeclaration.class);
    return owner.isPresent() && owner.get().getConstructors().size() == 1
        && (annotated(owner.get(), "org.springframework.stereotype.Component")
            || annotated(owner.get(), "org.springframework.stereotype.Service"))
        && constructor.getAnnotations().stream().allMatch(a -> a.isMarkerAnnotationExpr()
            && AstValues.qualified(a).equals("org.springframework.beans.factory.annotation.Autowired"));
  }

  private static VariableDeclarator constructorField(Parameter parameter) {
    if (!(parameter.getParentNode().orElse(null) instanceof ConstructorDeclaration constructor)
        || constructor.getParameters().size() != 1 || !parameter.getAnnotations().isEmpty()
        || !componentConstructor(constructor) || constructor.getBody().getStatements().size() != 1) return null;
    AssignExpr assignment = fieldAssignment(constructor.getBody().getStatement(0));
    if (assignment == null || !assignment.getValue().isNameExpr()
        || !assignment.getValue().asNameExpr().getNameAsString().equals(parameter.getNameAsString())) return null;
    var owner = AstValues.ancestor(constructor, ClassOrInterfaceDeclaration.class).orElseThrow();
    String name = assignment.getTarget().asFieldAccessExpr().getNameAsString();
    return owner.getFields().stream().flatMap(f -> f.getVariables().stream())
        .filter(v -> v.getNameAsString().equals(name)).findFirst().orElse(null);
  }

  private static AssignExpr assignedField(VariableDeclarator variable) {
    var field = AstValues.ancestor(variable, FieldDeclaration.class);
    var owner = AstValues.ancestor(variable, ClassOrInterfaceDeclaration.class);
    if (field.isEmpty() || owner.isEmpty() || !field.get().isPrivate() || !field.get().isFinal()
        || !field.get().getAnnotations().isEmpty() || variable.getInitializer().isPresent()
        || owner.get().getConstructors().size() != 1
        || !componentConstructor(owner.get().getConstructors().get(0))) return null;
    ConstructorDeclaration constructor = owner.get().getConstructors().get(0);
    AssignExpr found = null;
    for (Statement statement : constructor.getBody().getStatements()) {
      AssignExpr assignment = fieldAssignment(statement);
      if (assignment == null) return null;
      String name = assignment.getTarget().asFieldAccessExpr().getNameAsString();
      if (name.equals(variable.getNameAsString())) {
        if (found != null) return null;
        found = assignment;
      } else if (!assignment.getValue().isNameExpr()
          || constructor.getParameters().stream().noneMatch(p ->
              p.getNameAsString().equals(assignment.getValue().asNameExpr().getNameAsString())
                  && builder(p, p.getType().asString()) == null)) {
        return null;
      }
    }
    return found;
  }

  private static boolean stableInjected(VariableDeclarator variable, Client kind, boolean allowBase) {
    AssignExpr assignment = assignedField(variable);
    if (assignment == null || builder(variable, variable.getType().asString()) != kind) return false;
    var owner = AstValues.ancestor(variable, ClassOrInterfaceDeclaration.class).orElseThrow();
    ConstructorDeclaration constructor = owner.getConstructors().get(0);
    if (constructor.getParameters().size() != 1 || constructorField(constructor.getParameter(0)) != variable
        || builder(constructor.getParameter(0), constructor.getParameter(0).getType().asString()) != kind) return false;
    boolean configured = false;
    for (Expression reference : owner.findAll(Expression.class)) {
      if (!(reference.isNameExpr() || reference.isFieldAccessExpr())) continue;
      String name = reference.isNameExpr() ? reference.asNameExpr().getNameAsString() : reference.asFieldAccessExpr().getNameAsString();
      if (!name.equals(variable.getNameAsString())) continue;
      if (reference == assignment.getTarget() || reference == assignment.getValue()) continue;
      Node bound = declaration(reference);
      if (bound != null && !bound.equals(variable)) continue;
      if (!(reference.getParentNode().orElse(null) instanceof MethodCallExpr call)
          || call.getScope().orElse(null) != reference) return false;
      if (call.getNameAsString().equals("build") && call.getArguments().isEmpty()) continue;
      if (allowBase && !configured && call.getNameAsString().equals("baseUrl") && call.getArguments().size() == 1
          && call.getParentNode().orElse(null) instanceof MethodCallExpr build
          && build.getScope().orElse(null) == call && build.getNameAsString().equals("build")
          && build.getArguments().isEmpty()) {
        configured = true;
        continue;
      }
      return false;
    }
    return true;
  }

  private static State read(Expression expression, int depth, List<CompilationUnit> units) {
    if (depth > 24) return null;
    if (expression.isEnclosedExpr()) return read(expression.asEnclosedExpr().getInner(), depth + 1, units);
    if (expression.isNameExpr() || expression.isFieldAccessExpr()) {
      Node node = declaration(expression);
      if (node instanceof VariableDeclarator variable) {
        String type = variable.getType().asString();
        Client kind = builder(variable, type);
        if (variable.getInitializer().isPresent()) {
          State state = read(variable.getInitializer().get(), depth + 1, units);
          if (state != null) return stable(variable, expression) ? state : state.uncertain();
        } else if (kind != null) {
          boolean boot = bootBuilder(kind, units);
          return new State(kind, Phase.BUILDER,
              stableInjected(variable, kind, boot) && injected(kind, units), null, null, null);
        } else {
          AssignExpr assignment = assignedField(variable);
          if (assignment != null) {
            State state = read(assignment.getValue(), depth + 1, units);
            if (state != null && state.phase() == Phase.CLIENT)
              return stable(variable, expression) ? state : state.uncertain();
          }
        }
        return unknown(variable, type);
      }
      if (node instanceof Parameter parameter) {
        String type = parameter.getType().asString();
        Client kind = builder(parameter, type);
        if (kind != null && parameter.getAnnotations().isEmpty()
            && parameter.getParentNode().orElse(null) instanceof ConstructorDeclaration constructor
            && constructor.getParameters().stream()
                .filter(p -> builder(p, p.getType().asString()) == kind).count() == 1
            && constructor.getBody().findAll(NameExpr.class).stream()
                .filter(ref -> ref.getNameAsString().equals(parameter.getNameAsString())).count() == 1
            && componentConstructor(constructor) && bootBuilder(kind, units) && injected(kind, units))
          return new State(kind, Phase.BUILDER, true, null, null, null);
        return unknown(parameter, type);
      }
      return null;
    }
    if (!expression.isMethodCallExpr()) return null;
    MethodCallExpr call = expression.asMethodCallExpr();
    String name = call.getNameAsString();
    Client factory = call.getScope().isPresent() ? client(call, call.getScope().get().toString()) : null;
    if (factory != null) {
      if (name.equals("create") && call.getArguments().size() <= 1) {
        String base = call.getArguments().isEmpty() ? null : HttpDestination.completeValue(call.getArgument(0));
        return new State(factory, Phase.CLIENT, factory == Client.WEB || call.getArguments().isEmpty() || base != null, base, null, null);
      }
      if (name.equals("builder"))
        return new State(factory, Phase.BUILDER, call.getArguments().isEmpty(), null, null, null);
      return null;
    }
    State state = call.getScope().isPresent() ? read(call.getScope().get(), depth + 1, units) : null;
    if (state == null) {
      MethodDeclaration owned = null;
      try {
        var method = call.resolve().toAst().orElse(null);
        if (method instanceof MethodDeclaration declared) owned = declared;
      } catch (RuntimeException unresolved) { /* The external Builder return type may be unavailable. */ }
      if (owned == null && (call.getScope().isEmpty() || call.getScope().get().isThisExpr())) {
        var cls = AstValues.ancestor(call, ClassOrInterfaceDeclaration.class);
        if (cls.isPresent()) {
          var methods = cls.get().getMethodsByName(name).stream()
              .filter(m -> m.getParameters().size() == call.getArguments().size()).toList();
          if (methods.size() == 1) owned = methods.get(0);
        }
      }
      if (owned == null) return null;
      if ((owned.isPrivate() || owned.isStatic() || owned.isFinal() || loadBalancedFactory(owned))
          && call.getArguments().isEmpty() && owned.getBody().isPresent()
          && owned.getBody().get().getStatements().size() == 1 && owned.getBody().get().getStatement(0).isReturnStmt()) {
        var returned = owned.getBody().get().getStatement(0).asReturnStmt().getExpression();
        State result = returned.isPresent() ? read(returned.get(), depth + 1, units) : null;
        if (result != null) return result;
      }
      return unknown(owned, owned.getType().asString());
    }
    if (state.phase() == Phase.BUILDER && name.equals("baseUrl") && call.getArguments().size() == 1)
      return new State(state.client(), Phase.BUILDER, state.clean(), scalar(call.getArgument(0)), null, null);
    if (state.phase() == Phase.BUILDER && name.equals("build") && call.getArguments().isEmpty())
      return state.phase(Phase.CLIENT);
    if (state.phase() == Phase.CLIENT && VERBS.contains(name))
      return new State(state.client(), Phase.REQUEST, state.clean(), state.base(), null, verb(call));
    if (state.phase() == Phase.REQUEST && name.equals("uri") && !call.getArguments().isEmpty()) {
      String uri = call.getArguments().stream().anyMatch(FluentHttpDestination::callback)
          ? null : scalar(call.getArgument(0));
      if (call.getArgument(0).isMethodCallExpr() && uri != null && !uri.contains("://")) uri = null;
      return new State(state.client(), Phase.REQUEST, state.clean(), state.base(), uri, state.method());
    }
    if (state.phase() == Phase.REQUEST && HEADERS.contains(name)) return state;
    if (state.phase() == Phase.REQUEST && state.client().terminal(name)) return state.phase(Phase.RESPONSE);
    return state.uncertain();
  }

  private static boolean callback(Expression argument) {
    if (argument.isLambdaExpr() || argument.isMethodReferenceExpr()) return true;
    Node bound = declaration(argument);
    String type = bound instanceof VariableDeclarator variable ? variable.getType().asString()
        : bound instanceof Parameter parameter ? parameter.getType().asString() : "";
    return type.startsWith("Function<") || type.startsWith("java.util.function.Function<");
  }

  private static State unknown(Node node, String type) {
    Client kind = builder(node, type);
    if (kind != null) return new State(kind, Phase.BUILDER, false, null, null, null);
    kind = client(node, type);
    return kind == null ? null : new State(kind, Phase.CLIENT, false, null, null, null);
  }

  private static String verb(MethodCallExpr call) {
    String name = call.getNameAsString();
    if (name.equals("method") && call.getArguments().size() == 1 && !shadowedMethod(call.getArgument(0))) {
      String method = ProgrammaticRequestFacts.methodConstant(call.getArgument(0));
      return method != null && Set.of("GET", "POST", "PUT", "PATCH", "DELETE").contains(method) ? method : null;
    }
    return call.getArguments().isEmpty() && Set.of("get", "post", "put", "patch", "delete").contains(name)
        ? name.toUpperCase(java.util.Locale.ROOT) : null;
  }

  private static boolean shadowedMethod(Expression expression) {
    if (!expression.isFieldAccessExpr()) return false;
    Expression root = expression.asFieldAccessExpr().getScope();
    while (root.isFieldAccessExpr()) root = root.asFieldAccessExpr().getScope();
    return declaration(root) != null;
  }

  private static String scalar(Expression expression) {
    if (expression.isMethodCallExpr()) {
      MethodCallExpr call = expression.asMethodCallExpr();
      if (call.getNameAsString().equals("create") && call.getScope().isPresent() && call.getArguments().size() == 1
          && !valueScope(call)
          && (call.getScope().get().toString().equals("java.net.URI")
              || call.getScope().get().toString().equals("URI")
                  && call.findCompilationUnit().orElseThrow().findAll(com.github.javaparser.ast.body.TypeDeclaration.class).stream().noneMatch(t -> t.getNameAsString().equals("URI"))
                  && call.findCompilationUnit().orElseThrow().getImports().stream().anyMatch(i -> i.getNameAsString().equals("java.net.URI"))))
        return HttpDestination.completeValue(call.getArgument(0));
    }
    return HttpDestination.completeValue(expression);
  }

  private static boolean loadBalancedFactory(MethodDeclaration method) {
    Set<String> annotations = method.getAnnotations().stream().map(AstValues::qualified).collect(java.util.stream.Collectors.toSet());
    return annotations.equals(Set.of("org.springframework.context.annotation.Bean", "org.springframework.cloud.client.loadbalancer.LoadBalanced"));
  }
}
