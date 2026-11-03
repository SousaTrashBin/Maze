package maze.facts;

import static maze.facts.AstValues.attributes;
import static maze.facts.AstValues.line;
import static maze.facts.AstValues.strings;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.FieldAccessExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.NameExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import com.github.javaparser.ast.type.Type;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/** Source-qualified Spring Kafka and Quarkus messaging evidence and limitations. */
final class MessagingExtractor {
  private static final String KAFKA_TEMPLATE = "org.springframework.kafka.core.KafkaTemplate";
  private static final String KAFKA_LISTENER = "org.springframework.kafka.annotation.KafkaListener";
  private static final String CHANNEL = "org.eclipse.microprofile.reactive.messaging.Channel";
  private static final String INCOMING = "org.eclipse.microprofile.reactive.messaging.Incoming";
  private static final String OUTGOING = "org.eclipse.microprofile.reactive.messaging.Outgoing";
  private static final Set<String> EMITTER_TYPES = Set.of(
      "org.eclipse.microprofile.reactive.messaging.Emitter", "io.smallrye.reactive.messaging.MutinyEmitter");
  private static final Set<String> UNSUPPORTED_LISTENERS = Set.of(
      "org.springframework.amqp.rabbit.annotation.RabbitListener",
      "org.springframework.jms.annotation.JmsListener", "org.springframework.kafka.annotation.KafkaListeners");
  private static final Set<String> UNSUPPORTED_TEMPLATE_TYPES = Set.of(
      "org.springframework.amqp.rabbit.core.RabbitTemplate", "org.springframework.jms.core.JmsTemplate",
      "org.springframework.kafka.core.RoutingKafkaTemplate");
  private static final Set<String> SEND_METHODS = Set.of("send", "sendDefault");
  private static final Set<String> INJECTION_ANNOTATIONS = Set.of(
      "jakarta.inject.Inject", "javax.inject.Inject", "org.springframework.beans.factory.annotation.Autowired");
  private static final Set<String> CUSTOM_FACTORY_TYPES = Set.of(
      "org.springframework.kafka.core.ProducerFactory", "org.springframework.kafka.core.ConsumerFactory",
      "org.springframework.kafka.config.KafkaListenerContainerFactory",
      "org.springframework.kafka.config.ConcurrentKafkaListenerContainerFactory",
      "org.springframework.kafka.core.DefaultKafkaProducerFactory",
      "org.springframework.kafka.core.DefaultKafkaConsumerFactory",
      "org.springframework.kafka.core.RoutingKafkaTemplate");

  private MessagingExtractor() {}

  private static void message(List<FactDocument.Message> facts, String file, Node node,
      String framework, String role, List<String> names, List<String> limits) {
    facts.add(new FactDocument.Message(file, line(node), framework, role, names, limits));
  }

  private static String qualified(Type type) {
    if (!type.isClassOrInterfaceType()) return "";
    var reference = type.asClassOrInterfaceType();
    String name = reference.getNameWithScope();
    if (name.contains(".")) return name;
    var unit = type.findCompilationUnit().orElseThrow();
    if (unit.findAll(TypeDeclaration.class).stream().anyMatch(t -> t.getNameAsString().equals(name))) return "";
    var imports = unit.getImports().stream().filter(i -> !i.isStatic() && !i.isAsterisk()
        && i.getName().getIdentifier().equals(name)).map(i -> i.getNameAsString()).distinct().toList();
    if (imports.size() == 1) return imports.get(0);
    if (imports.size() > 1) return "";
    try { return reference.resolve().asReferenceType().getQualifiedName(); }
    catch (RuntimeException unresolved) { return ""; }
  }

  private static AnnotationExpr channel(FieldDeclaration field) {
    return field.getAnnotations().stream().filter(a -> CHANNEL.equals(AstValues.qualified(a))).findFirst().orElse(null);
  }

  static void messaging(CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    collectAnnotations(unit, file, facts);
    collectUnsupportedBindings(unit, file, facts);
    collectProducerCalls(unit, file, facts);
    collectCustomFactories(unit, file, facts);
  }

