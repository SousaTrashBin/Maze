package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.NameExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** HTTP Service declarations become consumer evidence at their proxy registration site. */
final class HttpServiceInterfaceExtractor {
  private static final String ANNOTATIONS = "org.springframework.web.service.annotation.";
  private static final String IMPORT = "org.springframework.web.service.registry.ImportHttpServices";
  private static final String FACTORY = "org.springframework.web.service.invoker.HttpServiceProxyFactory";
  private static final Map<String, String> VERBS = Map.of(
      "GetExchange", "GET", "PostExchange", "POST", "PutExchange", "PUT",
      "PatchExchange", "PATCH", "DeleteExchange", "DELETE");
  private static final Set<String> METHODS =
      Set.of("GET", "POST", "PUT", "PATCH", "DELETE");
  private static final Map<String, String> CLIENTS = Map.of(
      "org.springframework.web.client.support.RestClientAdapter", "org.springframework.web.client.RestClient",
      "org.springframework.web.reactive.function.client.support.WebClientAdapter",
          "org.springframework.web.reactive.function.client.WebClient",
      "org.springframework.web.client.support.RestTemplateAdapter", "org.springframework.web.client.RestTemplate");

  private HttpServiceInterfaceExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts) {
    for (ClassOrInterfaceDeclaration owner : unit.findAll(ClassOrInterfaceDeclaration.class)) {
      for (AnnotationExpr annotation : owner.getAnnotations()) {
        if (!AstValues.qualified(annotation).equals(IMPORT)) continue;
        var attributes = AstValues.attributes(annotation);
        if (attributes.containsKey("basePackages") || attributes.containsKey("basePackageClasses"))
          facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(annotation),
              "Spring HTTP Service package scanning is unresolved; only explicit class literals identify registered clients."));
        Expression value = attributes.get("value");
        Expression types = attributes.get("types");
        if (value != null && types != null && !value.equals(types)) continue;
        Expression classes = value != null ? value : types;
        if (classes == null) continue;
        String group = attributes.containsKey("group") ? literal(attributes.get("group")) : "default";
        var position = annotation.getName().getBegin().orElseThrow();
        List<Expression> interfaces = classes.isArrayInitializerExpr()
            ? classes.asArrayInitializerExpr().getValues() : List.of(classes);
        for (Expression type : interfaces)
          add(type, file, position.line, position.column, group == null ? "" : group, null, facts);
      }
    }
    for (MethodCallExpr create : unit.findAll(MethodCallExpr.class)) {
      if (!create.getNameAsString().equals("createClient") || create.getScope().isEmpty()) continue;
      Expression scope = create.getScope().get();
      var build = call(scope, "build", 0);
      var builder = build == null ? null
          : build.getScope().map(value -> call(value, "builderFor", 1)).orElse(null);
      var position = create.getName().getBegin().orElseThrow();
      if (builder != null && qualifiedScope(builder, FACTORY)
          && create.getArguments().size() == 1 && create.getArgument(0).isClassExpr()) {
        add(create.getArgument(0), file, position.line, position.column, null,
            adapterBase(builder.getArgument(0)), facts);
      } else if (factoryOrigin(scope)) {
        facts.coverage.add(new FactDocument.Coverage(file, position.line,
            "Spring HTTP Service proxy needs a class literal and a source-resolved factory chain."));
      }
    }
  }

  private static void add(Expression expression, String file, int line, int column,
      String group, String base, FactDocument facts) {
    ClassOrInterfaceDeclaration service = interfaceType(expression);
    if (service == null) {
      facts.coverage.add(new FactDocument.Coverage(file, line,
          "Spring HTTP Service registration has no source-resolved interface class literal."));
      return;
    }
    if (!service.getExtendedTypes().isEmpty())
      facts.coverage.add(new FactDocument.Coverage(file, line,
          "Inherited Spring HTTP Service mappings require hierarchy resolution; only direct declarations are compared."));
    var typeExchange = service.getAnnotations().stream().filter(HttpServiceInterfaceExtractor::exchange).toList();
    AnnotationExpr type = typeExchange.size() == 1 ? typeExchange.get(0) : null;
    for (MethodDeclaration method : service.getMethods()) {
      var exchanges = method.getAnnotations().stream().filter(HttpServiceInterfaceExtractor::exchange).toList();
      if (exchanges.isEmpty() || method.isStatic() || method.isPrivate()) continue;
      String verb = null;
      String route = null;
      if (typeExchange.size() <= 1 && exchanges.size() == 1) {
        var annotation = exchanges.get(0);
        verb = verb(annotation);
        if ("".equals(verb)) verb = verb(type);
        if (verb == null || !METHODS.contains(verb) || overrides(method, "org.springframework.http.HttpMethod"))
          verb = null;
        if (!overrides(method, "java.net.URI") && !overrides(method, "org.springframework.web.util.UriBuilderFactory"))
          route = route(type, annotation, !service.getExtendedTypes().isEmpty());
      }
      String name = service.getFullyQualifiedName().orElseThrow() + "." + method.getSignature();
      facts.httpCalls.add(new FactDocument.HttpCall(file, line, column, name,
          FactDocument.HttpReceiverKind.HTTP_SERVICE, List.of(), base, verb, List.of(), false,
          new FactDocument.HttpServiceRoute(group, route)));
    }
  }

  private static boolean exchange(AnnotationExpr annotation) {
    return AstValues.qualified(annotation).equals(ANNOTATIONS + AstValues.simple(annotation))
        && (AstValues.simple(annotation).equals("HttpExchange") || VERBS.containsKey(AstValues.simple(annotation)));
  }

  private static String verb(AnnotationExpr annotation) {
    if (annotation == null) return "";
    String verb = VERBS.get(AstValues.simple(annotation));
    return verb != null ? verb : literal(AstValues.attributes(annotation).get("method"));
  }

  private static String url(AnnotationExpr annotation) {
    if (annotation == null) return "";
    var attributes = AstValues.attributes(annotation);
    String value = literal(attributes.get("value"));
    String url = literal(attributes.get("url"));
    if (value == null || url == null || !value.isEmpty() && !url.isEmpty() && !value.equals(url)) return null;
    return url.isEmpty() ? value : url;
  }

  private static String route(AnnotationExpr type, AnnotationExpr method, boolean inherits) {
    // shortcut: only direct exchange declarations are modeled; inherited prefixes need hierarchy lookup.
    if (inherits && type == null) return null;
    String prefix = url(type);
    String path = url(method);
    if (prefix == null || path == null) return null;
    if (prefix.isEmpty()) return path;
    if (path.isEmpty()) return prefix;
    return prefix + (prefix.endsWith("/") || path.startsWith("/") ? "" : "/") + path;
  }

  private static String literal(Expression expression) {
    if (expression == null) return "";
    return expression.isStringLiteralExpr() ? expression.asStringLiteralExpr().asString() : null;
  }

  private static boolean overrides(MethodDeclaration method, String qualifiedType) {
    return method.getParameters().stream().filter(parameter -> !parameter.isVarArgs())
        .map(parameter -> parameter.getType())
        .anyMatch(type -> AstValues.type(type).equals(qualifiedType)
            || ProgrammaticRequestFacts.qualified(type.asString(), qualifiedType, type));
  }

  private static ClassOrInterfaceDeclaration interfaceType(Expression expression) {
    if (!expression.isClassExpr()) return null;
    try {
      var type = expression.asClassExpr().getType().resolve();
      if (!type.isReferenceType()) return null;
      Node declaration = type.asReferenceType().getTypeDeclaration().flatMap(t -> t.toAst()).orElse(null);
      return declaration instanceof ClassOrInterfaceDeclaration service && service.isInterface()
          && service.getFullyQualifiedName().isPresent() ? service : null;
    } catch (RuntimeException unresolved) {
      return null;
    }
  }

  private static String adapterBase(Expression expression) {
    MethodCallExpr create = call(expression, "create", 1);
    if (create == null) return null;
    for (var entry : CLIENTS.entrySet()) {
      if (qualifiedScope(create, entry.getKey())) return clientBase(create.getArgument(0), entry.getValue());
    }
    return null;
  }

  private static String clientBase(Expression expression, String client) {
    Expression source = localInitializer(expression);
    if (source == null) return null;
    if (source.isObjectCreationExpr()) {
      var creation = source.asObjectCreationExpr();
      return client.endsWith(".RestTemplate") && creation.getArguments().isEmpty()
          && creation.getAnonymousClassBody().isEmpty()
          && ProgrammaticRequestFacts.qualified(creation.getType().asString(), client, creation.getType()) ? "" : null;
    }
    if (!source.isMethodCallExpr() || client.endsWith(".RestTemplate")) return null;
    MethodCallExpr factory = source.asMethodCallExpr();
    if (factory.getNameAsString().equals("create") && factory.getArguments().size() <= 1
        && qualifiedScope(factory, client))
      return literal(factory.getArguments().isEmpty() ? null : factory.getArgument(0));
    if (!factory.getNameAsString().equals("build") || !factory.getArguments().isEmpty()
        || factory.getScope().isEmpty()) return null;
    Expression scope = factory.getScope().get();
    MethodCallExpr baseUrl = call(scope, "baseUrl", 1);
    MethodCallExpr builder = baseUrl == null ? call(scope, "builder", 0)
        : baseUrl.getScope().map(b -> call(b, "builder", 0)).orElse(null);
    if (builder == null || !qualifiedScope(builder, client)) return null;
    return literal(baseUrl == null ? null : baseUrl.getArgument(0));
  }

  private static boolean factoryOrigin(Expression expression) {
    Expression source = localInitializer(expression);
    while (source != null && source.isMethodCallExpr()) {
      MethodCallExpr call = source.asMethodCallExpr();
      if (Set.of("builder", "builderFor").contains(call.getNameAsString()) && qualifiedScope(call, FACTORY))
        return true;
      source = call.getScope().map(HttpServiceInterfaceExtractor::localInitializer).orElse(null);
    }
    if (!expression.isNameExpr()) return false;
    Node declared = localDeclaration(expression.asNameExpr());
    var type = declared instanceof VariableDeclarator variable ? variable.getType()
        : declared instanceof Parameter parameter ? parameter.getType() : null;
    return type != null && ProgrammaticRequestFacts.qualified(type.asString(), FACTORY, type);
  }

  private static boolean qualifiedScope(MethodCallExpr call, String expected) {
    return call.getScope().isPresent()
        && ProgrammaticRequestFacts.qualified(call.getScope().get().toString(), expected, call);
  }

  private static MethodCallExpr call(Expression expression, String name, int count) {
    Expression source = localInitializer(expression);
    if (source == null || !source.isMethodCallExpr()) return null;
    MethodCallExpr call = source.asMethodCallExpr();
    return call.getNameAsString().equals(name) && call.getArguments().size() == count ? call : null;
  }

  private static Expression localInitializer(Expression expression) {
    Expression source = expression;
    while (source.isEnclosedExpr()) source = source.asEnclosedExpr().getInner();
    if (!source.isNameExpr()) return source;
    try {
      var reference = source.asNameExpr();
      if (!(localDeclaration(reference) instanceof VariableDeclarator variable)) return null;
      var scope = AstValues.enclosingCallable(variable);
      if (scope.isEmpty() || !scope.equals(AstValues.enclosingCallable(reference))
          || variable.getBegin().orElseThrow().isAfter(reference.getBegin().orElseThrow())) return null;
      // shortcut: follow a single-use local initializer; other uses require escape and mutation analysis.
      long uses = scope.get().findAll(NameExpr.class).stream()
          .filter(use -> use.getNameAsString().equals(variable.getNameAsString())).count();
      return uses == 1 ? variable.getInitializer().orElse(null) : null;
    } catch (RuntimeException unresolved) {
      return null;
    }
  }

  private static Node localDeclaration(NameExpr reference) {
    try {
      Node declaration = reference.resolve().toAst().orElse(null);
      if (declaration instanceof VariableDeclarationExpr local && local.getVariables().size() == 1)
        return local.getVariable(0);
      return declaration;
    } catch (RuntimeException unresolved) {
      return null;
    }
  }
}
