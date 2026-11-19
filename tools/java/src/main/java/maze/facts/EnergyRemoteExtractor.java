package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.AssignExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.MethodReferenceExpr;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/**
 * Energy-only remote work: message sends and receives, gRPC client calls and gRPC providers.
 *
 * <p>The shared messaging and gRPC extractors feed topology and logical checks and refuse
 * constructor-injected emitters, templates and Mutiny stubs. Energy needs only "this method
 * triggers that handler", so these facts accept those shapes. Names are string literals or
 * static final String constants from source; anything else stays unnamed (a gap downstream).
 */
final class EnergyRemoteExtractor {
  private EnergyRemoteExtractor() {}

  private static final Set<String> EMITTER_SENDS = Set.of(
      "send", "sendAndForget", "sendAndAwait", "sendMessage", "sendMessageAndForget", "sendMessageAndAwait");
  private static final Set<String> KAFKA_SENDS = Set.of("send", "sendDefault");

  static void extract(CompilationUnit unit, String file, FactDocument facts, List<CompilationUnit> units) {
    for (var cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
      if (cls.isInterface()) continue;
      receives(cls, file, facts, units);
      provider(cls, file, facts);
    }
    for (var call : unit.findAll(MethodCallExpr.class))
      call.getScope().ifPresent(scope -> remote(scope, call.getNameAsString(), call, call.getArguments(), file, facts, units));
    for (var reference : unit.findAll(MethodReferenceExpr.class))
      remote(reference.getScope(), reference.getIdentifier(), reference, List.of(), file, facts, units);
  }

  private static void remote(Expression scope, String name, Node site, List<Expression> arguments,
      String file, FactDocument facts, List<CompilationUnit> units) {
    String receiver = scope.isNameExpr() ? scope.asNameExpr().getNameAsString()
        : scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr()
            ? scope.asFieldAccessExpr().getNameAsString() : null;
    if (receiver == null) return;
    var cls = AstValues.ancestor(site, ClassOrInterfaceDeclaration.class).orElse(null);
    if (cls == null) return;
    var binding = binding(cls, site, receiver);
    if (binding == null) return;
    var position = (site instanceof MethodCallExpr call ? call.getName() : site).getBegin().orElseThrow();
    String type = binding.type();
    if (type.contains("Emitter") && EMITTER_SENDS.contains(name)) {
      String channel = annotation(binding.annotations(), "Channel").map(a -> constant(value(a), units)).orElse(null);
      facts.energyMessages.add(new FactDocument.EnergyMessage(file, position.line, position.column, "send", "smallrye",
          channel == null ? List.of() : List.of(channel)));
    } else if (type.contains("KafkaTemplate") && KAFKA_SENDS.contains(name)) {
      String topic = name.equals("send") && !arguments.isEmpty() ? constant(arguments.get(0), units) : null;
      facts.energyMessages.add(new FactDocument.EnergyMessage(file, position.line, position.column, "send", "kafka",
          topic == null ? List.of() : List.of(topic)));
    } else {
      String service = annotation(binding.annotations(), "GrpcClient").isPresent() ? rpcService(type)
          : type.contains("Grpc.") && type.endsWith("Stub") ? rpcService(type) : null;
      if (service != null && !name.startsWith("with") && !Set.of("getChannel", "getCallOptions").contains(name))
        facts.energyRpc.add(new FactDocument.EnergyRpc(file, position.line, position.column, "client", service, name, List.of()));
    }
  }

  private record Binding(String type, List<AnnotationExpr> annotations) {}

  /**
   * The declared type and annotations of a receiver: a local or parameter of the enclosing
   * method, or a field, whose annotations may sit on the constructor parameter assigned to it.
   */
  private static Binding binding(ClassOrInterfaceDeclaration cls, Node site, String receiver) {
    var method = AstValues.ancestor(site, MethodDeclaration.class).orElse(null);
    if (method != null)
      for (Parameter parameter : method.getParameters())
        if (parameter.getNameAsString().equals(receiver))
          return new Binding(parameter.getTypeAsString(), parameter.getAnnotations());
    for (FieldDeclaration field : cls.getFields())
      for (var variable : field.getVariables())
        if (variable.getNameAsString().equals(receiver)) {
          List<AnnotationExpr> annotations = new ArrayList<>(field.getAnnotations());
          for (var constructor : cls.getConstructors())
            for (var assign : constructor.findAll(AssignExpr.class)) {
              var target = assign.getTarget();
              String assigned = target.isFieldAccessExpr() ? target.asFieldAccessExpr().getNameAsString()
                  : target.isNameExpr() ? target.asNameExpr().getNameAsString() : null;
              if (receiver.equals(assigned) && assign.getValue().isNameExpr())
                for (Parameter parameter : constructor.getParameters())
                  if (parameter.getNameAsString().equals(assign.getValue().asNameExpr().getNameAsString()))
                    annotations.addAll(parameter.getAnnotations());
            }
          return new Binding(variable.getTypeAsString(), annotations);
        }
    return null;
  }

