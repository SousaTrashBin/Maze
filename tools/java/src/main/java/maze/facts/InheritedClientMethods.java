package maze.facts;

import com.github.javaparser.ast.body.ClassOrInterfaceDeclaration;
import com.github.javaparser.ast.body.MethodDeclaration;
import com.github.javaparser.resolution.types.ResolvedReferenceType;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/** Source-owned inherited declarations; ambiguous ancestry never chooses an arbitrary method. */
final class InheritedClientMethods {
  private static final String FEIGN = "org.springframework.cloud.openfeign.FeignClient";
  private static final String MICROPROFILE =
      "org.eclipse.microprofile.rest.client.inject.RegisterRestClient";
  private static final Set<String> MARKERS = Set.of(
      "java.lang.Deprecated", "java.lang.FunctionalInterface", "java.lang.SuppressWarnings",
      "javax.annotation.Generated", "javax.annotation.processing.Generated", "jakarta.annotation.Generated");
  private static final Set<String> CLIENT_METADATA = Set.of(
      "org.springframework.web.bind.annotation.RequestMapping",
      "org.springframework.stereotype.Component", "org.springframework.stereotype.Service",
      "org.springframework.validation.annotation.Validated",
      "jakarta.ws.rs.Path", "jakarta.ws.rs.Produces", "jakarta.ws.rs.Consumes",
      "javax.ws.rs.Path", "javax.ws.rs.Produces", "javax.ws.rs.Consumes",
      "jakarta.enterprise.context.ApplicationScoped", "javax.enterprise.context.ApplicationScoped",
      "jakarta.enterprise.context.RequestScoped", "javax.enterprise.context.RequestScoped",
      "jakarta.enterprise.context.Dependent", "javax.enterprise.context.Dependent",
      "jakarta.inject.Singleton", "javax.inject.Singleton");
  record SourceMethod(String file, MethodDeclaration method) {}

  private InheritedClientMethods() {}

  private static boolean supportedRegistration(ClassOrInterfaceDeclaration client) {
    int registrations = 0;
    for (var annotation : client.getAnnotations()) {
      String name = AstValues.qualified(annotation);
      if (FEIGN.equals(name) || MICROPROFILE.equals(name)) {
        registrations++;
        if (FEIGN.equals(name) && AstValues.attributes(annotation).containsKey("configuration"))
          return false;
      } else if (name == null || !MARKERS.contains(name) && !CLIENT_METADATA.contains(name)) {
        return false;
      }
    }
    boolean spring = client.getAnnotations().stream().anyMatch(a -> FEIGN.equals(AstValues.qualified(a)));
    return registrations == 1 && client.getAnnotations().stream().noneMatch(a -> {
      String name = AstValues.qualified(a);
      return name != null && (spring
          ? name.startsWith("jakarta.ws.rs.") || name.startsWith("javax.ws.rs.")
          : name.startsWith("org.springframework.web.bind.annotation."));
    });
  }

  private static boolean ownedAncestor(ResolvedReferenceType type, Set<Path> owned) {
    if (type.getQualifiedName().equals("java.lang.Object")) return true;
    var ast = type.getTypeDeclaration().flatMap(declaration -> declaration.toAst());
    if (ast.isEmpty() || !(ast.get() instanceof ClassOrInterfaceDeclaration parent)
        || !parent.isInterface()) return false;
    var unit = parent.findCompilationUnit();
    if (unit.isEmpty() || unit.get().getStorage().isEmpty()
        || !owned.contains(unit.get().getStorage().get().getPath().toAbsolutePath().normalize()))
      return false;
    return parent.getAnnotations().stream().allMatch(a -> {
      String name = AstValues.qualified(a);
      return name != null && MARKERS.contains(name);
    });
  }

