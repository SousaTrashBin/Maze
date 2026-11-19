package maze.facts;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.CallableDeclaration;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import com.github.javaparser.ast.stmt.BlockStmt;
import com.github.javaparser.ast.stmt.ForEachStmt;
import com.github.javaparser.ast.stmt.ForStmt;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/** Resolves Spring HTTP receiver ancestry without treating unknown parents as unrelated. */
final class HttpReceiverResolver {
  private static final Set<String> SPRING_HTTP_TYPES =
      Set.of(
          "org.springframework.web.client.RestTemplate",
          "org.springframework.web.client.RestOperations");
  private static final Set<String> SPRING_HTTP_SIMPLE_TYPES =
      Set.of("RestTemplate", "RestOperations");
  // Names an HTTP client library type plausibly has (OAuth2RestTemplate, KeycloakRestTemplate, ...).
  private static final java.util.regex.Pattern HTTP_CLIENT_NAME = java.util.regex.Pattern.compile(
      "RestTemplate|RestOperations|WebClient|RestClient|HttpClient|HttpExchange|Feign");

  private HttpReceiverResolver() {}

  static FactDocument.HttpReceiverKind httpReceiver(MethodCallExpr call) {
    if (call.getScope().isEmpty()) {
      // An unscoped call is a method of the enclosing (possibly anonymous) class: put(...) in a
      // double-brace map, delete(...) in a Panache repository. Only an HTTP client subclass's own
      // methods could be HTTP calls.
      var anonymous = AstValues.ancestor(call, com.github.javaparser.ast.expr.ObjectCreationExpr.class)
          .filter(o -> o.getAnonymousClassBody().isPresent());
      List<String> parents = new java.util.ArrayList<>();
      if (anonymous.isPresent()) parents.add(anonymous.get().getType().asString());
      else AstValues.ancestor(call, ClassOrInterfaceDeclaration.class).ifPresent(cls -> {
        cls.getExtendedTypes().forEach(t -> parents.add(t.asString()));
        cls.getImplementedTypes().forEach(t -> parents.add(t.asString()));
      });
      return parents.stream().anyMatch(t -> HTTP_CLIENT_NAME.matcher(t).find())
          ? FactDocument.HttpReceiverKind.UNKNOWN : FactDocument.HttpReceiverKind.OTHER;
    }
    Expression scope = call.getScope().get();
    try {
      FactDocument.HttpReceiverKind kind =
          resolvedHttpType(scope.calculateResolvedType(), new HashSet<>());
      if (kind != FactDocument.HttpReceiverKind.UNKNOWN) return kind;
    } catch (RuntimeException unresolved) {
      /* Source-only declarations may lack dependency jars. */
    }
    if (scope.isMethodCallExpr()) {
      // A getter declared in source names its return type even when that type's jar is absent.
      try {
        var getter = scope.asMethodCallExpr().resolve().toAst().orElse(null);
        if (getter instanceof com.github.javaparser.ast.body.MethodDeclaration method)
          return httpType(method.getType(), new HashSet<>());
      } catch (RuntimeException unresolved) {
        /* Library or generated getters stay unknown. */
      }
      return FactDocument.HttpReceiverKind.UNKNOWN;
    }
    Node declaration = null;
    try {
      if (scope.isNameExpr()) declaration = scope.asNameExpr().resolve().toAst().orElse(null);
      else if (scope.isFieldAccessExpr())
        declaration = scope.asFieldAccessExpr().resolve().toAst().orElse(null);
    } catch (RuntimeException unresolved) {
    }
    if (declaration == null) {
      String receiver =
          scope.isNameExpr()
              ? scope.asNameExpr().getNameAsString()
              : scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr()
                  ? scope.asFieldAccessExpr().getNameAsString()
                  : null;
      if (receiver != null) {
        Optional<CallableDeclaration<?>> callable = AstValues.enclosingCallable(call);
        if (scope.isNameExpr() && callable.isPresent()) {
          for (var parameter : callable.get().getParameters())
            if (parameter.getNameAsString().equals(receiver)) declaration = parameter;
          // Only preceding locals whose lexical scope contains this call may shadow a field.
          for (var variable : callable.get().findAll(VariableDeclarator.class)) {
            if (!variable.getNameAsString().equals(receiver)
                || AstValues.ancestor(variable, FieldDeclaration.class).isPresent()
                || variable.getBegin().isEmpty()
                || call.getBegin().isEmpty()
                || variable.getBegin().get().isAfter(call.getBegin().get())) continue;
            Node lexical = variable.getParentNode().orElse(null);
            while (lexical != null
                && !(lexical instanceof BlockStmt)
                && !(lexical instanceof ForStmt)
                && !(lexical instanceof ForEachStmt))
              lexical = lexical.getParentNode().orElse(null);
            boolean visible = false;
            for (Node node = call; node != null; node = node.getParentNode().orElse(null))
              if (node == lexical) visible = true;
            if (visible) declaration = variable;
          }
        }
        if (declaration == null) {
          var cls = AstValues.ancestor(call, ClassOrInterfaceDeclaration.class);
          if (cls.isPresent())
            for (var field : cls.get().getFields())
              for (var variable : field.getVariables())
                if (variable.getNameAsString().equals(receiver)) declaration = variable;
        }
      }
    }
    if (declaration instanceof VariableDeclarationExpr local && local.getVariables().size() == 1)
      declaration = local.getVariable(0);
    var declaredType =
        declaration instanceof VariableDeclarator variable
            ? variable.getType()
            : declaration instanceof Parameter parameter
                ? parameter.getType()
                : declaration instanceof FieldDeclaration field ? field.getElementType() : null;
    if (declaredType == null || declaredType.isVarType())
      return FactDocument.HttpReceiverKind.UNKNOWN;
    return httpType(declaredType, new HashSet<>());
  }

