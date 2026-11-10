package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import com.github.javaparser.ast.stmt.BlockStmt;
import java.math.BigInteger;
import java.util.Set;

/** Source-declared gRPC candidates; Python qualifies service/method names against local protobuf. */
final class GrpcCallExtractor {
  private static final Set<String> FACTORIES = Set.of("newStub", "newBlockingStub", "newFutureStub");
  private static final Set<String> OPTIONS = Set.of("withDeadlineAfter", "withDeadline", "withWaitForReady",
      "withCompression", "withCallCredentials", "withInterceptors", "withExecutor", "withOption");
  private record Stub(String service, Integer deadline) {}
  private GrpcCallExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts, Set<String> sourceClasses) {
    for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
      if (call.getScope().isEmpty()) continue;
      String name = call.getNameAsString();
      String type = qualifiedExpression(call.getScope().get(), sourceClasses);
      String kind = null;
      Integer deadline = null;
      if (Set.of("forAddress", "forTarget").contains(name)
          && "io.grpc.ManagedChannelBuilder".equals(type)) kind = "channel";
      else if (FACTORIES.contains(name) && type != null && type.endsWith("Grpc")) kind = "stub";
      else if (!OPTIONS.contains(name)) {
        Stub stub = stub(call.getScope().get(), sourceClasses, 0);
        if (stub != null) {
          type = stub.service();
          deadline = stub.deadline();
          kind = "rpc";
        }
      }
      if (kind == null) continue;
      var position = call.getName().getBegin().orElseThrow();
      facts.grpcCalls.add(new FactDocument.GrpcCall(
          file, position.line, position.column, name, kind, type, deadline));
    }
  }

  private static Stub stub(Expression expression, Set<String> classes, int depth) {
    if (depth > 12) return null;
    if (expression.isEnclosedExpr()) return stub(expression.asEnclosedExpr().getInner(), classes, depth + 1);
    if (expression.isMethodCallExpr()) {
      var call = expression.asMethodCallExpr();
      if (call.getScope().isEmpty()) return null;
      String owner = qualifiedExpression(call.getScope().get(), classes);
      if (FACTORIES.contains(call.getNameAsString()) && owner != null && owner.endsWith("Grpc"))
        return new Stub(owner, null);
      if (!OPTIONS.contains(call.getNameAsString())) return null;
      Stub receiver = stub(call.getScope().get(), classes, depth + 1);
      if (receiver == null) return null;
      // The last deadline-setting call replaces an earlier deadline, even when unresolved.
      if (call.getNameAsString().equals("withDeadlineAfter"))
        return new Stub(receiver.service(), duration(call, classes) ? call.getName().getBegin().orElseThrow().line : null);
      if (call.getNameAsString().equals("withDeadline")) {
        Integer line = null;
        if (call.getArguments().size() == 1 && call.getArgument(0).isMethodCallExpr()) {
          var value = call.getArgument(0).asMethodCallExpr();
          if (value.getNameAsString().equals("after") && value.getScope().isPresent()
              && "io.grpc.Deadline".equals(qualifiedExpression(value.getScope().get(), classes))
              && duration(value, classes)) line = call.getName().getBegin().orElseThrow().line;
        }
        return new Stub(receiver.service(), line);
      }
      return receiver;
    }
    Node declaration = declaration(expression);
    var type = declaration instanceof VariableDeclarator variable ? variable.getType()
        : declaration instanceof Parameter parameter ? parameter.getType() : null;
    if (type == null) return null;
    try {
      var resolved = type.resolve();
      if (resolved.isReferenceType() && resolved.asReferenceType().getTypeDeclaration()
          .flatMap(t -> t.toAst()).isPresent()) return null;
    } catch (RuntimeException unresolved) { /* Missing generated stubs retain source spelling. */ }
    if (declaration instanceof VariableDeclarator variable && variable.getInitializer().isPresent()) {
      Stub initial = stub(variable.getInitializer().get(), classes, depth + 1);
      if (initial != null) {
        boolean local = AstValues.ancestor(variable, FieldDeclaration.class).isEmpty();
        var callable = AstValues.enclosingCallable(variable);
        boolean unchanged = callable.isPresent() && callable.equals(AstValues.enclosingCallable(expression))
            && variable.getBegin().orElseThrow().isBefore(expression.getBegin().orElseThrow())
            && callable.get().findAll(com.github.javaparser.ast.expr.AssignExpr.class).stream()
                .noneMatch(a -> a.getTarget().findAll(com.github.javaparser.ast.expr.NameExpr.class).stream()
                    .anyMatch(n -> n.getNameAsString().equals(variable.getNameAsString())));
        return new Stub(initial.service(), local && unchanged ? initial.deadline() : null);
      }
    }
    String name = qualified(type, type.asString(), classes);
    if (name == null) return null;
    int split = name.lastIndexOf('.');
    if (split < 0) return null;
    String owner = name.substring(0, split);
    String service = owner.substring(owner.lastIndexOf('.') + 1);
    if (!service.endsWith("Grpc")) return null;
    String base = service.substring(0, service.length() - 4);
    if (!Set.of(base + "Stub", base + "BlockingStub", base + "FutureStub").contains(name.substring(split + 1)))
      return null;
    return new Stub(owner, null);
  }

  private static boolean duration(MethodCallExpr call, Set<String> classes) {
    if (call.getArguments().size() != 2) return false;
    var amount = call.getArgument(0);
    String number = amount.isIntegerLiteralExpr() ? amount.asIntegerLiteralExpr().getValue()
        : amount.isLongLiteralExpr() ? amount.asLongLiteralExpr().getValue().replaceAll("[lL]$", "") : "";
    if (!number.matches("[1-9][0-9]*") || number.length() > 19
        || new BigInteger(number).compareTo(BigInteger.valueOf(Long.MAX_VALUE)) > 0) return false;
    String unit = call.getArgument(1).toString();
    int split = unit.lastIndexOf('.');
    return split > 0 && call.getArgument(1).isFieldAccessExpr()
        && "java.util.concurrent.TimeUnit".equals(qualifiedExpression(call.getArgument(1).asFieldAccessExpr().getScope(), classes))
        && Set.of("NANOSECONDS", "MICROSECONDS", "MILLISECONDS", "SECONDS", "MINUTES", "HOURS", "DAYS")
            .contains(unit.substring(split + 1));
  }

  private static Node declaration(Expression expression) {
    try {
      Node value = expression.isNameExpr() ? expression.asNameExpr().resolve().toAst().orElse(null)
          : expression.isFieldAccessExpr() ? expression.asFieldAccessExpr().resolve().toAst().orElse(null) : null;
      if (value instanceof FieldDeclaration field && field.getVariables().size() == 1) return field.getVariable(0);
      if (value instanceof VariableDeclarationExpr local && local.getVariables().size() == 1) return local.getVariable(0);
      if (value != null) return value;
    } catch (RuntimeException unresolved) { /* Missing generated types do not erase source declarations. */ }
    String name = expression.isNameExpr() ? expression.asNameExpr().getNameAsString()
        : expression.isFieldAccessExpr() && expression.asFieldAccessExpr().getScope().isThisExpr()
            ? expression.asFieldAccessExpr().getNameAsString() : null;
    if (name == null) return null;
    var callable = AstValues.enclosingCallable(expression);
    if (expression.isNameExpr() && callable.isPresent()) {
      for (var parameter : callable.get().getParameters())
        if (parameter.getNameAsString().equals(name)) return parameter;
      Node local = null;
      for (var variable : callable.get().findAll(VariableDeclarator.class)) {
        if (!variable.getNameAsString().equals(name) || variable.getBegin().isEmpty()
            || AstValues.ancestor(variable, FieldDeclaration.class).isPresent()
            || !variable.getBegin().get().isBefore(expression.getBegin().orElseThrow())) continue;
        var block = AstValues.ancestor(variable, BlockStmt.class);
        if (block.isPresent() && block.get().isAncestorOf(expression)) local = variable;
      }
      if (local != null) return local;
    }
    var owner = AstValues.ancestor(expression, com.github.javaparser.ast.body.ClassOrInterfaceDeclaration.class);
    if (owner.isPresent())
      for (var field : owner.get().getFields())
        for (var variable : field.getVariables())
          if (variable.getNameAsString().equals(name)) return variable;
    return null;
  }

  private static String qualified(Node node, String spelling, Set<String> classes) {
    if (!spelling.matches("[A-Za-z_$][\\w$]*(?:\\.[A-Za-z_$][\\w$]*)*")) return null;
    var unit = node.findCompilationUnit().orElseThrow();
    String first = spelling.split("\\.")[0];
    if (unit.findAll(com.github.javaparser.ast.body.TypeDeclaration.class).stream()
        .anyMatch(t -> t.getNameAsString().equals(first))) return null;
    var imports = unit.getImports().stream().filter(i -> !i.isStatic() && !i.isAsterisk()
        && i.getName().getIdentifier().equals(first)).map(i -> i.getNameAsString()).distinct().toList();
    String result = imports.size() == 1 ? imports.get(0) + spelling.substring(first.length())
        : Character.isLowerCase(first.charAt(0)) && spelling.contains(".") ? spelling
        : unit.getPackageDeclaration().map(p -> p.getNameAsString() + ".").orElse("") + spelling;
    String top = result.contains("Grpc.") ? result.substring(0, result.indexOf("Grpc.") + 4) : result;
    return classes.contains(top) ? null : result;
  }

  private static String qualifiedExpression(Expression expression, Set<String> classes) {
    Expression root = expression;
    while (root.isFieldAccessExpr()) root = root.asFieldAccessExpr().getScope();
    if (declaration(root) != null) return null;
    if (expression.getParentNode().orElse(null) instanceof MethodCallExpr call
        && call.getScope().orElse(null) == expression) {
      try {
        if (call.resolve().declaringType().toAst().isPresent()) return null;
      } catch (RuntimeException unresolved) { /* No target dependency resolution is required. */ }
    }
    return qualified(expression, expression.toString(), classes);
  }
}