  private static void collectAnnotations(CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    for (AnnotationExpr annotation : unit.findAll(AnnotationExpr.class)) {
      String name = AstValues.qualified(annotation);
      var attrs = attributes(annotation);
      if (name.equals(KAFKA_LISTENER)) {
        List<String> limits = new ArrayList<>();
        for (String key : List.of("containerFactory", "properties", "topicPattern", "topicPartitions"))
          if (attrs.containsKey(key)) limits.add("KafkaListener " + key + " is not modeled");
        message(facts, file, annotation, "spring", "consumer",
            attrs.containsKey("topics") ? strings(attrs.get("topics")) : null, limits);
      } else if (Set.of(INCOMING, OUTGOING).contains(name)) {
        boolean declaration = annotation.getParentNode().orElse(null) instanceof MethodDeclaration;
        message(facts, file, annotation, "quarkus", name.equals(INCOMING) ? "consumer" : "producer",
            declaration && attrs.containsKey("value") ? strings(attrs.get("value")) : null,
            declaration ? List.of() : List.of("Messaging annotations require a method declaration"));
      } else if (name.equals(CHANNEL)) {
        Node parent = annotation.getParentNode().orElse(null);
        if (!(parent instanceof FieldDeclaration field)
            || field.getVariables().stream().anyMatch(v -> !EMITTER_TYPES.contains(qualified(v.getType()))))
          message(facts, file, annotation, "quarkus", "producer", null,
              List.of("Only qualified field-injected Emitter channels are modeled"));
        // A valid @Channel declaration alone does not establish message production.
      } else if (UNSUPPORTED_LISTENERS.contains(name)) {
        message(facts, file, annotation, "unsupported", "consumer", null,
            List.of(annotation.getName().getIdentifier() + " binding is unsupported"));
      }
    }
  }

  private static void collectUnsupportedBindings(CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    for (FieldDeclaration field : unit.findAll(FieldDeclaration.class))
      for (VariableDeclarator variable : field.getVariables()) {
        String kind = qualified(variable.getType());
        if (UNSUPPORTED_TEMPLATE_TYPES.contains(kind) || EMITTER_TYPES.contains(kind) && channel(field) == null)
          message(facts, file, field, "unsupported", "producer", null,
              List.of(variable.getType().asString() + " binding is unsupported"));
      }
    for (VariableDeclarator variable : unit.findAll(VariableDeclarator.class)) {
      String type = qualified(variable.getType());
      if ((type.equals(KAFKA_TEMPLATE) || EMITTER_TYPES.contains(type))
          && AstValues.ancestor(variable, FieldDeclaration.class).isEmpty())
        message(facts, file, variable, type.equals(KAFKA_TEMPLATE) ? "spring-custom" : "quarkus", "producer", null,
            List.of("Local messaging receiver binding is unsupported"));
    }
    for (Parameter parameter : unit.findAll(Parameter.class)) {
      String type = qualified(parameter.getType());
      if (type.equals(KAFKA_TEMPLATE) || EMITTER_TYPES.contains(type))
        message(facts, file, parameter, type.equals(KAFKA_TEMPLATE) ? "spring-custom" : "quarkus", "producer", null,
            List.of("Parameter/constructor messaging receiver binding is unsupported"));
    }
  }

  private static String receiver(Expression scope) {
    if (scope.isNameExpr()) return scope.asNameExpr().getNameAsString();
    if (scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr()
        && scope.asFieldAccessExpr().getScope().asThisExpr().getTypeName().isEmpty())
      return scope.asFieldAccessExpr().getNameAsString();
    return null;
  }

  private static boolean shadowed(NameExpr reference) {
    var callable = AstValues.enclosingCallable(reference);
    return callable.isPresent() && (callable.get().findAll(Parameter.class).stream()
        .anyMatch(p -> p.getNameAsString().equals(reference.getNameAsString()))
        || callable.get().findAll(VariableDeclarator.class).stream()
            .anyMatch(v -> v.getNameAsString().equals(reference.getNameAsString())));
  }

  private static boolean sendUse(Expression reference, boolean spring) {
    return reference.getParentNode().orElse(null) instanceof MethodCallExpr call
        && call.getScope().orElse(null) == reference
        && (spring ? SEND_METHODS.contains(call.getNameAsString()) : call.getNameAsString().equals("send"));
  }

