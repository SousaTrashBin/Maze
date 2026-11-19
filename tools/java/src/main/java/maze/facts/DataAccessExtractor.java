package maze.facts;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.VariableDeclarator;
import com.github.javaparser.ast.expr.Expression;
import com.github.javaparser.ast.expr.MethodCallExpr;
import com.github.javaparser.ast.expr.VariableDeclarationExpr;
import com.github.javaparser.ast.type.ClassOrInterfaceType;
import com.github.javaparser.ast.type.Type;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Data-access call sites: calls on a source repository, a Panache entity or repository, or a
 * JDBC/Mongo/JPA client receiver. Receivers are named by declared type spelling, so unresolved
 * library types still count; calls on unknown receivers are left out.
 */
final class DataAccessExtractor {
  private DataAccessExtractor() {}

  private static final Map<String, String> CLIENTS = Map.of(
      "org.springframework.jdbc.core.JdbcTemplate", "jdbc",
      "org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate", "jdbc",
      "org.springframework.data.mongodb.core.MongoTemplate", "mongo",
      "org.springframework.data.mongodb.core.ReactiveMongoTemplate", "mongo",
      "com.mongodb.client.MongoCollection", "mongo",
      "com.mongodb.reactivestreams.client.MongoCollection", "mongo",
      "jakarta.persistence.EntityManager", "jpa",
      "javax.persistence.EntityManager", "jpa");
  private static final Set<String> PANACHE_ENTITIES = Set.of(
      "io.quarkus.hibernate.orm.panache.PanacheEntity",
      "io.quarkus.hibernate.orm.panache.PanacheEntityBase",
      "io.quarkus.hibernate.reactive.panache.PanacheEntity",
      "io.quarkus.hibernate.reactive.panache.PanacheEntityBase",
      "io.quarkus.mongodb.panache.PanacheMongoEntity",
      "io.quarkus.mongodb.panache.PanacheMongoEntityBase",
      "io.quarkus.mongodb.panache.reactive.ReactivePanacheMongoEntity",
      "io.quarkus.mongodb.panache.reactive.ReactivePanacheMongoEntityBase");
  private static final Set<String> PANACHE_REPOSITORIES = Set.of(
      "io.quarkus.hibernate.orm.panache.PanacheRepository",
      "io.quarkus.hibernate.orm.panache.PanacheRepositoryBase",
      "io.quarkus.hibernate.reactive.panache.PanacheRepository",
      "io.quarkus.hibernate.reactive.panache.PanacheRepositoryBase",
      "io.quarkus.mongodb.panache.PanacheMongoRepository",
      "io.quarkus.mongodb.panache.PanacheMongoRepositoryBase",
      "io.quarkus.mongodb.panache.reactive.ReactivePanacheMongoRepository",
      "io.quarkus.mongodb.panache.reactive.ReactivePanacheMongoRepositoryBase");
  // Panache active-record operations; other entity methods (getters, helpers) are not storage.
  private static final Set<String> PANACHE_OPERATIONS = Set.of(
      "persist", "persistAndFlush", "persistOrUpdate", "update", "delete", "deleteAll",
      "deleteById", "count", "find", "findAll", "findById", "findByIdOptional", "list",
      "listAll", "stream", "streamAll", "flush");

  // Raw JDBC: only statement executions reach the database; setters and prepare calls do not.
  private static final Set<String> JDBC_STATEMENTS = Set.of(
      "java.sql.Statement", "java.sql.PreparedStatement", "java.sql.CallableStatement");

  private static final Set<String> JDBC_FACTORIES = Set.of("prepareStatement", "prepareCall", "createStatement");

  private record Receiver(String kind, String type) {}

  static void extract(
      CompilationUnit unit, String file, FactDocument facts, List<CompilationUnit> units) {
    for (MethodCallExpr call : unit.findAll(MethodCallExpr.class)) {
      Receiver receiver = call.getScope().isEmpty() ? inherited(call) : receiver(call, unit, units);
      if (receiver == null) continue;
      var position = call.getName().getBegin().orElseThrow();
      facts.dataAccess.add(new FactDocument.DataAccess(
          file, position.line, position.column, receiver.kind(), receiver.type()));
    }
  }

  /** An unqualified Panache operation inside the entity itself, such as count() or list(...). */
  private static Receiver inherited(MethodCallExpr call) {
    if (!PANACHE_OPERATIONS.contains(call.getNameAsString())) return null;
    var owner = AstValues.ancestor(call, ClassOrInterfaceDeclaration.class).orElse(null);
    // A same-named method declared in the class itself is its own code, not Panache's.
    if (owner == null || !owner.getMethodsByName(call.getNameAsString()).isEmpty()
        || !extendsAny(owner, PANACHE_ENTITIES, new HashSet<>())) return null;
    return new Receiver("panache", owner.getFullyQualifiedName().orElse(owner.getNameAsString()));
  }

