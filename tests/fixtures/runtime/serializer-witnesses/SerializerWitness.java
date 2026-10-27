import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonIgnore;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Path;
import java.util.Map;

/** Controlled dynamic evaluation only; never invoked by static extraction. */
public final class SerializerWitness {
  public static class Ordinary {
    private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class GetterOnly {
    private String value = "before";
    public String getValue() { return value; }
  }

  public static class SetterOnly {
    private String value = "before";
    public void setValue(String value) { this.value = value; }
  }

  public static class Renamed {
    @JsonProperty("display_name") private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class Alias {
    @JsonAlias("legacy") private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class ReadOnly {
    @JsonProperty(access = JsonProperty.Access.READ_ONLY) private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class WriteOnly {
    @JsonProperty(access = JsonProperty.Access.WRITE_ONLY) private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class Ignored {
    private String value = "before";
    @JsonIgnore public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class SplitNames {
    private String value = "before";
    @JsonProperty("out") public String getValue() { return value; }
    @JsonProperty("in") public void setValue(String value) { this.value = value; }
  }

  public static class Overloaded {
    private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
    public void setValue(Integer value) { this.value = String.valueOf(value); }
  }

  public static class Asymmetric {
    private String value = "before";
    public String getValue() { return value; }
    public void setValue(Integer value) { this.value = String.valueOf(value); }
  }

  public static class Ambiguous {
    private String value = "before";
    public String getValue() { return value; }
    public void setValue(Integer value) { this.value = String.valueOf(value); }
    public void setValue(Boolean value) { this.value = String.valueOf(value); }
  }

  public static class Primitive {
    private int value = 7;
    public int getValue() { return value; }
    public void setValue(int value) { this.value = value; }
  }

  public static class Reference {
    private Integer value = 7;
    public Integer getValue() { return value; }
    public void setValue(Integer value) { this.value = value; }
  }

  @JsonIgnoreProperties(ignoreUnknown = true)
  public static class IgnoreUnknown {
    private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class NullFail {
    private String value = "before";
    public String getValue() { return value; }
    @JsonSetter(nulls = Nulls.FAIL)
    public void setValue(String value) { this.value = value; }
  }

  public record RequiredRecord(@JsonProperty(required = true) String value) {}

  public static class RequiredBean {
    @JsonProperty(required = true) private String value = "before";
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  public static class NullableEmission {
    private String value;
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  @JsonInclude(JsonInclude.Include.NON_NULL)
  public static class NonNull {
    private String value;
    public String getValue() { return value; }
    public void setValue(String value) { this.value = value; }
  }

  private static final Map<String, Class<?>> TYPES = Map.ofEntries(
      Map.entry("Ordinary", Ordinary.class), Map.entry("GetterOnly", GetterOnly.class),
      Map.entry("SetterOnly", SetterOnly.class), Map.entry("Renamed", Renamed.class),
      Map.entry("Alias", Alias.class), Map.entry("ReadOnly", ReadOnly.class),
      Map.entry("WriteOnly", WriteOnly.class), Map.entry("Ignored", Ignored.class),
      Map.entry("SplitNames", SplitNames.class), Map.entry("Overloaded", Overloaded.class),
      Map.entry("Asymmetric", Asymmetric.class), Map.entry("Primitive", Primitive.class),
      Map.entry("Reference", Reference.class), Map.entry("IgnoreUnknown", IgnoreUnknown.class),
      Map.entry("NullFail", NullFail.class), Map.entry("RequiredRecord", RequiredRecord.class),
      Map.entry("RequiredBean", RequiredBean.class), Map.entry("NonNull", NonNull.class),
      Map.entry("NullableEmission", NullableEmission.class), Map.entry("Ambiguous", Ambiguous.class));

  public static void main(String[] arguments) throws Exception {
    if (arguments.length != 1) throw new IllegalArgumentException("Pass the frozen witness matrix");
    ObjectMapper mapper = new ObjectMapper();
    JsonNode matrix = mapper.readTree(Path.of(arguments[0]).toFile());
    ObjectNode result = mapper.createObjectNode();
    result.put("databind_version", mapper.version().toString());
    ArrayNode rows = result.putArray("cases");
    for (JsonNode entry : matrix.required("cases")) {
      Class<?> type = TYPES.get(entry.required("bean").textValue());
      if (type == null) throw new IllegalArgumentException("Unknown witness bean");
      ObjectNode row = rows.addObject();
      row.put("id", entry.required("id").textValue());
      try {
        Object initial = type.isRecord()
            ? type.getConstructor(String.class).newInstance("before")
            : type.getConstructor().newInstance();
        row.set("serialized", mapper.valueToTree(initial));
        row.putNull("serialization_error");
      } catch (Exception failure) {
        row.putNull("serialized");
        Throwable cause = failure.getCause() == null ? failure : failure.getCause();
        row.put("serialization_error", cause.getClass().getSimpleName());
      }
      try {
        Object decoded = mapper.treeToValue(entry.required("input"), type);
        var field = type.getDeclaredField("value");
        field.setAccessible(true);
        row.set("decoded_value", mapper.valueToTree(field.get(decoded)));
        row.putNull("deserialization_error");
      } catch (Exception failure) {
        row.putNull("decoded_value");
        row.put("deserialization_error", failure.getClass().getSimpleName());
      }
    }
    System.out.println(mapper.writeValueAsString(result));
  }
}
