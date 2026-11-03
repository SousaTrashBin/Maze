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
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.NameExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import java.util.List;
import java.util.Set;

/** Source-qualified default WebClient factories and nonescaping immutable bindings. */
final class WebClientDestination {
  private static final String TYPE = "org.springframework.web.reactive.function.client.WebClient";
  static final Set<String> REQUESTS = Set.of("retrieve", "exchangeToMono", "exchangeToFlux");
  private static final Set<String> VERBS = Set.of("get", "post", "put", "patch", "delete", "head", "options", "method");
  private static final Set<String> HEADERS = Set.of("header", "headers", "accept", "acceptCharset", "contentType", "contentLength", "body", "bodyValue");
  private enum Phase { BUILDER, CLIENT, REQUEST, RESPONSE }
  private record State(Phase phase, boolean clean, String base, String uri) {}
  record Destination(String value) {}

  private WebClientDestination() {}

  static Destination request(MethodCallExpr call) {
    return request(call, List.of(call.findCompilationUnit().orElseThrow()));
  }

  static Destination request(MethodCallExpr call, List<CompilationUnit> units) {
    if (!REQUESTS.contains(call.getNameAsString()) || call.getScope().isEmpty()) return null;
    State state = read(call.getScope().get(), 0, units);
    if (state == null) return null;
    String value = state.uri();
    if (value == null || !state.clean() || state.phase() != Phase.REQUEST) return new Destination(null);
    if (value.startsWith("//")) return new Destination(null);
    if (value.matches("https?://.*")) return new Destination(value);
    if (value.contains(":") || state.base() == null) return new Destination(null);
    return new Destination(state.base().replaceAll("/+$", "") + "/" + value.replaceAll("^/+", ""));
  }

  static boolean response(MethodCallExpr call) {
    return response(call, List.of(call.findCompilationUnit().orElseThrow()));
  }

  static boolean response(MethodCallExpr call, List<CompilationUnit> units) {
    if (!Set.of("bodyToMono", "bodyToFlux").contains(call.getNameAsString()) || call.getScope().isEmpty()) return false;
    State state = read(call.getScope().get(), 0, units);
    return state != null && state.phase() == Phase.RESPONSE;
  }

