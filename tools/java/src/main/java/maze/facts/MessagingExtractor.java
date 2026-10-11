package maze.facts;

import static maze.facts.AstValues.attributes;
import static maze.facts.AstValues.line;
import static maze.facts.AstValues.simple;
import static maze.facts.AstValues.strings;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.CallableDeclaration;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.ObjectCreationExpr;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/** Bounded Spring Kafka and Quarkus messaging declarations and limitations. */
final class MessagingExtractor {
  private static final Set<String> EMITTER_TYPES = Set.of("Emitter", "MutinyEmitter");
  private static final Set<String> CHANNEL_ANNOTATIONS = Set.of("Incoming", "Outgoing");
  private static final Set<String> UNSUPPORTED_LISTENERS =
      Set.of("RabbitListener", "JmsListener", "KafkaListeners");
  private static final Set<String> UNSUPPORTED_TEMPLATE_TYPES =
      Set.of("RabbitTemplate", "JmsTemplate", "RoutingKafkaTemplate");
  private static final Set<String> SEND_METHODS = Set.of("send", "sendDefault");
  private static final Set<String> BEAN_QUALIFIERS = Set.of("Qualifier", "Resource");
  private static final Set<String> CUSTOM_FACTORY_TYPES =
      Set.of(
          "ProducerFactory",
          "ConsumerFactory",
          "KafkaListenerContainerFactory",
          "ConcurrentKafkaListenerContainerFactory",
          "DefaultKafkaProducerFactory",
          "DefaultKafkaConsumerFactory",
          "RoutingKafkaTemplate");

  private MessagingExtractor() {}

  private static void message(
      List<FactDocument.Message> facts,
      String file,
      Node node,
      String framework,
      String role,
      List<String> names,
      List<String> limits) {
    facts.add(new FactDocument.Message(file, line(node), framework, role, names, limits));
  }

  private static String fieldType(VariableDeclarator variable) {
    return variable.getType().isClassOrInterfaceType()
        ? variable.getType().asClassOrInterfaceType().getNameAsString()
        : "";
  }

  static void messaging(CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    collectAnnotations(unit, file, facts);
    collectUnsupportedBindings(unit, file, facts);
    collectProducerCalls(unit, file, facts);
    collectCustomFactories(unit, file, facts);
  }

  private static void collectAnnotations(
      CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    for (AnnotationExpr annotation : unit.findAll(AnnotationExpr.class)) {
      String name = simple(annotation);
      var attrs = attributes(annotation);
      if (name.equals("KafkaListener")) {
        List<String> limits = new ArrayList<>();
        for (String key :
            List.of("containerFactory", "properties", "topicPattern", "topicPartitions"))
          if (attrs.containsKey(key)) limits.add("KafkaListener " + key + " is not modeled");
        message(
            facts,
            file,
            annotation,
            "spring",
            "consumer",
            attrs.containsKey("topics") ? strings(attrs.get("topics")) : null,
            limits);
      } else if (CHANNEL_ANNOTATIONS.contains(name)) {
        message(
            facts,
            file,
            annotation,
            "quarkus",
            name.equals("Incoming") ? "consumer" : "producer",
            attrs.containsKey("value") ? strings(attrs.get("value")) : null,
            List.of());
      } else if (name.equals("Channel")) {
        Node parent = annotation.getParentNode().orElse(null);
        boolean emitter =
            parent instanceof FieldDeclaration
                && ((FieldDeclaration) parent)
                    .getVariables().stream().allMatch(v -> EMITTER_TYPES.contains(fieldType(v)));
        message(
            facts,
            file,
            annotation,
            "quarkus",
            "producer",
            attrs.containsKey("value") ? strings(attrs.get("value")) : null,
            emitter ? List.of() : List.of("Only field-injected Emitter channels are modeled"));
      } else if (UNSUPPORTED_LISTENERS.contains(name)) {
        message(
            facts,
            file,
            annotation,
            "unsupported",
            "consumer",
            null,
            List.of(name + " binding is unsupported"));
      }
    }
  }

