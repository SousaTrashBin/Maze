package maze.facts;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.*;
import com.github.javaparser.ast.stmt.*;
import java.util.ArrayList;
import java.util.List;
import java.util.LinkedHashMap;

/** Bounded reaching definitions; initializer candidates never prove mutable field values. */
final class HttpAlternatives {
  private HttpAlternatives() {}

  static List<FactDocument.HttpDestination> values(Expression expression) {
    return values(expression, 0);
  }

  private static List<FactDocument.HttpDestination> bounded(List<FactDocument.HttpDestination> values) {
    var unique = new LinkedHashMap<String, FactDocument.HttpDestination>();
    for (var value : values) unique.putIfAbsent(value.value() + "\0" + value.kind() + "\0" + value.pathKnown(), value);
    return unique.size() > 8 ? List.of() : List.copyOf(unique.values());
  }

  private static List<FactDocument.HttpDestination> values(Expression expression, int depth) {
    if (depth > 16) return List.of();
    if (expression.isEnclosedExpr()) return values(expression.asEnclosedExpr().getInner(), depth + 1);
    if (expression.isConditionalExpr()) {
      var conditional = expression.asConditionalExpr();
      var left = values(conditional.getThenExpr(), depth + 1);
      var right = values(conditional.getElseExpr(), depth + 1);
      if (left.isEmpty() || right.isEmpty()) return List.of();
      var all = new ArrayList<>(left); all.addAll(right); return bounded(all);
    }
    if (expression.isBinaryExpr() && expression.asBinaryExpr().getOperator() == BinaryExpr.Operator.PLUS) {
      var binary = expression.asBinaryExpr();
      var left = values(binary.getLeft(), depth + 1);
      var right = values(binary.getRight(), depth + 1);
      var all = new ArrayList<FactDocument.HttpDestination>();
      for (var a : left) {
        if (right.isEmpty()) {
          if (!a.value().matches("https?://[^/\\s?#]+/.*")) return List.of();
          all.add(new FactDocument.HttpDestination(a.value() + "{maze_dynamic}", a.kind(), false, a.line()));
        } else for (var b : right) {
          if (a.value().length() + (long) b.value().length() > 1048576) return List.of();
          all.add(new FactDocument.HttpDestination(a.value() + b.value(),
              a.kind().equals("proven") && b.kind().equals("proven") ? "proven" : "initializer_candidate",
              a.pathKnown() && b.pathKnown(), a.line()));
        }
      }
      return bounded(all);
    }
    if (expression.isNameExpr() || expression.isFieldAccessExpr()) {
      try {
        Node declaration = expression.isNameExpr() ? expression.asNameExpr().resolve().toAst().orElse(null)
            : expression.asFieldAccessExpr().resolve().toAst().orElse(null);
        if (declaration instanceof com.github.javaparser.ast.expr.VariableDeclarationExpr locals && locals.getVariables().size() == 1)
          declaration = locals.getVariable(0);
        if (declaration instanceof FieldDeclaration fields && fields.getVariables().size() == 1)
          declaration = fields.getVariable(0);
        if (!(declaration instanceof VariableDeclarator variable)) return List.of();
        var field = AstValues.ancestor(variable, FieldDeclaration.class);
        if (field.isPresent()) {
          var initial = variable.getInitializer().map(v -> values(v, depth + 1)).orElse(List.of());
          if (field.get().isStatic() && field.get().isFinal()) return initial;
          return initial.stream().map(v -> new FactDocument.HttpDestination(v.value(), "initializer_candidate", v.pathKnown(), AstValues.line(variable))).toList();
        }
        var callable = AstValues.enclosingCallable(expression);
        if (callable.isEmpty() || !AstValues.enclosingCallable(variable).equals(callable)) return List.of();
        return flow(callable.get(), expression, variable, List.of(), depth + 1);
      } catch (RuntimeException unresolved) { return List.of(); }
    }
    String literal = HttpDestination.value(expression);
    return literal == null ? List.of() : List.of(new FactDocument.HttpDestination(literal, "proven", expression.isStringLiteralExpr(), AstValues.line(expression)));
  }

  private static boolean contains(Node node, Node use) {
    return node == use || node.isAncestorOf(use);
  }

  private static boolean target(Expression expression, VariableDeclarator variable) {
    try {
      Node declaration = expression.isNameExpr() ? expression.asNameExpr().resolve().toAst().orElse(null) : null;
      if (declaration instanceof VariableDeclarationExpr locals && locals.getVariables().size() == 1) declaration = locals.getVariable(0);
      return declaration == variable;
    } catch (RuntimeException unresolved) { return false; }
  }

  private static List<FactDocument.HttpDestination> flow(Node node, Expression use, VariableDeclarator variable,
      List<FactDocument.HttpDestination> current, int depth) {
    if (node.getBegin().isPresent() && use.getBegin().isPresent() && node.getBegin().get().isAfter(use.getBegin().get())) return current;
    if ((node instanceof ForStmt || node instanceof ForEachStmt || node instanceof WhileStmt || node instanceof DoStmt)
        && contains(node, use) && !contains(node, variable)
        && (node.findAll(AssignExpr.class).stream().anyMatch(a -> target(a.getTarget(), variable))
            || node.findAll(UnaryExpr.class).stream().anyMatch(a -> target(a.getExpression(), variable)))) current = List.of();
    if (node instanceof IfStmt branch) {
      if (branch.getCondition().findAll(AssignExpr.class).stream().anyMatch(a -> target(a.getTarget(), variable))
          || branch.getCondition().findAll(UnaryExpr.class).stream().anyMatch(a -> target(a.getExpression(), variable))) current = List.of();
      if (contains(branch.getCondition(), use)) return current;
      if (contains(branch.getThenStmt(), use)) return flow(branch.getThenStmt(), use, variable, current, depth);
      if (branch.getElseStmt().isPresent() && contains(branch.getElseStmt().get(), use)) return flow(branch.getElseStmt().get(), use, variable, current, depth);
      var a = flow(branch.getThenStmt(), use, variable, current, depth);
      var b = branch.getElseStmt().isPresent() ? flow(branch.getElseStmt().get(), use, variable, current, depth) : current;
      if (a.isEmpty() || b.isEmpty()) return List.of();
      var all = new ArrayList<>(a); all.addAll(b); return bounded(all);
    }
    if (node == variable) return variable.getInitializer().map(v -> values(v, depth + 1)).orElse(List.of());
    if (node instanceof AssignExpr assignment && target(assignment.getTarget(), variable))
      return assignment.getOperator() == AssignExpr.Operator.ASSIGN ? values(assignment.getValue(), depth + 1) : List.of();
    if (node instanceof UnaryExpr unary && target(unary.getExpression(), variable)) return List.of();
    if (node instanceof Statement && !(node instanceof BlockStmt) && !(node instanceof ExpressionStmt) && !contains(node, use)) {
      if (node.findAll(AssignExpr.class).stream().anyMatch(a -> target(a.getTarget(), variable))
          || node.findAll(UnaryExpr.class).stream().anyMatch(a -> target(a.getExpression(), variable))) return List.of();
    }
    for (Node child : node.getChildNodes()) {
      if (child == use) break;
      current = flow(child, use, variable, current, depth);
      if (contains(child, use)) break;
    }
    return current;
  }
}