  private static FactDocument.HttpReceiverKind httpType(
      com.github.javaparser.ast.type.Type declaredType, Set<String> visited) {
    String spelling = declaredType.asString();
    try {
      return resolvedHttpType(declaredType.resolve(), visited);
    } catch (RuntimeException unresolved) {
      /* Unresolved dependencies cannot establish non-HTTP ancestry. */
    }
    if (SPRING_HTTP_TYPES.contains(spelling)) return FactDocument.HttpReceiverKind.SUPPORTED;
    if (jdkCollection(declaredType)) return FactDocument.HttpReceiverKind.OTHER;
    if (!SPRING_HTTP_SIMPLE_TYPES.contains(spelling)) {
      // Name rule (2026-11-19): an explicitly imported library type MAZE cannot load (jjwt Claims,
      // Guava Cache, Mongo DBObject, Spring ModelMap) is not an HTTP client unless its name says so.
      // This narrows the older "unresolved ancestry proves nothing" rule to unrecognizable names.
      String raw = declaredType.isClassOrInterfaceType()
          ? declaredType.asClassOrInterfaceType().getNameAsString() : spelling;
      boolean imported = declaredType.findCompilationUnit().map(u -> u.getImports().stream()
          .anyMatch(i -> !i.isStatic() && !i.isAsterisk() && i.getName().getIdentifier().equals(raw)))
          .orElse(false);
      return imported && !HTTP_CLIENT_NAME.matcher(spelling).find()
          ? FactDocument.HttpReceiverKind.OTHER : FactDocument.HttpReceiverKind.UNKNOWN;
    }
    var unit = declaredType.findCompilationUnit().orElseThrow();
    var imports = unit.getImports();
    if (imports.stream()
        .anyMatch(
            i ->
                !i.isAsterisk()
                    && !i.isStatic()
                    && i.getNameAsString().equals("org.springframework.web.client." + spelling)))
      return FactDocument.HttpReceiverKind.SUPPORTED;
    if (imports.stream()
        .anyMatch(i -> !i.isAsterisk() && i.getName().getIdentifier().equals(spelling)))
      return FactDocument.HttpReceiverKind.UNKNOWN;
    // A sole Spring wildcard is affirmative provenance; competing wildcard packages are ambiguous.
    if (imports.stream()
            .anyMatch(
                i ->
                    !i.isStatic()
                        && i.isAsterisk()
                        && i.getNameAsString().equals("org.springframework.web.client"))
        && imports.stream()
            .noneMatch(
                i ->
                    !i.isStatic()
                        && i.isAsterisk()
                        && !i.getNameAsString().equals("org.springframework.web.client")))
      return FactDocument.HttpReceiverKind.SUPPORTED;
    return FactDocument.HttpReceiverKind.UNKNOWN;
  }