  private static void collectUnsupportedBindings(
      CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    for (FieldDeclaration field : unit.findAll(FieldDeclaration.class))
      for (VariableDeclarator variable : field.getVariables()) {
        String kind = fieldType(variable);
        if (UNSUPPORTED_TEMPLATE_TYPES.contains(kind)
            || (EMITTER_TYPES.contains(kind)
                && field.getAnnotations().stream().noneMatch(a -> simple(a).equals("Channel"))))
          message(
              facts,
              file,
              field,
              "unsupported",
              "producer",
              null,
              List.of(kind + " binding is unsupported"));
      }
    for (VariableDeclarator variable : unit.findAll(VariableDeclarator.class))
      if (fieldType(variable).equals("KafkaTemplate")
          && AstValues.ancestor(variable, FieldDeclaration.class).isEmpty())
        message(
            facts,
            file,
            variable,
            "spring-custom",
            "producer",
            null,
            List.of("Local KafkaTemplate binding is unsupported"));
    for (Parameter parameter : unit.findAll(Parameter.class))
      if (parameter.getType().isClassOrInterfaceType()
          && parameter.getType().asClassOrInterfaceType().getNameAsString().equals("KafkaTemplate"))
        message(
            facts,
            file,
            parameter,
            "spring-custom",
            "producer",
            null,
            List.of("Parameter/constructor KafkaTemplate binding is unsupported"));
  }

  private static void collectProducerCalls(
      CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
      if (!SEND_METHODS.contains(call.getNameAsString()) || call.getScope().isEmpty()) continue;
      var scope = call.getScope().get();
      String receiver =
          scope.isNameExpr()
              ? scope.asNameExpr().getNameAsString()
              : scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr()
                  ? scope.asFieldAccessExpr().getNameAsString()
                  : null;
      if (receiver == null) continue;
      var cls = AstValues.ancestor(call, ClassOrInterfaceDeclaration.class);
      if (cls.isEmpty()) continue;
      var fields =
          cls.get().getFields().stream()
              .flatMap(f -> f.getVariables().stream())
              .filter(
                  v -> v.getNameAsString().equals(receiver) && fieldType(v).equals("KafkaTemplate"))
              .toList();
      if (fields.size() != 1) continue;
      List<String> limits = new ArrayList<>();
      Optional<CallableDeclaration<?>> method = AstValues.enclosingCallable(call);
      if (scope.isNameExpr()
          && method.isPresent()
          && (method.get().getParameters().stream()
                  .anyMatch(p -> p.getNameAsString().equals(receiver))
              || method.get().findAll(VariableDeclarator.class).stream()
                  .anyMatch(v -> v.getNameAsString().equals(receiver))))
        limits.add("KafkaTemplate receiver is shadowed; binding is unknown");
      if (fields.get(0).getInitializer().isPresent())
        limits.add("Custom KafkaTemplate initialization is unsupported");
      var field = AstValues.ancestor(fields.get(0), FieldDeclaration.class).get();
      if (field.getAnnotations().stream().anyMatch(a -> BEAN_QUALIFIERS.contains(simple(a))))
        limits.add("Qualified KafkaTemplate bean binding is unsupported");
      List<String> topics =
          call.getNameAsString().equals("sendDefault")
              ? List.of("@default")
              : call.getArguments().isEmpty() ? null : strings(call.getArgument(0));
      message(facts, file, call, "spring", "producer", topics, limits);
    }
  }

  private static void collectCustomFactories(
      CompilationUnit unit, String file, List<FactDocument.Message> facts) {
    // Custom factories may override Boot's configured broker even in another source file.
    boolean custom =
        unit.findAll(com.github.javaparser.ast.type.ClassOrInterfaceType.class).stream()
                .anyMatch(t -> CUSTOM_FACTORY_TYPES.contains(t.getNameAsString()))
            || unit.findAll(ObjectCreationExpr.class).stream()
                .anyMatch(e -> e.getType().getNameAsString().equals("KafkaTemplate"))
            || unit.findAll(MethodCallExpr.class).stream()
                .anyMatch(c -> c.getNameAsString().equals("setDefaultTopic"))
            || unit.findAll(MethodDeclaration.class).stream()
                .anyMatch(
                    m ->
                        m.getType().isClassOrInterfaceType()
                            && m.getType()
                                .asClassOrInterfaceType()
                                .getNameAsString()
                                .equals("KafkaTemplate"))
            || unit.findAll(ClassOrInterfaceDeclaration.class).stream()
                .anyMatch(
                    c ->
                        c.getExtendedTypes().stream()
                            .anyMatch(t -> t.getNameAsString().equals("KafkaTemplate")));
    if (custom)
      message(
          facts,
          file,
          unit,
          "spring-custom",
          "producer",
          null,
          List.of("Custom Kafka factories/templates require bean-to-broker resolution"));
  }
}
