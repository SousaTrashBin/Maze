import com.github.javaparser.JavaParser;
import com.github.javaparser.ParserConfiguration;
import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.*;
import com.github.javaparser.ast.expr.*;
import com.github.javaparser.ast.stmt.*;
import com.github.javaparser.printer.DefaultPrettyPrinter;
import com.github.javaparser.printer.configuration.DefaultConfigurationOption;
import com.github.javaparser.printer.configuration.DefaultPrinterConfiguration;
import com.github.javaparser.printer.configuration.DefaultPrinterConfiguration.ConfigOption;
import com.github.javaparser.symbolsolver.JavaSymbolSolver;
import com.github.javaparser.symbolsolver.resolution.typesolvers.*;
import com.google.gson.GsonBuilder;
import java.nio.file.*;
import java.util.*;

/** MAZE-owned helper. Parses target source; never compiles or loads target classes. */
public final class MazeJavaFacts {
    // Comments are source evidence, not part of a serialized argument expression.
    static final DefaultPrettyPrinter HTTP_ARGUMENT_PRINTER = new DefaultPrettyPrinter(
        new DefaultPrinterConfiguration()
            .removeOption(new DefaultConfigurationOption(ConfigOption.PRINT_COMMENTS))
            .removeOption(new DefaultConfigurationOption(ConfigOption.PRINT_JAVADOC)));
    static int line(Node node) { return node.getBegin().map(p -> p.line).orElse(1); }
    static boolean ignored(Path path) {
        for (Path part : path) {
            if (part.toString().startsWith(".") || Set.of("target", "build", "tests", "test", "node_modules", "infra", "helm", "ci", "pipeline", "docs", "scripts", "deploy", "workloads", "__pycache__").contains(part.toString())) return true;
        }
        return false;
    }
    static String type(com.github.javaparser.ast.type.Type type) {
        try { return type.resolve().describe(); }
        catch (RuntimeException unresolved) { return "?" + type.asString(); }
    }
    static String httpReceiver(MethodCallExpr call) {
        if (call.getScope().isEmpty()) return "unknown";
        Expression scope = call.getScope().get();
        try {
            var resolved = scope.calculateResolvedType();
            if (resolved.isTypeVariable()) return "unknown";
            if (Set.of("org.springframework.web.client.RestTemplate", "org.springframework.web.client.RestOperations").contains(resolved.describe())) return "supported";
            if (resolved.isReferenceType()) {
                for (var ancestor : resolved.asReferenceType().getAllAncestors())
                    if (Set.of("org.springframework.web.client.RestTemplate", "org.springframework.web.client.RestOperations").contains(ancestor.describe())) return "supported";
            }
            return "other";
        } catch (RuntimeException unresolved) { /* Source-only declarations may lack dependency jars. */ }
        Node declaration = null;
        try {
            if (scope.isNameExpr()) declaration = scope.asNameExpr().resolve().toAst().orElse(null);
            else if (scope.isFieldAccessExpr()) declaration = scope.asFieldAccessExpr().resolve().toAst().orElse(null);
        } catch (RuntimeException unresolved) { }
        if (declaration == null) {
            String receiver = scope.isNameExpr() ? scope.asNameExpr().getNameAsString()
                : scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr() ? scope.asFieldAccessExpr().getNameAsString() : null;
            if (receiver != null) {
                Optional<CallableDeclaration<?>> callable = call.findAncestor(CallableDeclaration.class).map(c -> (CallableDeclaration<?>) c);
                if (scope.isNameExpr() && callable.isPresent()) {
                    for (var parameter : callable.get().getParameters()) if (parameter.getNameAsString().equals(receiver)) declaration = parameter;
                    // Only preceding locals whose lexical scope contains this call may shadow a field.
                    for (var variable : callable.get().findAll(VariableDeclarator.class)) {
                        if (!variable.getNameAsString().equals(receiver) || variable.findAncestor(FieldDeclaration.class).isPresent()
                            || variable.getBegin().isEmpty() || call.getBegin().isEmpty() || variable.getBegin().get().isAfter(call.getBegin().get())) continue;
                        Node lexical = variable.getParentNode().orElse(null);
                        while (lexical != null && !(lexical instanceof BlockStmt) && !(lexical instanceof ForStmt) && !(lexical instanceof ForEachStmt)) lexical = lexical.getParentNode().orElse(null);
                        boolean visible = false;
                        for (Node node = call; node != null; node = node.getParentNode().orElse(null)) if (node == lexical) visible = true;
                        if (visible) declaration = variable;
                    }
                }
                if (declaration == null) {
                    var cls = call.findAncestor(ClassOrInterfaceDeclaration.class);
                    if (cls.isPresent()) for (var field : cls.get().getFields()) for (var variable : field.getVariables()) if (variable.getNameAsString().equals(receiver)) declaration = variable;
                }
            }
        }
        var declaredType = declaration instanceof VariableDeclarator variable ? variable.getType()
            : declaration instanceof Parameter parameter ? parameter.getType()
            : declaration instanceof FieldDeclaration field ? field.getElementType() : null;
        if (declaredType == null || declaredType.isVarType()) return "unknown";
        return httpType(declaredType, new HashSet<>());
    }