  static List<SourceMethod> extract(
      ClassOrInterfaceDeclaration client, String file, JavaSourceInputs inputs, FactDocument facts) {
    if (client.getExtendedTypes().isEmpty()) return List.of();
    if (!supportedRegistration(client)) {
      facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
          "Conditional, custom or unresolved client registration is not modeled for inherited methods."));
      return List.of();
    }
    boolean spring = client.getAnnotations().stream().anyMatch(a -> FEIGN.equals(AstValues.qualified(a)));
    Set<String> declared = new HashSet<>();
    Set<String> unresolved = new HashSet<>();
    for (var method : client.getMethods()) {
      try {
        declared.add(method.resolve().getSignature());
      } catch (RuntimeException unknown) {
        unresolved.add(method.getNameAsString() + "/" + method.getParameters().size());
      }
    }
    Map<String, Map<String, SourceMethod>> inherited = new TreeMap<>();
    Set<String> uncertainSignatures = new HashSet<>();
    Set<Path> owned = Set.copyOf(inputs.sourceFiles());
    boolean complete = true;
    for (var ancestor : client.getExtendedTypes()) {
      try {
        var reference = ancestor.resolve().asReferenceType();
        if (!ownedAncestor(reference, owned)) {
          complete = false;
          facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
              "Inherited client ancestry has unmodeled annotations or non-owned sources; its operations remain unknown."));
          continue;
        }
        List<ResolvedReferenceType> ancestry = new ArrayList<>(reference.getAllAncestors());
        ancestry.add(reference);
        if (ancestry.stream().anyMatch(type -> !ownedAncestor(type, owned))) {
          complete = false;
          facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
              "Inherited client ancestry has unmodeled annotations or non-owned sources; its operations remain unknown."));
          continue;
        }
        for (var resolved : reference.getAllMethodsVisibleToInheritors()) {
          if (declared.contains(resolved.getSignature())
              || unresolved.contains(resolved.getName() + "/" + resolved.getNumberOfParams())) continue;
          var ast = resolved.toAst();
          if (ast.isEmpty() || !(ast.get() instanceof MethodDeclaration method)
              || method.getBody().isPresent() || method.isStatic() || method.isPrivate()
              || !(method.getParentNode().orElse(null) instanceof ClassOrInterfaceDeclaration parent)
              || !parent.isInterface()) continue;
          var unit = method.findCompilationUnit();
          if (unit.isEmpty() || unit.get().getStorage().isEmpty()) continue;
          Path source = unit.get().getStorage().get().getPath().toAbsolutePath().normalize();
          if (!owned.contains(source)) continue;
          long mappings = method.getAnnotations().stream().filter(a -> {
            String name = AstValues.qualified(a);
            if (name == null) return false;
            return spring ? Set.of("GetMapping", "PostMapping", "PutMapping", "PatchMapping", "DeleteMapping")
                    .stream().anyMatch(n -> name.equals("org.springframework.web.bind.annotation." + n))
                : Set.of("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS").stream()
                    .anyMatch(n -> name.equals("jakarta.ws.rs." + n) || name.equals("javax.ws.rs." + n));
          }).count();
          if (mappings == 0) continue;
          if (mappings != 1) {
            uncertainSignatures.add(method.getNameAsString() + "/" + method.getParameters().size());
            facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
                "Inherited client method has competing HTTP mappings; its route remains unknown."));
            continue;
          }
          if (method.getParameters().stream()
              .anyMatch(parameter -> AstValues.contractType(parameter.getType()).startsWith("?"))) {
            uncertainSignatures.add(method.getNameAsString() + "/" + method.getParameters().size());
            facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
                "Inherited client parameter signature requires unresolved types or generic substitution; competing overloads remain unknown."));
            continue;
          }
          var methodSource = new SourceMethod(
              inputs.root().relativize(source).toString().replace('\\', '/'), method);
          inherited.computeIfAbsent(resolved.getSignature(), key -> new TreeMap<>())
              .put(resolved.getQualifiedSignature(), methodSource);
        }
      } catch (RuntimeException unknown) {
        complete = false;
        facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
            "Inherited client ancestor is unresolved; its operations remain unknown."));
      }
    }
    if (!complete) return List.of();
    List<SourceMethod> methods = new ArrayList<>();
    for (var candidates : inherited.values()) {
      var method = candidates.values().iterator().next().method();
      if (uncertainSignatures.contains(method.getNameAsString() + "/" + method.getParameters().size()))
        continue;
      if (candidates.size() == 1) methods.add(candidates.values().iterator().next());
      else facts.coverage.add(new FactDocument.Coverage(file, AstValues.line(client),
          "Inherited client method has competing source declarations; its route remains unknown."));
    }
    return methods;
  }
}
