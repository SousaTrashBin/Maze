package maze.facts;

import static maze.facts.AstValues.line;
import static maze.facts.AstValues.type;

import com.github.javaparser.ast.CompilationUnit;
import com.github.javaparser.ast.body.FieldDeclaration;
import com.github.javaparser.ast.body.Parameter;
import com.github.javaparser.ast.body.TypeDeclaration;
import com.github.javaparser.ast.body.VariableDeclarator;
import java.util.ArrayList;
import java.util.List;

/** Flat DTO and record fields with explicit unsupported-shape limits. */
final class DtoExtractor {
  private DtoExtractor() {}

  static void extract(CompilationUnit unit, String file, FactDocument facts) {
    String packageName = unit.getPackageDeclaration().map(p -> p.getNameAsString()).orElse("");
    for (TypeDeclaration<?> declaration : unit.getTypes()) {
      if (declaration.isClassOrInterfaceDeclaration()
          && declaration.asClassOrInterfaceDeclaration().isInterface()) continue;
      if (!declaration.isClassOrInterfaceDeclaration() && !declaration.isRecordDeclaration())
        continue;
      List<FactDocument.Field> fields = new ArrayList<>();
      List<String> limits = new ArrayList<>();
      if (!declaration.getAnnotations().isEmpty())
        limits.add("Class annotations/serialization policy are not modeled");
      if (declaration.isClassOrInterfaceDeclaration()) {
        var cls = declaration.asClassOrInterfaceDeclaration();
        if (!cls.getExtendedTypes().isEmpty() || !cls.getTypeParameters().isEmpty())
          limits.add("Inheritance/generic DTO declarations are unsupported");
        for (FieldDeclaration field : cls.getFields()) {
          if (field.isStatic()) continue;
          if (!field.isPublic() || field.isTransient() || !field.getAnnotations().isEmpty()) {
            limits.add("Only public unannotated non-transient DTO fields are supported");
            continue;
          }
          for (VariableDeclarator variable : field.getVariables()) {
            fields.add(
                new FactDocument.Field(
                    variable.getNameAsString(), type(variable.getType()), line(variable)));
          }
        }
        if (!cls.getMethods().isEmpty())
          limits.add("DTO accessors/custom serialization methods are not modeled");
      } else {
        var rec = declaration.asRecordDeclaration();
        if (!rec.getTypeParameters().isEmpty() || !rec.getMethods().isEmpty())
          limits.add("Generic/customized records are unsupported");
        for (Parameter field : rec.getParameters()) {
          if (!field.getAnnotations().isEmpty())
            limits.add("Annotated record fields are unsupported");
          fields.add(
              new FactDocument.Field(field.getNameAsString(), type(field.getType()), line(field)));
        }
      }
      facts.dtos.add(
          new FactDocument.Dto(
              file,
              line(declaration),
              packageName.isEmpty()
                  ? declaration.getNameAsString()
                  : packageName + "." + declaration.getNameAsString(),
              fields,
              limits));
    }
  }
}