  private static List<String> bindingLimits(VariableDeclarator variable, FieldDeclaration field,
      ClassOrInterfaceDeclaration owner, Expression scope, boolean spring) {
    List<String> limits = new ArrayList<>();
    String kind = spring ? "KafkaTemplate" : "Emitter";
    if (scope.isNameExpr() && shadowed(scope.asNameExpr())) limits.add(kind + " receiver is shadowed; binding is unknown");
    if (field.isStatic() || field.getVariables().size() != 1 || variable.getInitializer().isPresent())
      limits.add("Custom " + kind + " initialization/static injection is unsupported");
    if (field.getAnnotations().stream().anyMatch(a -> {
      String name = AstValues.qualified(a);
      return !INJECTION_ANNOTATIONS.contains(name) && !(name.equals(CHANNEL) && !spring);
    })) limits.add("Qualified/custom " + kind + " bean binding is unsupported");
    boolean unstable = owner.findAll(NameExpr.class).stream().anyMatch(reference ->
        reference.getNameAsString().equals(variable.getNameAsString()) && !shadowed(reference) && !sendUse(reference, spring))
        || owner.findAll(FieldAccessExpr.class).stream().anyMatch(reference ->
            reference.getNameAsString().equals(variable.getNameAsString())
                && (receiver(reference) == null || !sendUse(reference, spring)));
    if (unstable) limits.add(kind + " receiver is reassigned, escapes or has unsupported usage");
    if (AstValues.ancestor(scope, ObjectCreationExpr.class).stream().anyMatch(o -> o.getAnonymousClassBody().isPresent()))
      limits.add(kind + " receiver in an anonymous class is not modeled");
    return limits;
  }

  private static void collectProducerCalls(CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
      if (!SEND_METHODS.contains(call.getNameAsString()) || call.getScope().isEmpty()) continue;
      Expression scope = call.getScope().get();
      String name = receiver(scope);
      var owner = AstValues.ancestor(call, ClassOrInterfaceDeclaration.class);
      if (name == null || owner.isEmpty()) continue;
      var fields = owner.get().getFields().stream().flatMap(f -> f.getVariables().stream())
          .filter(v -> v.getNameAsString().equals(name)).toList();
      if (fields.size() != 1) continue;
      VariableDeclarator variable = fields.get(0);
      String type = qualified(variable.getType());
      boolean spring = type.equals(KAFKA_TEMPLATE);
      if (!spring && (!EMITTER_TYPES.contains(type) || !call.getNameAsString().equals("send"))) continue;
      FieldDeclaration field = AstValues.ancestor(variable, FieldDeclaration.class).orElseThrow();
      AnnotationExpr channel = channel(field);
      List<String> limits = bindingLimits(variable, field, owner.get(), scope, spring);
      if (!spring && channel == null) limits.add("Emitter send requires a qualified @Channel field injection");
      int arguments = call.getArguments().size();
      if (spring ? call.getNameAsString().equals("sendDefault") ? arguments < 1 || arguments > 4
          : arguments < 2 || arguments > 5 : arguments != 1)
        limits.add("Messaging send overload is unsupported");
      List<String> names = null;
      if (limits.isEmpty()) {
        if (spring) names = call.getNameAsString().equals("sendDefault") ? List.of("@default")
            : strings(call.getArgument(0));
        else names = attributes(channel).containsKey("value") ? strings(attributes(channel).get("value")) : null;
      }
      message(facts, file, call, spring ? "spring" : "quarkus", "producer", names, limits);
    }
  }

  private static void collectCustomFactories(CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    // Custom factories may override Boot's configured broker even in another source file.
    boolean custom = unit.findAll(com.github.javaparser.ast.type.ClassOrInterfaceType.class).stream()
        .anyMatch(t -> CUSTOM_FACTORY_TYPES.contains(qualified(t)))
        || unit.findAll(ObjectCreationExpr.class).stream().anyMatch(e -> qualified(e.getType()).equals(KAFKA_TEMPLATE))
        || unit.findAll(MethodCallExpr.class).stream().anyMatch(c -> c.getNameAsString().equals("setDefaultTopic")
            && c.getScope().isPresent() && receiver(c.getScope().get()) != null
            && AstValues.ancestor(c, ClassOrInterfaceDeclaration.class).stream().flatMap(o -> o.getFields().stream())
                .flatMap(f -> f.getVariables().stream()).anyMatch(v -> v.getNameAsString().equals(receiver(c.getScope().get()))
                    && qualified(v.getType()).equals(KAFKA_TEMPLATE)))
        || unit.findAll(MethodDeclaration.class).stream().anyMatch(m -> qualified(m.getType()).equals(KAFKA_TEMPLATE))
        || unit.findAll(ClassOrInterfaceDeclaration.class).stream().anyMatch(c -> c.getExtendedTypes().stream()
            .anyMatch(t -> qualified(t).equals(KAFKA_TEMPLATE)));
    if (custom) message(facts, file, unit, "spring-custom", "producer", null,
        List.of("Custom Kafka factories/templates require bean-to-broker resolution"));
  }
}
