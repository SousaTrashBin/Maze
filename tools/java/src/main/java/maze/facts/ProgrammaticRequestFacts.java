package maze.facts;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.NameExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import com.github.javaparser.ast.stmt.BlockStmt;
import com.github.javaparser.ast.stmt.ExpressionStmt;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Explicit local Spring entities only; mutation, escape and conditional setup retain unknowns. */
final class ProgrammaticRequestFacts {
  private static final String HTTP = "org.springframework.http.";
  private static final Map<String, String> MEDIA = Map.of(
      "APPLICATION_JSON", "application/json", "APPLICATION_PROBLEM_JSON", "application/problem+json",
      "APPLICATION_XML", "application/xml", "TEXT_PLAIN", "text/plain", "ALL", "*/*");
  private static final Set<String> HTTP_CALLS = Set.of(
      "getForObject", "getForEntity", "postForObject", "postForEntity", "put", "delete",
      "headForHeaders", "optionsForAllow", "exchange", "execute", "patchForObject");

  record Body(String type, Boolean present, List<String> media, List<String> accept) {}

  private ProgrammaticRequestFacts() {}

  static boolean defaultUriHandler(MethodCallExpr call) {
    if (call.getScope().isEmpty()) return false;
    Expression scope = call.getScope().get();
    if (scope.isObjectCreationExpr()) return defaultConstructor(scope.asObjectCreationExpr());
    var variable = local(scope, call);
    // Injected fields and factories cannot prove the URI handler's construction or mutation history.
    return variable != null && variable.getInitializer().isPresent()
        && variable.getInitializer().get().isObjectCreationExpr()
        && defaultConstructor(variable.getInitializer().get().asObjectCreationExpr())
        && policySupported(call, true);
  }

  static boolean policySupported(MethodCallExpr call) {
    return policySupported(call, false);
  }

  private static boolean policySupported(MethodCallExpr call, boolean entireScope) {
    if (call.getScope().isEmpty()) return false;
    Expression scope = call.getScope().get();
    if (scope.isObjectCreationExpr()) return defaultConstructor(scope.asObjectCreationExpr());
    String receiver = receiverName(scope);
    if (receiver == null) return false;
    var variable = local(scope, call);
    Node root = variable == null
        ? AstValues.ancestor(call, ClassOrInterfaceDeclaration.class).orElse(null)
        : AstValues.ancestor(call, BlockStmt.class).orElse(null);
    if (root == null) return false;
    for (var declaration : root.findAll(VariableDeclarator.class)) {
      if (!declaration.getNameAsString().equals(receiver) || declaration.getInitializer().isEmpty())
        continue;
      var initial = declaration.getInitializer().get();
      if (!initial.isObjectCreationExpr() || !defaultConstructor(initial.asObjectCreationExpr()))
        return false;
    }
    for (var use : root.findAll(Expression.class)) {
      if (!receiver.equals(receiverName(use)) || variable != null && !entireScope && !before(use, call)) continue;
      Node parent = use.getParentNode().orElse(null);
      if (!(parent instanceof MethodCallExpr method) || method.getScope().orElse(null) != use
          || !HTTP_CALLS.contains(method.getNameAsString())) return false;
    }
    return true;
  }

  private static boolean defaultConstructor(ObjectCreationExpr initial) {
    return qualified(initial.getType().getNameWithScope(),
        "org.springframework.web.client.RestTemplate", initial.getType())
        && initial.getArguments().isEmpty() && initial.getAnonymousClassBody().isEmpty();
  }

  private static String receiverName(Expression expression) {
    if (expression.isNameExpr()) return expression.asNameExpr().getNameAsString();
    if (expression.isFieldAccessExpr() && expression.asFieldAccessExpr().getScope().isThisExpr())
      return expression.asFieldAccessExpr().getNameAsString();
    return null;
  }

  static String method(MethodCallExpr call) {
    if (!call.getNameAsString().equals("exchange") || call.getArguments().size() < 4) return null;
    return methodConstant(call.getArgument(1));
  }

  static String methodConstant(Expression value) {
    if (!value.isFieldAccessExpr()) return null;
    var selected = value.asFieldAccessExpr();
    String name = selected.getNameAsString();
    return Set.of("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE").contains(name)
        && qualified(selected.getScope().toString(), HTTP + "HttpMethod", selected) ? name : null;
  }