  /**
   * A java.util type whose type arguments failed to resolve (Map<String, Cookie> without the
   * servlet jar) is still no HTTP client: its raw type alone decides.
   */
  private static boolean jdkCollection(com.github.javaparser.ast.type.Type declaredType) {
    if (!declaredType.isClassOrInterfaceType()) return false;
    var type = declaredType.asClassOrInterfaceType();
    if (type.getScope().isPresent()) return type.getScope().get().asString().equals("java.util");
    String raw = type.getNameAsString();
    var unit = declaredType.findCompilationUnit();
    if (unit.isEmpty()) return false;
    var imports = unit.get().getImports();
    if (imports.stream()
        .anyMatch(i -> !i.isStatic() && !i.isAsterisk() && i.getName().getIdentifier().equals(raw)))
      return imports.stream()
          .anyMatch(i -> !i.isStatic() && !i.isAsterisk() && i.getNameAsString().equals("java.util." + raw));
    // Like the Spring rule: a sole java.util wildcard is provenance; competing wildcards are ambiguous.
    var wildcards = imports.stream().filter(i -> !i.isStatic() && i.isAsterisk()).toList();
    return wildcards.size() == 1 && wildcards.get(0).getNameAsString().equals("java.util");
  }

  private static FactDocument.HttpReceiverKind resolvedHttpType(
      com.github.javaparser.resolution.types.ResolvedType resolved, Set<String> visited) {
    if (resolved.isTypeVariable() || resolved.isWildcard() || resolved.isArray())
      return FactDocument.HttpReceiverKind.UNKNOWN;
    if (!resolved.isReferenceType()) return FactDocument.HttpReceiverKind.OTHER;
    var reference = resolved.asReferenceType();
    String name = reference.getQualifiedName();
    if (SPRING_HTTP_TYPES.contains(name)) return FactDocument.HttpReceiverKind.SUPPORTED;
    if (!visited.add(name)) return FactDocument.HttpReceiverKind.UNKNOWN;
    var declaration = reference.getTypeDeclaration();
    if (declaration.isEmpty()) return FactDocument.HttpReceiverKind.UNKNOWN;
    var ast = declaration.get().toAst();
    boolean uncertain = false;
    if (ast.isPresent() && ast.get() instanceof ClassOrInterfaceDeclaration cls) {
      // Source-only parents retain bounded import-aware fallback and declaration ownership.
      for (var parent : cls.getExtendedTypes()) {
        FactDocument.HttpReceiverKind kind = httpType(parent, new HashSet<>(visited));
        if (kind == FactDocument.HttpReceiverKind.SUPPORTED) return kind;
        uncertain |= kind == FactDocument.HttpReceiverKind.UNKNOWN;
      }
      for (var parent : cls.getImplementedTypes()) {
        FactDocument.HttpReceiverKind kind = httpType(parent, new HashSet<>(visited));
        if (kind == FactDocument.HttpReceiverKind.SUPPORTED) return kind;
        uncertain |= kind == FactDocument.HttpReceiverKind.UNKNOWN;
      }
    } else {
      List<com.github.javaparser.resolution.types.ResolvedReferenceType> parents;
      try {
        parents = declaration.get().getAncestors(false);
      } catch (RuntimeException incomplete) {
        // Partial parents can prove support, but cannot prove an unrelated hierarchy.
        uncertain = true;
        try {
          parents = declaration.get().getAncestors(true);
        } catch (RuntimeException unresolved) {
          return FactDocument.HttpReceiverKind.UNKNOWN;
        }
      }
      for (var parent : parents) {
        FactDocument.HttpReceiverKind kind;
        try {
          kind = resolvedHttpType(parent, new HashSet<>(visited));
        } catch (RuntimeException unresolved) {
          kind = FactDocument.HttpReceiverKind.UNKNOWN;
        }
        if (kind == FactDocument.HttpReceiverKind.SUPPORTED) return kind;
        uncertain |= kind == FactDocument.HttpReceiverKind.UNKNOWN;
      }
    }
    return uncertain ? FactDocument.HttpReceiverKind.UNKNOWN : FactDocument.HttpReceiverKind.OTHER;
  }
}