    static String httpType(com.github.javaparser.ast.type.Type declaredType, Set<String> visited) {
        String spelling = declaredType.asString();
        try {
            var resolved = declaredType.resolve();
            if (resolved.isTypeVariable()) return "unknown";
            if (Set.of("org.springframework.web.client.RestTemplate", "org.springframework.web.client.RestOperations").contains(resolved.describe())) return "supported";
            if (!resolved.isReferenceType()) return "other";
            var reference = resolved.asReferenceType();
            if (!visited.add(reference.describe())) return "unknown";
            var declaration = reference.getTypeDeclaration().flatMap(d -> d.toAst());
            if (declaration.isPresent() && declaration.get() instanceof ClassOrInterfaceDeclaration cls) {
                // Parent types retain their own compilation unit's imports and package.
                boolean uncertain = false;
                for (var parent : cls.getExtendedTypes()) {
                    String kind = httpType(parent, visited);
                    if (kind.equals("supported")) return kind;
                    uncertain |= kind.equals("unknown");
                }
                for (var parent : cls.getImplementedTypes()) {
                    String kind = httpType(parent, visited);
                    if (kind.equals("supported")) return kind;
                    uncertain |= kind.equals("unknown");
                }
                return uncertain ? "unknown" : "other";
            }
            for (var ancestor : reference.getAllAncestors())
                if (Set.of("org.springframework.web.client.RestTemplate", "org.springframework.web.client.RestOperations").contains(ancestor.describe())) return "supported";
            return "other";
        } catch (RuntimeException unresolved) { /* Unresolved dependencies cannot establish non-HTTP ancestry. */ }
        if (Set.of("org.springframework.web.client.RestTemplate", "org.springframework.web.client.RestOperations").contains(spelling)) return "supported";
        if (!Set.of("RestTemplate", "RestOperations").contains(spelling)) return "unknown";
        var unit = declaredType.findCompilationUnit().orElseThrow();
        var imports = unit.getImports();
        if (imports.stream().anyMatch(i -> !i.isAsterisk() && !i.isStatic() && i.getNameAsString().equals("org.springframework.web.client." + spelling))) return "supported";
        if (imports.stream().anyMatch(i -> !i.isAsterisk() && i.getName().getIdentifier().equals(spelling))) return "unknown";
        // A sole Spring wildcard is affirmative provenance; competing wildcard packages are ambiguous.
        if (imports.stream().anyMatch(i -> !i.isStatic() && i.isAsterisk() && i.getNameAsString().equals("org.springframework.web.client"))
            && imports.stream().noneMatch(i -> !i.isStatic() && i.isAsterisk() && !i.getNameAsString().equals("org.springframework.web.client"))) return "supported";
        return "unknown";
    }

    static List<Map<String, String>> annotationFacts(List<AnnotationExpr> annotations) {
        return annotations.stream().map(a -> Map.of("name", simple(a), "arguments", String.join(", ", attributes(a).entrySet().stream().sorted(Map.Entry.comparingByKey()).map(e -> e.getKey() + "=" + e.getValue().toString()).toList()))).toList();
    }