  static Body body(Expression value, MethodCallExpr call) {
    if (value.isNullLiteralExpr()) return new Body(null, false, null, null);
    VariableDeclarator variable = local(value, call);
    Expression initializer = variable == null ? value : variable.getInitializer().orElse(value);
    if (!initializer.isObjectCreationExpr()
        || !qualified(initializer.asObjectCreationExpr().getType().getNameWithScope(), HTTP + "HttpEntity",
            initializer.asObjectCreationExpr().getType()))
      return new Body(type(value), true, null, null);
    var entity = initializer.asObjectCreationExpr();
    if (entity.getAnonymousClassBody().isPresent() || !stable(variable, call)) return unknown();
    Expression payload;
    Expression headers;
    if (entity.getArguments().size() == 2) {
      payload = entity.getArgument(0);
      headers = entity.getArgument(1);
    } else if (entity.getArguments().size() == 1) {
      var argument = entity.getArgument(0);
      var headerVariable = local(argument, call);
      if (headerVariable != null
          && qualified(headerVariable.getType().asString(), HTTP + "HttpHeaders", headerVariable.getType())) {
        payload = null;
        headers = argument;
      } else return new Body(type(argument), !argument.isNullLiteralExpr(), null, null);
    } else return unknown();
    Headers selected = selectedHeaders(headers, entity, call);
    return new Body(payload == null ? null : type(payload),
        payload != null && !payload.isNullLiteralExpr(), selected.contentType(), selected.accept());
  }

  private static Body unknown() {
    return new Body(null, null, null, null);
  }

  private static String type(Expression expression) {
    if (expression.isNullLiteralExpr()) return null;
    try { return expression.calculateResolvedType().describe(); }
    catch (RuntimeException unresolved) { return null; }
  }

  private static VariableDeclarator local(Expression expression, MethodCallExpr call) {
    if (!expression.isNameExpr()) return null;
    BlockStmt block = AstValues.ancestor(call, BlockStmt.class).orElse(null);
    if (block == null) return null;
    List<VariableDeclarator> matches = new ArrayList<>();
    for (var statement : block.getStatements()) {
      if (!before(statement, call)) break;
      if (!statement.isExpressionStmt()
          || !statement.asExpressionStmt().getExpression().isVariableDeclarationExpr()) continue;
      var declaration = statement.asExpressionStmt().getExpression().asVariableDeclarationExpr();
      for (var variable : declaration.getVariables())
        if (variable.getNameAsString().equals(expression.asNameExpr().getNameAsString())) matches.add(variable);
    }
    return matches.size() == 1 ? matches.get(0) : null;
  }

  private static boolean before(Node left, Node right) {
    return left.getEnd().isPresent() && right.getBegin().isPresent()
        && left.getEnd().get().isBefore(right.getBegin().get());
  }

  private static boolean stable(VariableDeclarator variable, MethodCallExpr call) {
    if (variable == null) return true;
    BlockStmt block = AstValues.ancestor(call, BlockStmt.class).orElseThrow();
    for (var use : block.findAll(NameExpr.class)) {
      if (!use.getNameAsString().equals(variable.getNameAsString())
          || !before(variable, use) || !before(use, call)) continue;
      Node parent = use.getParentNode().orElse(null);
      if (!(parent instanceof MethodCallExpr previous)
          || !Set.of("postForObject", "postForEntity", "put", "exchange").contains(previous.getNameAsString())
          || HttpReceiverResolver.httpReceiver(previous) != FactDocument.HttpReceiverKind.SUPPORTED
          || !previous.getArguments().contains(use)) return false;
    }
    return true;
  }

  private record Headers(List<String> contentType, List<String> accept) {}