  private static Receiver receiver(
      MethodCallExpr call, CompilationUnit unit, List<CompilationUnit> units) {
    var scope = call.getScope().get();
    if (call.getNameAsString().startsWith("execute")) {
      try {
        // JDK types resolve without dependency jars, which also covers `var` locals.
        var type = scope.calculateResolvedType();
        if (type.isReferenceType() && JDBC_STATEMENTS.contains(type.asReferenceType().getQualifiedName()))
          return new Receiver("jdbc", type.asReferenceType().getQualifiedName());
      } catch (RuntimeException unresolved) {
        /* Fall through to declared-type spelling. */
      }
    }
    Node declaration = null;
    try {
      if (scope.isNameExpr()) declaration = scope.asNameExpr().resolve().toAst().orElse(null);
      else if (scope.isFieldAccessExpr() && scope.asFieldAccessExpr().getScope().isThisExpr())
        declaration = scope.asFieldAccessExpr().resolve().toAst().orElse(null);
      else return null;
    } catch (RuntimeException notAValue) {
      // A name that is not a variable may be a type: a static Panache entity call.
      if (!scope.isNameExpr()) return null;
      String name = scope.asNameExpr().getNameAsString();
      ClassOrInterfaceDeclaration type = sourceType(name, unit, units);
      return type != null && PANACHE_OPERATIONS.contains(call.getNameAsString())
          && extendsAny(type, PANACHE_ENTITIES, new HashSet<>())
          ? new Receiver("panache", type.getFullyQualifiedName().orElse(name)) : null;
    }
    if (declaration instanceof FieldDeclaration field && field.getVariables().size() == 1)
      declaration = field.getVariable(0);
    if (declaration instanceof VariableDeclarationExpr local && local.getVariables().size() == 1)
      declaration = local.getVariable(0);
    if (call.getNameAsString().startsWith("execute") && declaration instanceof VariableDeclarator variable
        && variable.getInitializer().filter(Expression::isMethodCallExpr)
            .map(i -> JDBC_FACTORIES.contains(i.asMethodCallExpr().getNameAsString())).orElse(false))
      // conn.prepareStatement(...) is java.sql even when the connection's type cannot load.
      return new Receiver("jdbc", "java.sql.Statement");
    Type declared = declaration instanceof VariableDeclarator variable ? variable.getType()
        : declaration instanceof Parameter parameter ? parameter.getType() : null;
    if (declared == null || !declared.isClassOrInterfaceType()) return null;
    String spelling = declared.asClassOrInterfaceType().getNameWithScope();
    for (var client : CLIENTS.entrySet())
      if (ProgrammaticRequestFacts.qualified(spelling, client.getKey(), declared))
        return new Receiver(client.getValue(), client.getKey());
    String known = HttpDeclarationExtractor.knownRepository(declared);
    if (known != null) return new Receiver("repository", known);
    ClassOrInterfaceDeclaration source = sourceType(declared);
    if (source == null) return null;
    String qualified = source.getFullyQualifiedName().orElse(spelling);
    if (extendsAny(source, PANACHE_REPOSITORIES, new HashSet<>()))
      return new Receiver("panache", qualified);
    if (HttpDeclarationExtractor.repositoryType(source, new HashSet<>()))
      return new Receiver("repository", qualified);
    if (PANACHE_OPERATIONS.contains(call.getNameAsString())
        && extendsAny(source, PANACHE_ENTITIES, new HashSet<>()))
      return new Receiver("panache", qualified);
    return null;
  }

  private static ClassOrInterfaceDeclaration sourceType(Type type) {
    try {
      var node = type.resolve().asReferenceType().getTypeDeclaration().flatMap(d -> d.toAst()).orElse(null);
      return node instanceof ClassOrInterfaceDeclaration source ? source : null;
    } catch (RuntimeException unresolved) {
      return null;
    }
  }

  /** The source type a simple name denotes in a unit: imported, same package, or unique. */
  private static ClassOrInterfaceDeclaration sourceType(
      String name, CompilationUnit unit, List<CompilationUnit> units) {
    List<ClassOrInterfaceDeclaration> candidates = new ArrayList<>();
    for (CompilationUnit other : units)
      candidates.addAll(other.findAll(ClassOrInterfaceDeclaration.class, t -> t.getNameAsString().equals(name)));
    String imported = unit.getImports().stream()
        .filter(i -> !i.isStatic() && !i.isAsterisk() && i.getName().getIdentifier().equals(name))
        .map(i -> i.getNameAsString()).findFirst()
        .orElse(unit.getPackageDeclaration().map(p -> p.getNameAsString() + ".").orElse("") + name);
    for (var candidate : candidates)
      if (candidate.getFullyQualifiedName().filter(imported::equals).isPresent()) return candidate;
    return candidates.size() == 1 ? candidates.get(0) : null;
  }

  /** Whether a source type extends or implements one of the given library types, by spelling. */
  private static boolean extendsAny(ClassOrInterfaceDeclaration type, Set<String> bases, Set<String> seen) {
    if (seen.size() >= 16 || !seen.add(type.getFullyQualifiedName().orElse(type.getNameAsString())))
      return false;
    for (List<ClassOrInterfaceType> parents : List.of(type.getExtendedTypes(), type.getImplementedTypes()))
      for (ClassOrInterfaceType parent : parents) {
        String spelling = parent.getNameWithScope();
        if (bases.stream().anyMatch(base -> ProgrammaticRequestFacts.qualified(spelling, base, parent)))
          return true;
        ClassOrInterfaceDeclaration source = sourceType(parent);
        if (source != null && extendsAny(source, bases, seen)) return true;
      }
    return false;
  }
}