    static String simple(AnnotationExpr annotation) { return annotation.getName().getIdentifier(); }
    static Map<String, Expression> attributes(AnnotationExpr annotation) {
        Map<String, Expression> result = new HashMap<>();
        if (annotation.isSingleMemberAnnotationExpr()) result.put("value", annotation.asSingleMemberAnnotationExpr().getMemberValue());
        if (annotation.isNormalAnnotationExpr()) for (var pair : annotation.asNormalAnnotationExpr().getPairs()) result.put(pair.getNameAsString(), pair.getValue());
        return result;
    }
    static List<String> strings(Expression expression) {
        if (expression == null) return List.of("");
        if (expression.isStringLiteralExpr()) return List.of(expression.asStringLiteralExpr().asString());
        if (expression.isArrayInitializerExpr()) {
            List<String> values = new ArrayList<>();
            for (var value : expression.asArrayInitializerExpr().getValues()) {
                if (!value.isStringLiteralExpr()) return null;
                values.add(value.asStringLiteralExpr().asString());
            }
            return values;
        }
        return null;
    }
    static List<String> paths(List<AnnotationExpr> annotations) {
        for (var annotation : annotations) {
            String name = simple(annotation);
            if (name.equals("Path") || name.endsWith("Mapping")) {
                var values = attributes(annotation);
                return strings(values.getOrDefault("path", values.get("value")));
            }
        }
        return List.of("");
    }
    static boolean versioned(List<AnnotationExpr> annotations) {
        for (var annotation : annotations) {
            if (!routing(annotation)) continue;
            for (String key : Set.of("Produces", "Consumes").contains(simple(annotation)) ? List.of("value") : List.of("headers", "consumes", "produces")) {
                var expression = attributes(annotation).get(key);
                if (expression == null) continue;
                var values = key.equals("headers") ? strings(expression) : mediaStrings(expression);
                if (values == null) continue;
                for (String value : values) {
                    if (key.equals("headers") && value.matches("(?i)^(?:X-API-Version|API-Version|Version)\\s*=\\s*[^!\\s]+$")) return true;
                    if (!key.equals("headers") && value.matches("(?i).*[/;.+-]v[0-9]+(?:[.+; -].*|$)")) return true;
                }
            }
        }
        return false;
    }
    static boolean uncertain(List<AnnotationExpr> annotations) {
        for (var annotation : annotations) {
            if (!routing(annotation)) continue;
            for (String key : List.of("path", "value", "headers", "consumes", "produces")) {
                var expression = attributes(annotation).get(key);
                boolean media = Set.of("Produces", "Consumes").contains(simple(annotation)) || Set.of("consumes", "produces").contains(key);
                if (expression != null && (media ? mediaStrings(expression) : strings(expression)) == null) return true;
            }
        }
        return false;
    }
    static boolean routing(AnnotationExpr annotation) {
        return Set.of("Path", "Produces", "Consumes", "RequestMapping", "GetMapping", "PostMapping", "PutMapping", "PatchMapping", "DeleteMapping").contains(simple(annotation));
    }
    static List<String> mediaStrings(Expression expression) {
        if (expression == null || expression.isStringLiteralExpr()) return strings(expression);
        if (expression.isArrayInitializerExpr()) {
            List<String> result = new ArrayList<>();
            for (var element : expression.asArrayInitializerExpr().getValues()) {
                var values = mediaStrings(element); if (values == null) return null; result.addAll(values);
            }
            return result;
        }
        Set<String> owners = Set.of("jakarta.ws.rs.core.MediaType", "javax.ws.rs.core.MediaType", "org.springframework.http.MediaType");
        String name = expression.isFieldAccessExpr() ? expression.asFieldAccessExpr().getNameAsString() : expression.isNameExpr() ? expression.asNameExpr().getNameAsString() : "";
        String scope = expression.isFieldAccessExpr() ? expression.asFieldAccessExpr().getScope().toString() : "";
        var unit = expression.findCompilationUnit();
        boolean known = owners.contains(scope) || (unit.isPresent() && unit.get().getImports().stream().anyMatch(i ->
            (!i.isStatic() && ((scope.equals("MediaType") && owners.contains(i.getNameAsString())) || (i.isAsterisk() && owners.stream().anyMatch(o -> o.equals(i.getNameAsString() + "." + scope)))))
            || (i.isStatic() && scope.isEmpty() && owners.stream().anyMatch(o -> i.getNameAsString().equals(o + "." + name) || i.isAsterisk() && i.getNameAsString().equals(o)))));
        if (!known) return null;
        Map<String, String> types = Map.of("APPLICATION_JSON", "application/json", "APPLICATION_XML", "application/xml", "TEXT_XML", "text/xml", "TEXT_PLAIN", "text/plain", "TEXT_HTML", "text/html", "APPLICATION_OCTET_STREAM", "application/octet-stream", "MULTIPART_FORM_DATA", "multipart/form-data", "APPLICATION_FORM_URLENCODED", "application/x-www-form-urlencoded", "WILDCARD", "*/*", "ALL", "*/*");
        String value = types.get(name.replaceFirst("_VALUE$", ""));
        return value == null ? null : List.of(value);
    }
    static Expression consumes(List<AnnotationExpr> annotations) {
        for (var annotation : annotations) {
            if (simple(annotation).equals("Consumes")) return attributes(annotation).get("value");
            if (routing(annotation) && attributes(annotation).containsKey("consumes")) return attributes(annotation).get("consumes");
        }
        return null;
    }
    static void payloads(ClassOrInterfaceDeclaration cls, MethodDeclaration method, String file, List<Map<String, Object>> facts) {
        boolean jax = cls.getAnnotations().stream().anyMatch(a -> simple(a).equals("Path")) && method.getAnnotations().stream().anyMatch(a -> Set.of("POST", "PUT", "PATCH").contains(simple(a)));
        Expression media = consumes(method.getAnnotations()); if (media == null) media = consumes(cls.getAnnotations());
        var types = media == null ? List.<String>of() : mediaStrings(media);
        Boolean json = types == null ? null : types.isEmpty() || types.stream().anyMatch(t -> t.equals("*/*") || t.equals("application/json") || t.contains("+json"));
        Set<String> nonBodies = Set.of("PathParam", "QueryParam", "HeaderParam", "CookieParam", "MatrixParam", "FormParam", "BeanParam", "Context", "Suspended", "RestPath", "RestQuery", "RestHeader", "RestCookie", "RestForm", "MultipartForm", "RequestParam", "PathVariable", "ModelAttribute", "RequestHeader", "RequestPart");
        Set<String> simpleTypes = Set.of("String", "byte[]", "int", "long", "boolean", "double", "float", "Integer", "Long", "Boolean", "Double", "Float", "short", "Short", "char", "Character", "UUID", "LocalDate", "LocalDateTime", "ZonedDateTime", "Date", "InputStream", "Reader", "File", "Path", "ByteBuffer");
        for (var parameter : method.getParameters()) {
            boolean explicit = parameter.getAnnotations().stream().anyMatch(a -> Set.of("RequestBody", "RestBody").contains(simple(a)));
            if (!explicit && (!jax || parameter.getAnnotations().stream().anyMatch(a -> nonBodies.contains(simple(a))))) continue;
            String kind = parameter.getType().asString(); String simpleType = kind.substring(kind.lastIndexOf('.') + 1);
            if (simpleTypes.contains(simpleType)) continue;
            boolean valid = parameter.getAnnotations().stream().anyMatch(a -> Set.of("Valid", "Validated").contains(simple(a))) || parameter.getType().getAnnotations().stream().anyMatch(a -> Set.of("Valid", "Validated").contains(simple(a)));
            Map<String, Object> fact = new LinkedHashMap<>();
            fact.put("file", file); fact.put("line", line(parameter)); fact.put("parameter", parameter.getNameAsString()); fact.put("type", kind); fact.put("validated", valid); fact.put("json", json);
            facts.add(fact);
        }
    }
    static void request(List<Map<String, Object>> facts, String file, Node node, String kind,
                        String type, Boolean present, List<String> media) {
        Map<String, Object> fact = new LinkedHashMap<>();
        var identity = node instanceof MethodCallExpr call ? call.getName() : ((MethodDeclaration) node).getName();
        fact.put("file", file); fact.put("first", node instanceof MethodCallExpr ? identity.getBegin().orElseThrow().line : line(node)); fact.put("column", identity.getBegin().orElseThrow().column);
        fact.put("last", node.getEnd().map(p -> p.line).orElse(line(node)));
        fact.put("kind", kind); fact.put("type", type); fact.put("present", present); fact.put("media", media);
        facts.add(fact);
    }
    static void clientRequest(MethodDeclaration method, String file, List<Map<String, Object>> facts) {
        var parent = method.getParentNode().orElse(null);
        if (!(parent instanceof ClassOrInterfaceDeclaration cls) || !cls.isInterface()) return;
        boolean spring = cls.getAnnotations().stream().anyMatch(a -> simple(a).equals("FeignClient"));
        boolean jax = cls.getAnnotations().stream().anyMatch(a -> simple(a).equals("RegisterRestClient"));
        if (!spring && !jax) return;
        Set<String> bound = Set.of("RequestParam", "PathVariable", "RequestHeader", "CookieValue", "RequestPart", "SpringQueryMap", "QueryMap", "ModelAttribute", "PathParam", "QueryParam", "HeaderParam", "CookieParam", "MatrixParam", "FormParam", "BeanParam", "Context", "Suspended", "RestPath", "RestQuery", "RestHeader", "RestCookie", "RestForm", "MultipartForm");
        List<Parameter> bodies = new ArrayList<>();
        Set<String> serializers = Set.of("RegisterProvider", "RegisterProviders", "JsonView", "CustomSerialization", "CustomDeserialization");
        boolean uncertain = cls.getAnnotations().stream().anyMatch(a -> serializers.contains(simple(a)) || simple(a).equals("FeignClient") && attributes(a).containsKey("configuration"))
            || method.getAnnotations().stream().anyMatch(a -> serializers.contains(simple(a)))
            || cls.getMethods().stream().anyMatch(m -> m.getAnnotations().stream().anyMatch(a -> simple(a).equals("ClientObjectMapper")));
        boolean dynamicMedia = cls.getAnnotations().stream().anyMatch(a -> Set.of("ClientHeaderParam", "Headers").contains(simple(a))) || method.getAnnotations().stream().anyMatch(a -> Set.of("ClientHeaderParam", "Headers").contains(simple(a)));
        for (var parameter : method.getParameters()) {
            if (parameter.getAnnotations().stream().anyMatch(a -> Set.of("RequestHeader", "HeaderParam", "RestHeader").contains(simple(a)))) dynamicMedia = true;
            if (parameter.getAnnotations().stream().anyMatch(a -> Set.of("RequestPart", "FormParam", "RestForm", "MultipartForm").contains(simple(a)))) uncertain = true;
            if (parameter.getAnnotations().stream().anyMatch(a -> bound.contains(simple(a)))) continue;
            if (parameter.getAnnotations().stream().anyMatch(a -> !Set.of("RequestBody", "RestBody", "Valid", "Validated", "Nullable", "NotNull").contains(simple(a)))) uncertain = true;
            bodies.add(parameter);
        }
        Expression media = consumes(method.getAnnotations()); if (media == null) media = consumes(cls.getAnnotations());
        request(facts, file, method, "declaration", bodies.size() == 1 ? type(bodies.get(0).getType()) : null,
            uncertain || bodies.size() > 1 ? null : !bodies.isEmpty(), media == null || dynamicMedia ? null : mediaStrings(media));
    }
    static void message(List<Map<String, Object>> facts, String file, Node node,
                        String framework, String role, List<String> names, List<String> limits) {
        Map<String, Object> fact = new LinkedHashMap<>();
        fact.put("file", file); fact.put("line", line(node)); fact.put("framework", framework);
        fact.put("role", role); fact.put("names", names); fact.put("limits", limits);
        facts.add(fact);
    }
    static String fieldType(VariableDeclarator variable) {
        return variable.getType().isClassOrInterfaceType() ? variable.getType().asClassOrInterfaceType().getNameAsString() : "";
    }
    static void messaging(CompilationUnit unit, String file, List<Map<String, Object>> facts) {
        for (AnnotationExpr annotation : unit.findAll(AnnotationExpr.class)) {
            String name = simple(annotation);
            var attrs = attributes(annotation);
            if (name.equals("KafkaListener")) {
                List<String> limits = new ArrayList<>();
                for (String key : List.of("containerFactory", "properties", "topicPattern", "topicPartitions"))
                    if (attrs.containsKey(key)) limits.add("KafkaListener " + key + " is not modeled");
                message(facts, file, annotation, "spring", "consumer", attrs.containsKey("topics") ? strings(attrs.get("topics")) : null, limits);
            } else if (Set.of("Incoming", "Outgoing").contains(name)) {
                message(facts, file, annotation, "quarkus", name.equals("Incoming") ? "consumer" : "producer", attrs.containsKey("value") ? strings(attrs.get("value")) : null, List.of());
            } else if (name.equals("Channel")) {
                Node parent = annotation.getParentNode().orElse(null);
                boolean emitter = parent instanceof FieldDeclaration && ((FieldDeclaration) parent).getVariables().stream().allMatch(v -> Set.of("Emitter", "MutinyEmitter").contains(fieldType(v)));
                message(facts, file, annotation, "quarkus", "producer", attrs.containsKey("value") ? strings(attrs.get("value")) : null, emitter ? List.of() : List.of("Only field-injected Emitter channels are modeled"));
            } else if (Set.of("RabbitListener", "JmsListener", "KafkaListeners").contains(name)) {
                message(facts, file, annotation, "unsupported", "consumer", null, List.of(name + " binding is unsupported"));
            }
        }
        for (FieldDeclaration field : unit.findAll(FieldDeclaration.class)) for (VariableDeclarator variable : field.getVariables()) {
            String kind = fieldType(variable);
            if (Set.of("RabbitTemplate", "JmsTemplate", "RoutingKafkaTemplate").contains(kind)
                || (Set.of("Emitter", "MutinyEmitter").contains(kind) && field.getAnnotations().stream().noneMatch(a -> simple(a).equals("Channel"))))
                message(facts, file, field, "unsupported", "producer", null, List.of(kind + " binding is unsupported"));
        }
        for (VariableDeclarator variable : unit.findAll(VariableDeclarator.class))
            if (fieldType(variable).equals("KafkaTemplate") && variable.findAncestor(FieldDeclaration.class).isEmpty())
                message(facts, file, variable, "spring-custom", "producer", null, List.of("Local KafkaTemplate binding is unsupported"));
        for (Parameter parameter : unit.findAll(Parameter.class))
            if (parameter.getType().isClassOrInterfaceType() && parameter.getType().asClassOrInterfaceType().getNameAsString().equals("KafkaTemplate"))
                message(facts, file, parameter, "spring-custom", "producer", null, List.of("Parameter/constructor KafkaTemplate binding is unsupported"));
        for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
            if (!Set.of("send", "sendDefault").contains(call.getNameAsString()) || call.getScope().isEmpty()) continue;
            var scope = call.getScope().get();
            String receiver = scope.isNameExpr() ? scope.asNameExpr().getNameAsString() : scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr() ? scope.asFieldAccessExpr().getNameAsString() : null;
            if (receiver == null) continue;
            var cls = call.findAncestor(ClassOrInterfaceDeclaration.class);
            if (cls.isEmpty()) continue;
            var fields = cls.get().getFields().stream().flatMap(f -> f.getVariables().stream()).filter(v -> v.getNameAsString().equals(receiver) && fieldType(v).equals("KafkaTemplate")).toList();
            if (fields.size() != 1) continue;
            List<String> limits = new ArrayList<>();
            Optional<CallableDeclaration<?>> method = call.findAncestor(CallableDeclaration.class).map(c -> (CallableDeclaration<?>) c);
            if (scope.isNameExpr() && method.isPresent() &&
                (method.get().getParameters().stream().anyMatch(p -> p.getNameAsString().equals(receiver)) || method.get().findAll(VariableDeclarator.class).stream().anyMatch(v -> v.getNameAsString().equals(receiver))))
                limits.add("KafkaTemplate receiver is shadowed; binding is unknown");
            if (fields.get(0).getInitializer().isPresent()) limits.add("Custom KafkaTemplate initialization is unsupported");
            var field = fields.get(0).findAncestor(FieldDeclaration.class).get();
            if (field.getAnnotations().stream().anyMatch(a -> Set.of("Qualifier", "Resource").contains(simple(a)))) limits.add("Qualified KafkaTemplate bean binding is unsupported");
            List<String> topics = call.getNameAsString().equals("sendDefault") ? List.of("@default") : call.getArguments().isEmpty() ? null : strings(call.getArgument(0));
            message(facts, file, call, "spring", "producer", topics, limits);
        }
        // Custom factories may override Boot's configured broker even in another source file.
        boolean custom = unit.findAll(com.github.javaparser.ast.type.ClassOrInterfaceType.class).stream().anyMatch(t -> Set.of("ProducerFactory", "ConsumerFactory", "KafkaListenerContainerFactory", "ConcurrentKafkaListenerContainerFactory", "DefaultKafkaProducerFactory", "DefaultKafkaConsumerFactory", "RoutingKafkaTemplate").contains(t.getNameAsString()))
            || unit.findAll(ObjectCreationExpr.class).stream().anyMatch(e -> e.getType().getNameAsString().equals("KafkaTemplate"))
            || unit.findAll(MethodCallExpr.class).stream().anyMatch(c -> c.getNameAsString().equals("setDefaultTopic"))
            || unit.findAll(MethodDeclaration.class).stream().anyMatch(m -> m.getType().isClassOrInterfaceType() && m.getType().asClassOrInterfaceType().getNameAsString().equals("KafkaTemplate"))
            || unit.findAll(ClassOrInterfaceDeclaration.class).stream().anyMatch(c -> c.getExtendedTypes().stream().anyMatch(t -> t.getNameAsString().equals("KafkaTemplate")));
        if (custom) message(facts, file, unit, "spring-custom", "producer", null, List.of("Custom Kafka factories/templates require bean-to-broker resolution"));
    }
    public static void main(String[] args) throws Exception {
        Path root = Path.of(args[0]).toRealPath();
        CombinedTypeSolver solver = new CombinedTypeSolver(new ReflectionTypeSolver(true));
        // Source solvers are restricted to this one service to avoid cross-service class collisions.
        try (var paths = Files.walk(root)) {
            paths.filter(p -> p.endsWith(Path.of("src/main/java")) && !ignored(root.relativize(p)))
                .forEach(p -> solver.add(new JavaParserTypeSolver(p)));
        }
        var config = new ParserConfiguration().setLanguageLevel(ParserConfiguration.LanguageLevel.JAVA_17)
            .setSymbolResolver(new JavaSymbolSolver(solver));
        JavaParser parser = new JavaParser(config);
        List<Map<String, Object>> records = new ArrayList<>();
        List<Map<String, Object>> responses = new ArrayList<>();
        List<Map<String, Object>> controllers = new ArrayList<>();
        List<Map<String, Object>> endpoints = new ArrayList<>();
        List<Map<String, Object>> loops = new ArrayList<>();
        List<Map<String, Object>> messages = new ArrayList<>();
        List<Map<String, Object>> payloads = new ArrayList<>();
        List<Map<String, Object>> requests = new ArrayList<>();
        List<Map<String, Object>> httpCalls = new ArrayList<>();
        List<Map<String, Object>> clients = new ArrayList<>();
        List<Map<String, Object>> coverage = new ArrayList<>();
        try (var paths = Files.walk(root)) {
            for (Path path : paths.filter(p -> p.toString().endsWith(".java") && !ignored(root.relativize(p))).sorted().toList()) {
                String file = root.relativize(path).toString().replace('\\', '/');
                var result = parser.parse(path);
                if (!result.isSuccessful() || result.getResult().isEmpty()) {
                    records.add(Map.of("file", file, "line", 1, "problem", "JavaParser could not parse source"));
                    continue;
                }
                CompilationUnit unit = result.getResult().get();
                messaging(unit, file, messages);
                for (ClassOrInterfaceDeclaration cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
                    if (cls.isInterface() || cls.getAnnotations().stream().noneMatch(a -> Set.of("RestController", "Controller", "Path").contains(simple(a)))) continue;
                    List<String> fields = new ArrayList<>();
                    for (var field : cls.getFields()) if (!field.isStatic()) for (var variable : field.getVariables()) fields.add(variable.getType().asString());
                    controllers.add(Map.of("file", file, "line", line(cls), "name", cls.getNameAsString(), "fields", fields));
                    var prefixes = paths(cls.getAnnotations());
                    for (var method : cls.getMethods()) {
                        if (method.getAnnotations().stream().noneMatch(a -> Set.of("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "RequestMapping", "GetMapping", "PostMapping", "PutMapping", "PatchMapping", "DeleteMapping").contains(simple(a)))) continue;
                        payloads(cls, method, file, payloads);
                        boolean api = cls.getAnnotations().stream().anyMatch(a -> Set.of("RestController", "Path", "ResponseBody").contains(simple(a))) || method.getAnnotations().stream().anyMatch(a -> simple(a).equals("ResponseBody")) || method.getType().getAnnotations().stream().anyMatch(a -> simple(a).equals("ResponseBody"));
                        if (!api) continue;
                        var suffixes = paths(method.getAnnotations());
                        List<String> routes = new ArrayList<>();
                        if (prefixes != null && suffixes != null) for (String prefix : prefixes) for (String suffix : suffixes) routes.add("/" + (prefix.replaceAll("^/|/$", "") + "/" + suffix.replaceAll("^/|/$", "")).replaceAll("^/|/$", ""));
                        endpoints.add(Map.of("file", file, "line", line(method), "paths", routes, "versioned", versioned(cls.getAnnotations()) || versioned(method.getAnnotations()), "uncertain", uncertain(cls.getAnnotations()) || uncertain(method.getAnnotations())));
                    }
                }
                for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
                    Node ancestor = call.getParentNode().orElse(null);
                    while (ancestor != null && !(ancestor instanceof MethodDeclaration) && !(ancestor instanceof LambdaExpr)) {
                        if (ancestor instanceof ForStmt || ancestor instanceof ForEachStmt || ancestor instanceof WhileStmt || ancestor instanceof DoStmt) {
                            var position = call.getName().getBegin().orElseThrow();
                            loops.add(Map.of("file", file, "line", position.line, "column", position.column, "name", call.getNameAsString()));
                            break;
                        }
                        ancestor = ancestor.getParentNode().orElse(null);
                    }
                }
                for (var imported : unit.getImports()) {
                    String name = imported.getNameAsString();
                    if (Set.of("io.micronaut", "io.helidon", "io.javalin", "org.eclipse.vertx", "java.net.http", "okhttp3", "org.apache.http", "org.apache.hc", "jakarta.ws.rs.client", "javax.ws.rs.client", "org.springframework.web.service.annotation", "org.springframework.web.servlet.function", "org.springframework.web.reactive.function.server").stream().anyMatch(prefix -> name.equals(prefix) || name.startsWith(prefix + ".")))
                        coverage.add(Map.of("file", file, "line", line(imported), "detail", "Source uses an HTTP framework/client API outside supported Spring/Quarkus extraction; calls or endpoints may be omitted."));
                }
                for (var cls : unit.findAll(ClassOrInterfaceDeclaration.class)) {
                    if (!cls.getAnnotations().stream().anyMatch(a -> Set.of("FeignClient", "RegisterRestClient").contains(simple(a)))) continue;
                    if (!cls.isInterface()) { coverage.add(Map.of("file", file, "line", line(cls), "detail", "Recognized client annotation is not on an interface; client operations are not extracted.")); continue; }
                    if (!cls.getExtendedTypes().isEmpty()) coverage.add(Map.of("file", file, "line", line(cls), "detail", "Inherited client methods are not extracted; only directly declared operations are checked."));
                    List<Map<String, Object>> methods = new ArrayList<>();
                    for (var method : cls.getMethods()) {
                        if (method.getBody().isPresent()) continue;
                        methods.add(Map.of("first", line(method), "last", method.getEnd().orElseThrow().line, "column", method.getName().getBegin().orElseThrow().column, "name", method.getNameAsString(), "annotations", annotationFacts(method.getAnnotations()), "parameters", String.join(", ", method.getParameters().stream().map(p -> p.toString()).toList()), "return_type", method.getType().asString()));
                    }
                    clients.add(Map.of("file", file, "line", line(cls), "annotations", annotationFacts(cls.getAnnotations()), "methods", methods));
                }
                for (MethodDeclaration method : unit.findAll(MethodDeclaration.class)) {
                    if (method.getAnnotations().isEmpty()) continue;
                    clientRequest(method, file, requests);
                    var response = method.getType();
                    if (response.isClassOrInterfaceType()) {
                        var wrapper = response.asClassOrInterfaceType();
                        if (wrapper.getNameAsString().equals("ResponseEntity") && wrapper.getTypeArguments().isPresent() && wrapper.getTypeArguments().get().size() == 1) response = wrapper.getTypeArguments().get().get(0);
                    }
                    responses.add(Map.of("file", file, "first", line(method), "last", method.getEnd().map(p -> p.line).orElse(line(method)), "type", type(response), "kind", "declaration", "column", method.getName().getBegin().orElseThrow().column));
                }
                for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
                    String name = call.getNameAsString();
                    if (!Set.of("getForObject", "getForEntity", "postForObject", "postForEntity", "put", "delete", "headForHeaders", "optionsForAllow", "exchange", "execute", "patchForObject", "retrieve", "bodyToMono", "bodyToFlux").contains(name)) continue;
                    String receiver = httpReceiver(call);
                    var position = call.getName().getBegin().orElseThrow();
                    httpCalls.add(Map.of("file", file, "line", position.line, "column", position.column, "name", name, "receiver", receiver, "arguments", call.getArguments().stream().map(HTTP_ARGUMENT_PRINTER::print).toList()));
                    if (!receiver.equals("supported")) continue;
                    if (Set.of("postForObject", "postForEntity", "put").contains(name) && call.getArguments().size() > 1) {
                        var body = call.getArgument(1);
                        String bodyType = null;
                        try { if (!body.isNullLiteralExpr()) bodyType = body.calculateResolvedType().describe(); }
                        catch (RuntimeException unresolved) { }
                        request(requests, file, call, "call", bodyType, !body.isNullLiteralExpr(), null);
                    }
                    int argument = Set.of("getForObject", "getForEntity").contains(name) ? 1 : Set.of("postForObject", "postForEntity").contains(name) ? 2 : -1;
                    if (argument < 0 || call.getArguments().size() <= argument || !call.getArgument(argument).isClassExpr()) continue;
                    responses.add(Map.of("file", file, "first", position.line, "last", call.getEnd().map(p -> p.line).orElse(line(call)), "type", type(call.getArgument(argument).asClassExpr().getType()), "kind", "call", "column", position.column));
                }
                String packageName = unit.getPackageDeclaration().map(p -> p.getNameAsString()).orElse("");
                for (TypeDeclaration<?> declaration : unit.getTypes()) {
                    if (declaration.isClassOrInterfaceDeclaration() && declaration.asClassOrInterfaceDeclaration().isInterface()) continue;
                    if (!declaration.isClassOrInterfaceDeclaration() && !declaration.isRecordDeclaration()) continue;
                    List<Map<String, Object>> fields = new ArrayList<>();
                    List<String> limits = new ArrayList<>();
                    if (!declaration.getAnnotations().isEmpty()) limits.add("Class annotations/serialization policy are not modeled");
                    if (declaration.isClassOrInterfaceDeclaration()) {
                        var cls = declaration.asClassOrInterfaceDeclaration();
                        if (!cls.getExtendedTypes().isEmpty() || !cls.getTypeParameters().isEmpty()) limits.add("Inheritance/generic DTO declarations are unsupported");
                        for (FieldDeclaration field : cls.getFields()) {
                            if (field.isStatic()) continue;
                            if (!field.isPublic() || field.isTransient() || !field.getAnnotations().isEmpty()) {
                                limits.add("Only public unannotated non-transient DTO fields are supported");
                                continue;
                            }
                            for (VariableDeclarator variable : field.getVariables()) {
                                fields.add(Map.of("name", variable.getNameAsString(), "type", type(variable.getType()), "line", line(variable)));
                            }
                        }
                        if (!cls.getMethods().isEmpty()) limits.add("DTO accessors/custom serialization methods are not modeled");
                    } else {
                        var rec = declaration.asRecordDeclaration();
                        if (!rec.getTypeParameters().isEmpty() || !rec.getMethods().isEmpty()) limits.add("Generic/customized records are unsupported");
                        for (Parameter field : rec.getParameters()) {
                            if (!field.getAnnotations().isEmpty()) limits.add("Annotated record fields are unsupported");
                            fields.add(Map.of("name", field.getNameAsString(), "type", type(field.getType()), "line", line(field)));
                        }
                    }
                    records.add(Map.of("file", file, "line", line(declaration), "name", packageName.isEmpty() ? declaration.getNameAsString() : packageName + "." + declaration.getNameAsString(), "fields", fields, "limits", limits));
                }
            }
        }
        System.out.print(new GsonBuilder().serializeNulls().create().toJson(Map.ofEntries(Map.entry("dtos", records), Map.entry("responses", responses), Map.entry("controllers", controllers), Map.entry("endpoints", endpoints), Map.entry("loops", loops), Map.entry("messages", messages), Map.entry("payloads", payloads), Map.entry("requests", requests), Map.entry("http_calls", httpCalls), Map.entry("clients", clients), Map.entry("coverage", coverage))));
    }
}
