package maze.facts;

import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AssignExpr;
import com.github.javaparser.ast.expr.BinaryExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.UnaryExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import java.util.HashMap;
import java.util.Map;

/** Recover an authority from immutable expressions and one pure, statically bound helper. */
final class HttpDestination {
  private HttpDestination() {}

  static String value(Expression expression) {
    return value(expression, Map.of(), true, 0, true);
  }

  static String completeValue(Expression expression) {
    return value(expression, Map.of(), true, 0, false);
  }

  private static String value(Expression expression, Map<String, String> bindings,
                              boolean helper, int depth, boolean partialPath) {
    if (depth > 16) return null;
    if (expression.isStringLiteralExpr()) {
      String literal = expression.asStringLiteralExpr().asString();
      return literal.length() <= 1048576 ? literal : null;
    }
    if (expression.isEnclosedExpr())
      return value(expression.asEnclosedExpr().getInner(), bindings, helper, depth + 1, partialPath);
    if (expression.isBinaryExpr() && expression.asBinaryExpr().getOperator() == BinaryExpr.Operator.PLUS) {
      var binary = expression.asBinaryExpr();
      String left = value(binary.getLeft(), bindings, helper, depth + 1, partialPath);
      String right = value(binary.getRight(), bindings, helper, depth + 1, partialPath);
      if (left == null) return null;
      if (right != null) return left.length() + (long) right.length() <= 1048576 ? left + right : null;
      // An unknown path suffix cannot change an already delimited authority.
      return partialPath && left.matches("https?://[^/\\s?#]+/.*") ? left : null;
    }
    if (expression.isNameExpr()) {
      String name = expression.asNameExpr().getNameAsString();
      if (bindings.containsKey(name)) return bindings.get(name);
      try {
        var declaration = expression.asNameExpr().resolve().toAst().orElse(null);
        if (declaration instanceof VariableDeclarationExpr locals && locals.getVariables().size() == 1)
          declaration = locals.getVariable(0);
        if (declaration instanceof FieldDeclaration fields && fields.getVariables().size() == 1)
          declaration = fields.getVariable(0);
        if (!(declaration instanceof VariableDeclarator variable)
            || variable.getInitializer().isEmpty()) return null;
        var field = AstValues.ancestor(variable, FieldDeclaration.class);
        if (field.isPresent()) {
          if (!field.get().isStatic() || !field.get().isFinal()) return null;
        } else {
          var callable = AstValues.enclosingCallable(expression);
          if (callable.isEmpty() || !AstValues.enclosingCallable(variable).equals(callable)
              || variable.getBegin().orElseThrow().isAfter(expression.getBegin().orElseThrow())
              || callable.get().findAll(AssignExpr.class).stream().anyMatch(a -> a.getTarget().toString().equals(name))
              || callable.get().findAll(UnaryExpr.class).stream().anyMatch(a -> a.getExpression().toString().equals(name))) return null;
        }
        return value(variable.getInitializer().get(), bindings, helper, depth + 1, partialPath);
      } catch (RuntimeException unresolved) {
        return null;
      }
    }
    if (helper && expression.isMethodCallExpr()) {
      MethodCallExpr call = expression.asMethodCallExpr();
      try {
        var declaration = call.resolve().toAst().orElse(null);
        if (!(declaration instanceof MethodDeclaration method)
            || !(method.isPrivate() || method.isStatic() || method.isFinal())
            || method.getBody().isEmpty() || method.getBody().get().getStatements().size() != 1
            || !method.getBody().get().getStatement(0).isReturnStmt()
            || method.getParameters().size() != call.getArguments().size()) return null;
        Map<String, String> arguments = new HashMap<>();
        for (int i = 0; i < method.getParameters().size(); i++) {
          String argument = value(call.getArgument(i), bindings, false, depth + 1, partialPath);
          if (argument == null) return null;
          arguments.put(method.getParameter(i).getNameAsString(), argument);
        }
        var returned = method.getBody().get().getStatement(0).asReturnStmt().getExpression();
        return returned.isPresent() ? value(returned.get(), arguments, false, depth + 1, partialPath) : null;
      } catch (RuntimeException unresolved) {
        return null;
      }
    }
    return null;
  }
}
