package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.ConstructorDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.AssignExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/** Explicit Quarkus roles and direct receiver calls; generated types are qualified against Buf later. */
final class GrpcBindingExtractor {
  private static final Set<String> BEAN = Set.of(
      "io.quarkus.grpc.GrpcService", "jakarta.enterprise.context.ApplicationScoped",
      "jakarta.inject.Singleton");
  private static final Set<String> SAFE = Set.of(
      "io.quarkus.grpc.GrpcService", "jakarta.enterprise.context.ApplicationScoped",
      "jakarta.inject.Singleton", "io.smallrye.common.annotation.Blocking",
      "io.smallrye.common.annotation.NonBlocking", "lombok.extern.slf4j.Slf4j");
  private static final Set<String> NON_RPC = Set.of(
      "clone", "equals", "finalize", "getClass", "hashCode", "notify", "notifyAll", "toString", "wait",
      "build", "getCallOptions", "getChannel", "withCallCredentials", "withCompression",
      "withDeadline", "withDeadlineAfter", "withExecutor", "withInterceptors",
      "withMaxInboundMessageSize", "withMaxOutboundMessageSize", "withOption", "withWaitForReady");
  private GrpcBindingExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts, Set<String> classes) {
    for (var cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
      if (cls.isInterface()) continue;
      var limits = new ArrayList<String>();
      if (cls.isAbstract() || cls.isNestedType()
          || cls.getAnnotations().stream().anyMatch(a -> !SAFE.contains(AstValues.qualified(a))))
        limits.add("Conditional, customized or nested Quarkus bean activation is unresolved.");
      if (cls.getAnnotations().stream().anyMatch(a -> AstValues.qualified(a).equals("io.quarkus.grpc.GrpcService"))) {
        var parents = new ArrayList<>(cls.getImplementedTypes());
        parents.addAll(cls.getExtendedTypes());
        if (parents.size() != 1) {
          var unresolved = new ArrayList<>(limits);
          unresolved.add("A single generated provider interface/base declaration is required.");
          emit(file, cls, cls.getNameAsString(), "provider", null, null, List.of(), unresolved, facts);
        } else {
          var type = parents.get(0);
          String qualified = GrpcCallExtractor.qualified(type, type.asString(), classes);
          emit(file, cls, cls.getNameAsString(), "provider", qualified, null, List.of(), limits, facts);
        }
      }
      if (cls.getAnnotations().stream().noneMatch(a -> BEAN.contains(AstValues.qualified(a))))
        limits.add("Quarkus CDI bean ownership is unresolved.");
      for (var field : cls.getFields()) {
        var annotation = client(field.getAnnotations());
        if (annotation == null) continue;
        for (var variable : field.getVariables()) {
          var localLimits = new ArrayList<>(limits);
          if (field.isStatic() || variable.getInitializer().isPresent() || field.getVariables().size() != 1
              || cls.findAll(AssignExpr.class).stream().anyMatch(a -> targets(a, variable)))
            localLimits.add("Injected client field initialization or mutation is unresolved.");
          binding(file, cls, variable, annotation, localLimits, facts, classes);
        }
      }
      for (var constructor : cls.getConstructors()) {
        for (var parameter : constructor.getParameters()) {
          var annotation = client(parameter.getAnnotations());
          if (annotation == null) continue;
          var localLimits = new ArrayList<>(limits);
          if (cls.getConstructors().size() != 1)
            localLimits.add("Multiple constructors leave client injection unresolved.");
          binding(file, cls, parameter, annotation, localLimits, facts, classes);
        }
      }
    }
  }

  private static AnnotationExpr client(List<AnnotationExpr> annotations) {
    return annotations.stream().filter(a -> AstValues.qualified(a).equals("io.quarkus.grpc.GrpcClient"))
        .findFirst().orElse(null);
  }

  private static void binding(String file, ClassOrInterfaceDeclaration cls, Node declaration,
      AnnotationExpr annotation, List<String> limits, FactDocument facts, Set<String> classes) {
    var type = declaration instanceof VariableDeclarator v ? v.getType() : ((Parameter) declaration).getType();
    String name = declaration instanceof VariableDeclarator v ? v.getNameAsString() : ((Parameter) declaration).getNameAsString();
    String qualified = GrpcCallExtractor.qualified(type, type.asString(), classes);
    var attributes = AstValues.attributes(annotation);
    var value = attributes.get("value");
    String clientName = value == null && attributes.isEmpty() ? name
        : attributes.size() == 1 && value != null && value.isStringLiteralExpr()
            ? value.asStringLiteralExpr().asString() : null;
    if (clientName == null || !clientName.matches("[A-Za-z0-9_-]+")) {
      clientName = null;
      limits.add("gRPC client configuration name is not a supported literal.");
    }
    Node receiver = declaration;
    if (declaration instanceof Parameter parameter) {
      var constructor = AstValues.ancestor(parameter, ConstructorDeclaration.class).orElseThrow();
      var assignments = constructor.findAll(AssignExpr.class).stream()
          .filter(a -> a.getValue().isNameExpr()
              && GrpcCallExtractor.declaration(a.getValue()) == parameter).toList();
      if (assignments.size() == 1 && assignments.get(0).getOperator() == AssignExpr.Operator.ASSIGN) {
        Node assigned = GrpcCallExtractor.declaration(assignments.get(0).getTarget());
        if (assigned instanceof VariableDeclarator field
            && AstValues.ancestor(field, FieldDeclaration.class).filter(FieldDeclaration::isFinal).isPresent()
            && field.getInitializer().isEmpty()
            && cls.findAll(AssignExpr.class).stream().filter(a -> targets(a, field)).count() == 1)
          receiver = field;
        else limits.add("Constructor client field assignment is unresolved.");
      } else if (!assignments.isEmpty()) limits.add("Constructor client assignment is unresolved.");
    }
    var calls = new ArrayList<FactDocument.GrpcCall>();
    for (var call : cls.findAll(MethodCallExpr.class)) {
      if (call.getScope().isEmpty() || !directOwner(call, cls)) continue;
      Node resolved = GrpcCallExtractor.declaration(call.getScope().get());
      if (resolved != receiver && resolved != declaration) continue;
      if (qualified == null || NON_RPC.contains(call.getNameAsString())) continue;
      if (call.getArguments().size() != 1) {
        if (!limits.contains("Direct gRPC call arguments are outside the supported unary shape."))
          limits.add("Direct gRPC call arguments are outside the supported unary shape.");
        continue;
      }
      var position = call.getName().getBegin().orElseThrow();
      calls.add(new FactDocument.GrpcCall(file, position.line, position.column,
          call.getNameAsString(), "rpc", qualified, null));
    }
    emit(file, declaration, name, "client", qualified, clientName, calls, limits, facts);
  }

  private static boolean targets(AssignExpr assignment, VariableDeclarator declaration) {
    return GrpcCallExtractor.declaration(assignment.getTarget()) == declaration;
  }

  private static boolean directOwner(Node node, ClassOrInterfaceDeclaration owner) {
    if (AstValues.ancestor(node, ClassOrInterfaceDeclaration.class).orElse(null) != owner) return false;
    for (Node parent = node; parent != owner; parent = parent.getParentNode().orElseThrow())
      if (parent instanceof ObjectCreationExpr creation && creation.getAnonymousClassBody().isPresent()
          && creation.getAnonymousClassBody().get().stream().anyMatch(member -> member.isAncestorOf(node))) return false;
    return true;
  }

  private static void emit(String file, Node declaration, String name, String role, String type,
      String client, List<FactDocument.GrpcCall> calls, List<String> limits, FactDocument facts) {
    var token = declaration instanceof ClassOrInterfaceDeclaration cls ? cls.getName()
        : declaration instanceof VariableDeclarator variable ? variable.getName() : ((Parameter) declaration).getName();
    var position = token.getBegin().orElseThrow();
    facts.grpcBindings.add(new FactDocument.GrpcBinding(file, position.line, position.column,
        name, role, type, client, calls, List.copyOf(limits)));
  }
}