  private static boolean qualified(Node node, String spelling) {
    if (node instanceof MethodCallExpr call && valueScope(call)) return false;
    if (spelling.equals(TYPE)) return true;
    if (!spelling.equals("WebClient")) return false;
    var unit = node.findCompilationUnit().orElseThrow();
    if (unit.findAll(com.github.javaparser.ast.body.TypeDeclaration.class).stream()
        .anyMatch(t -> t.getNameAsString().equals("WebClient"))) return false;
    return unit.getImports().stream().anyMatch(i -> !i.isStatic() && !i.isAsterisk() && i.getNameAsString().equals(TYPE));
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
      if (!(reference.getParentNode().orElse(null) instanceof MethodCallExpr call)
          || call.getScope().orElse(null) != reference
          || !(VERBS.contains(call.getNameAsString()) || call.getNameAsString().equals("build"))) return false;
    }
    return true;
  }

  private static boolean builder(Node node, String type) {
    if (type.endsWith(".Builder")) return qualified(node, type.substring(0, type.length() - 8));
    return type.equals("Builder")
        && node.findCompilationUnit().orElseThrow().getImports().stream()
            .anyMatch(i -> !i.isStatic() && !i.isAsterisk() && i.getNameAsString().equals(TYPE + ".Builder"))
        && node.findCompilationUnit().orElseThrow().findAll(com.github.javaparser.ast.body.TypeDeclaration.class)
            .stream().noneMatch(t -> t.getNameAsString().equals("Builder"));
  }

  // Only the uncustomized, unique local load-balanced bean and direct constructor wiring.
  private static boolean injected(VariableDeclarator variable, List<CompilationUnit> units) {
    if (!stableInjected(variable)) return false;
    var beans = units.stream().flatMap(u -> u.findAll(MethodDeclaration.class).stream())
        .filter(m -> builder(m, m.getType().asString()))
        .filter(m -> m.getAnnotations().stream().anyMatch(a -> AstValues.qualified(a).equals("org.springframework.context.annotation.Bean")))
        .toList();
    if (beans.size() != 1) return false;
    MethodDeclaration bean = beans.get(0);
    var owner = AstValues.ancestor(bean, ClassOrInterfaceDeclaration.class);
    if (owner.isEmpty() || owner.get().getAnnotations().stream().noneMatch(a -> Set.of(
        "org.springframework.context.annotation.Configuration", "org.springframework.boot.autoconfigure.SpringBootApplication")
        .contains(AstValues.qualified(a))) || !loadBalancedFactory(bean)
        || bean.getAnnotations().stream().anyMatch(a -> !a.isMarkerAnnotationExpr())
        || !bean.getParameters().isEmpty() || bean.getBody().isEmpty()
        || bean.getBody().get().getStatements().size() != 1
        || !bean.getBody().get().getStatement(0).isReturnStmt()) return false;
    var returned = bean.getBody().get().getStatement(0).asReturnStmt().getExpression();
    if (returned.isEmpty() || !returned.get().isMethodCallExpr()) return false;
    MethodCallExpr factory = returned.get().asMethodCallExpr();
    if (!factory.getNameAsString().equals("builder") || !factory.getArguments().isEmpty()
        || factory.getScope().isEmpty() || !qualified(factory, factory.getScope().get().toString())) return false;
    // A singleton builder mutated or leaked by another injected consumer is also uncertain.
    for (CompilationUnit unit : units) {
      if (unit.findAll(MethodCallExpr.class).stream().anyMatch(c -> c.getNameAsString().equals(bean.getNameAsString()))
          || unit.findAll(com.github.javaparser.ast.expr.MethodReferenceExpr.class).stream()
              .anyMatch(r -> r.getIdentifier().equals(bean.getNameAsString()))) return false;
      for (Parameter parameter : unit.findAll(Parameter.class)) {
        if (!builder(parameter, parameter.getType().asString())) continue;
        VariableDeclarator field = constructorField(parameter);
        if (field == null || !stableInjected(field)) return false;
      }
      for (FieldDeclaration field : unit.findAll(FieldDeclaration.class)) {
        for (VariableDeclarator declared : field.getVariables()) {
          if (builder(declared, declared.getType().asString()) && declared.getInitializer().isEmpty()
              && !stableInjected(declared)) return false;
        }
      }
    }
    return true;
  }

  private static VariableDeclarator constructorField(Parameter parameter) {
    if (!(parameter.getParentNode().orElse(null) instanceof ConstructorDeclaration constructor)
        || constructor.getParameters().size() != 1 || !parameter.getAnnotations().isEmpty()
        || !builder(parameter, parameter.getType().asString())
        || constructor.getBody().getStatements().size() != 1
        || !constructor.getBody().getStatement(0).isExpressionStmt()) return null;
    Expression expression = constructor.getBody().getStatement(0).asExpressionStmt().getExpression();
    if (!expression.isAssignExpr()) return null;
    AssignExpr assignment = expression.asAssignExpr();
    if (assignment.getOperator() != AssignExpr.Operator.ASSIGN || !assignment.getTarget().isFieldAccessExpr()
        || !assignment.getTarget().asFieldAccessExpr().getScope().isThisExpr()
        || !assignment.getValue().isNameExpr()
        || !assignment.getValue().asNameExpr().getNameAsString().equals(parameter.getNameAsString())) return null;
    var owner = AstValues.ancestor(constructor, ClassOrInterfaceDeclaration.class);
    if (owner.isEmpty() || owner.get().getConstructors().size() != 1) return null;
    String name = assignment.getTarget().asFieldAccessExpr().getNameAsString();
    return owner.get().getFields().stream().flatMap(f -> f.getVariables().stream())
        .filter(v -> v.getNameAsString().equals(name)).findFirst().orElse(null);
  }

  private static boolean stableInjected(VariableDeclarator variable) {
    var field = AstValues.ancestor(variable, FieldDeclaration.class);
    var owner = AstValues.ancestor(variable, ClassOrInterfaceDeclaration.class);
    if (field.isEmpty() || owner.isEmpty() || !field.get().isPrivate() || !field.get().isFinal()
        || !field.get().getAnnotations().isEmpty() || variable.getInitializer().isPresent()
        || !builder(variable, variable.getType().asString()) || owner.get().getConstructors().size() != 1
        || owner.get().getAnnotations().stream().noneMatch(a -> Set.of(
            "org.springframework.stereotype.Component", "org.springframework.stereotype.Service")
            .contains(AstValues.qualified(a)))) return false;
    ConstructorDeclaration constructor = owner.get().getConstructors().get(0);
    if (!constructor.getAnnotations().isEmpty()) return false;
    if (constructor.getParameters().size() != 1 || constructorField(constructor.getParameter(0)) != variable) return false;
    AssignExpr assignment = constructor.getBody().getStatement(0).asExpressionStmt().getExpression().asAssignExpr();
    for (Expression reference : owner.get().findAll(Expression.class)) {
      if (!(reference.isNameExpr() || reference.isFieldAccessExpr())) continue;
      String name = reference.isNameExpr() ? reference.asNameExpr().getNameAsString() : reference.asFieldAccessExpr().getNameAsString();
      if (!name.equals(variable.getNameAsString())) continue;
      if (reference == assignment.getTarget() || reference == assignment.getValue()) continue;
      Node bound = declaration(reference);
      if (bound != null && !bound.equals(variable)) continue;
      if (!(reference.getParentNode().orElse(null) instanceof MethodCallExpr call)
          || call.getScope().orElse(null) != reference || !call.getNameAsString().equals("build")
          || !call.getArguments().isEmpty()) return false;
    }
    return true;
  }

  private static State read(Expression expression, int depth, List<CompilationUnit> units) {
    if (depth > 24) return null;
    if (expression.isEnclosedExpr()) return read(expression.asEnclosedExpr().getInner(), depth + 1, units);
    if (expression.isNameExpr() || expression.isFieldAccessExpr()) {
      Node node = declaration(expression);
      if (node instanceof VariableDeclarator variable) {
        if (variable.getInitializer().isPresent()) {
          State state = read(variable.getInitializer().get(), depth + 1, units);
          return state == null ? null : new State(state.phase(), state.clean() && stable(variable, expression), state.base(), state.uri());
        }
        String type = variable.getType().asString();
        if (builder(variable, type))
          return new State(Phase.BUILDER, injected(variable, units), null, null);
        if (qualified(variable, type)) return new State(Phase.CLIENT, false, null, null);
      }
      if (node instanceof Parameter parameter) {
        String type = parameter.getType().asString();
        if (builder(parameter, type)) return new State(Phase.BUILDER, false, null, null);
        if (qualified(parameter, type)) return new State(Phase.CLIENT, false, null, null);
      }
      return null;
    }
    if (!expression.isMethodCallExpr()) return null;
    MethodCallExpr call = expression.asMethodCallExpr();
    String name = call.getNameAsString();
    if (call.getScope().isPresent() && qualified(call, call.getScope().get().toString())) {
      if (name.equals("create") && call.getArguments().size() <= 1)
        return new State(Phase.CLIENT, true, call.getArguments().isEmpty() ? null : scalar(call.getArgument(0)), null);
      if (name.equals("builder") && call.getArguments().isEmpty()) return new State(Phase.BUILDER, true, null, null);
      return null;
    }
    State state = call.getScope().isPresent() ? read(call.getScope().get(), depth + 1, units) : null;
    if (state == null) {
      MethodDeclaration owned = null;
      try {
        var method = call.resolve().toAst().orElse(null);
        if (method instanceof MethodDeclaration declared) owned = declared;
      } catch (RuntimeException unresolved) { /* The external Builder return type may be unavailable. */ }
      if (owned == null && call.getArguments().isEmpty() && (call.getScope().isEmpty() || call.getScope().get().isThisExpr())) {
        var cls = AstValues.ancestor(call, com.github.javaparser.ast.body.ClassOrInterfaceDeclaration.class);
        if (cls.isPresent()) {
          var methods = cls.get().getMethodsByName(name).stream().filter(m -> m.getParameters().isEmpty()).toList();
          if (methods.size() == 1) owned = methods.get(0);
        }
      }
      if (owned != null && (owned.isPrivate() || owned.isStatic() || owned.isFinal() || loadBalancedFactory(owned))
          && call.getArguments().isEmpty() && owned.getBody().isPresent()
          && owned.getBody().get().getStatements().size() == 1 && owned.getBody().get().getStatement(0).isReturnStmt()) {
        var returned = owned.getBody().get().getStatement(0).asReturnStmt().getExpression();
        return returned.isPresent() ? read(returned.get(), depth + 1, units) : null;
      }
      return null;
    }
    if (state.phase() == Phase.BUILDER && name.equals("baseUrl") && call.getArguments().size() == 1)
      return new State(Phase.BUILDER, state.clean(), scalar(call.getArgument(0)), null);
    if (state.phase() == Phase.BUILDER && name.equals("build") && call.getArguments().isEmpty())
      return new State(Phase.CLIENT, state.clean(), state.base(), null);
    if (state.phase() == Phase.CLIENT && VERBS.contains(name)) return new State(Phase.REQUEST, state.clean(), state.base(), null);
    if (state.phase() == Phase.REQUEST && name.equals("uri") && !call.getArguments().isEmpty())
      return new State(Phase.REQUEST, state.clean(), state.base(), scalar(call.getArgument(0)));
    if (state.phase() == Phase.REQUEST && HEADERS.contains(name)) return state;
    if (state.phase() == Phase.REQUEST && REQUESTS.contains(name)) return new State(Phase.RESPONSE, state.clean(), state.base(), state.uri());
    return new State(state.phase(), false, state.base(), state.uri());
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
        return HttpDestination.value(call.getArgument(0));
    }
    return HttpDestination.value(expression);
  }

  private static boolean loadBalancedFactory(MethodDeclaration method) {
    Set<String> annotations = method.getAnnotations().stream().map(AstValues::qualified).collect(java.util.stream.Collectors.toSet());
    return annotations.equals(Set.of("org.springframework.context.annotation.Bean", "org.springframework.cloud.client.loadbalancer.LoadBalanced"));
  }
}