  private static void receives(ClassOrInterfaceDeclaration cls, String file, FactDocument facts, List<CompilationUnit> units) {
    for (var method : cls.getMethods()) {
      int line = AstValues.line(method);
      annotation(method.getAnnotations(), "Incoming").ifPresent(a -> {
        String channel = constant(value(a), units);
        facts.energyMessages.add(new FactDocument.EnergyMessage(file, line, 1, "receive", "smallrye",
            channel == null ? List.of() : List.of(channel)));
      });
      annotation(method.getAnnotations(), "KafkaListener").ifPresent(a -> {
        Expression topics = AstValues.attributes(a).get("topics");
        List<String> names = new ArrayList<>();
        if (topics != null && topics.isArrayInitializerExpr())
          topics.asArrayInitializerExpr().getValues().forEach(v -> Optional.ofNullable(constant(v, units)).ifPresent(names::add));
        else if (topics != null) Optional.ofNullable(constant(topics, units)).ifPresent(names::add);
        facts.energyMessages.add(new FactDocument.EnergyMessage(file, line, 1, "receive", "kafka", names));
      });
    }
  }

  private static void provider(ClassOrInterfaceDeclaration cls, String file, FactDocument facts) {
    String service = null;
    for (var parent : cls.getExtendedTypes())
      if (parent.asString().endsWith("ImplBase")) service = rpcService(parent.asString());
    if (service == null && annotation(cls.getAnnotations(), "GrpcService").isPresent())
      for (var parent : cls.getImplementedTypes()) service = rpcService(parent.asString());
    if (service == null) return;
    List<FactDocument.NamedLine> methods = new ArrayList<>();
    for (var method : cls.getMethods())
      if (!method.isStatic()) methods.add(new FactDocument.NamedLine(method.getNameAsString(), AstValues.line(method)));
    facts.energyRpc.add(new FactDocument.EnergyRpc(file, AstValues.line(cls), 1, "provider", service, "", methods));
  }

  /** The proto service a stub, Mutiny interface or ImplBase names: LocationsGrpc.LocationsBlockingStub -> Locations. */
  static String rpcService(String type) {
    String name = type.replaceAll("<.*>", "");
    if (name.contains("Grpc.")) name = name.substring(0, name.indexOf("Grpc."));
    name = name.substring(name.lastIndexOf('.') + 1);
    return name.startsWith("Mutiny") && name.length() > 6 ? name.substring(6) : name;
  }

  private static Optional<AnnotationExpr> annotation(List<AnnotationExpr> annotations, String simple) {
    return annotations.stream().filter(a -> a.getName().getIdentifier().equals(simple)).findFirst();
  }

  private static Expression value(AnnotationExpr annotation) {
    return AstValues.attributes(annotation).get("value");
  }

  /** A string literal, or a static final String field of a source class initialized by one. */
  static String constant(Expression expression, List<CompilationUnit> units) {
    if (expression == null) return null;
    if (expression.isStringLiteralExpr()) return expression.asStringLiteralExpr().asString();
    String owner = null;
    String field;
    if (expression.isNameExpr()) field = expression.asNameExpr().getNameAsString();
    else if (expression.isFieldAccessExpr()) {
      field = expression.asFieldAccessExpr().getNameAsString();
      owner = expression.asFieldAccessExpr().getScope().toString();
      owner = owner.substring(owner.lastIndexOf('.') + 1);
    } else return null;
    var local = AstValues.ancestor(expression, ClassOrInterfaceDeclaration.class).orElse(null);
    List<String> found = new ArrayList<>();
    for (var unit : units)
      for (var cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
        if (owner != null ? !cls.getNameAsString().equals(owner) : cls != local) continue;
        for (var declaration : cls.getFields())
          if (declaration.isStatic() && declaration.isFinal())
            for (var variable : declaration.getVariables())
              if (variable.getNameAsString().equals(field))
                variable.getInitializer().filter(Expression::isStringLiteralExpr)
                    .ifPresent(i -> found.add(i.asStringLiteralExpr().asString()));
      }
    // Several same-named owners or values: leave it unnamed rather than guess.
    return found.size() == 1 ? found.get(0) : null;
  }
}