  private static Headers selectedHeaders(Expression expression, ObjectCreationExpr entity, MethodCallExpr call) {
    var variable = local(expression, call);
    if (variable == null || variable.getInitializer().isEmpty()) return new Headers(null, null);
    var initial = variable.getInitializer().get();
    if (!initial.isObjectCreationExpr()
        || !qualified(initial.asObjectCreationExpr().getType().getNameWithScope(), HTTP + "HttpHeaders",
            initial.asObjectCreationExpr().getType())
        || !initial.asObjectCreationExpr().getArguments().isEmpty()
        || initial.asObjectCreationExpr().getAnonymousClassBody().isPresent()) return new Headers(null, null);
    BlockStmt block = AstValues.ancestor(call, BlockStmt.class).orElseThrow();
    List<String> contentType = null, accept = null;
    for (var use : block.findAll(NameExpr.class)) {
      if (!use.getNameAsString().equals(variable.getNameAsString())
          || !before(variable, use) || !before(use, call)) continue;
      Node parent = use.getParentNode().orElse(null);
      if (parent == entity) continue;
      if (!(parent instanceof MethodCallExpr method) || method.getScope().orElse(null) != use
          || !(method.getParentNode().orElse(null) instanceof ExpressionStmt statement)
          || statement.getParentNode().orElse(null) != block)
        return new Headers(null, null);
      if (method.getArguments().size() == 1 && method.getNameAsString().equals("setContentType")) {
        String media = media(method.getArgument(0));
        if (media == null) return new Headers(null, null);
        contentType = List.of(media);
      } else if (method.getArguments().size() == 1 && method.getNameAsString().equals("setAccept")) {
        accept = mediaList(method.getArgument(0));
        if (accept == null) return new Headers(null, null);
      } else if (method.getArguments().size() == 2 && method.getNameAsString().equals("set")
          && method.getArgument(0).isStringLiteralExpr() && method.getArgument(1).isStringLiteralExpr()) {
        String name = method.getArgument(0).asStringLiteralExpr().asString();
        String value = method.getArgument(1).asStringLiteralExpr().asString();
        if (name.equalsIgnoreCase("Content-Type")) contentType = List.of(value);
        else if (name.equalsIgnoreCase("Accept")) {
          var values = List.of(value.split("\\s*,\\s*", -1));
          accept = values.stream().anyMatch(String::isBlank) ? null : values;
        }
      } else return new Headers(null, null);
    }
    return new Headers(contentType, accept);
  }

  private static List<String> mediaList(Expression expression) {
    if (!expression.isMethodCallExpr()) return null;
    var list = expression.asMethodCallExpr();
    if (!list.getNameAsString().equals("of") || list.getScope().isEmpty()
        || !qualified(list.getScope().get().toString(), "java.util.List", expression)) return null;
    List<String> values = new ArrayList<>();
    for (var item : list.getArguments()) {
      String value = media(item);
      if (value == null) return null;
      values.add(value);
    }
    return values;
  }

  private static String media(Expression expression) {
    if (expression.isFieldAccessExpr()) {
      var field = expression.asFieldAccessExpr();
      return qualified(field.getScope().toString(), HTTP + "MediaType", expression)
          ? MEDIA.get(field.getNameAsString()) : null;
    }
    if (expression.isMethodCallExpr()) {
      var method = expression.asMethodCallExpr();
      if (Set.of("valueOf", "parseMediaType").contains(method.getNameAsString())
          && method.getScope().isPresent()
          && qualified(method.getScope().get().toString(), HTTP + "MediaType", expression)
          && method.getArguments().size() == 1 && method.getArgument(0).isStringLiteralExpr())
        return method.getArgument(0).asStringLiteralExpr().asString();
    }
    return null;
  }

  static boolean qualified(String spelling, String expected, Node node) {
    var unit = node.findCompilationUnit().orElseThrow();
    if (!(node instanceof com.github.javaparser.ast.type.Type)) {
      String first = spelling.split("\\.", 2)[0];
      if (unit.findAll(VariableDeclarator.class).stream().anyMatch(v -> v.getNameAsString().equals(first))
          || unit.findAll(Parameter.class).stream().anyMatch(p -> p.getNameAsString().equals(first))
          || unit.findAll(TypeDeclaration.class).stream().anyMatch(t -> t.getNameAsString().equals(first))
          || spelling.contains(".") && unit.getImports().stream().anyMatch(i -> !i.isAsterisk()
              && i.getName().getIdentifier().equals(first))) return false;
    }
    if (spelling.equals(expected)) return true;
    if (!spelling.equals(expected.substring(expected.lastIndexOf('.') + 1))) return false;
    if (unit.findAll(TypeDeclaration.class).stream().anyMatch(t -> t.getNameAsString().equals(spelling)))
      return false;
    if (unit.getImports().stream().anyMatch(i -> !i.isStatic() && !i.isAsterisk()
        && i.getNameAsString().equals(expected))) return true;
    if (unit.getImports().stream().anyMatch(i -> !i.isStatic() && !i.isAsterisk()
        && i.getName().getIdentifier().equals(spelling))) return false;
    // A sole wildcard of the expected package is affirmative provenance; competing ones are ambiguous.
    var wildcards = unit.getImports().stream().filter(i -> !i.isStatic() && i.isAsterisk()).toList();
    return wildcards.size() == 1
        && wildcards.get(0).getNameAsString().equals(expected.substring(0, expected.lastIndexOf('.')));
  }
}
