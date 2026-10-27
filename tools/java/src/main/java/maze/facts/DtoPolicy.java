package maze.facts;

import com.github.javaparser.ast.Node;
import com.github.javaparser.ast.expr.AnnotationExpr;
import com.github.javaparser.ast.expr.Expression;
import java.util.List;
import java.util.Set;

/** Qualified annotation policy for the bounded default Jackson model. */
final class DtoPolicy {
  private DtoPolicy() {}

  static String enumValue(Expression value, String owner, Set<String> allowed, Node node) {
    if (value == null || !value.isFieldAccessExpr()) return null;
    var field = value.asFieldAccessExpr();
    String name = field.getNameAsString();
    if (!allowed.contains(name)) return null;
    try {
      if (value.calculateResolvedType().describe().equals(owner)) return name;
    } catch (RuntimeException unresolved) {
      // Explicit imports retain enum identity when annotation JARs are unavailable.
    }
    String scope = field.getScope().toString();
    if (scope.equals(owner)) return name;
    var unit = node.findCompilationUnit().orElseThrow();
    String simple = owner.substring(owner.lastIndexOf('.') + 1);
    String parent = owner.substring(0, owner.lastIndexOf('.'));
    String parentSimple = parent.substring(parent.lastIndexOf('.') + 1);
    if (unit.getImports().stream().anyMatch(i -> !i.isStatic() && !i.isAsterisk()
        && (i.getNameAsString().equals(owner) && scope.equals(simple)
            || i.getNameAsString().equals(parent) && scope.equals(parentSimple + "." + simple))))
      return name;
    return null;
  }

  static Boolean inclusion(AnnotationExpr annotation, List<String> limits) {
    var values = AstValues.attributes(annotation);
    String value = enumValue(values.get("value"),
        "com.fasterxml.jackson.annotation.JsonInclude.Include", Set.of("ALWAYS", "NON_NULL"), annotation);
    if (value == null || values.keySet().stream().anyMatch(k -> !k.equals("value"))) {
      limits.add("Jackson inclusion policy is outside ALWAYS/NON_NULL");
      return null;
    }
    return value.equals("NON_NULL");
  }
}
