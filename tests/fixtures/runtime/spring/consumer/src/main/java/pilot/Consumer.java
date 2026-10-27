package pilot;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.web.client.RestTemplate;
public class Consumer {
    private static String quoted(Object value) {
        return value == null ? "null" : "\"" + value.toString().replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + "\"";
    }
    public static void main(String[] args) throws Exception {
        Map<String, Object> observation = new LinkedHashMap<>();
        observation.put("status", null);
        observation.put("decoded", false);
        observation.put("value", null);
        observation.put("failure", null);
        Request request = new Request();
        request.value = "not-a-number";
        RestTemplate client = new RestTemplate();
        client.getInterceptors().add((outbound, body, execution) -> {
            var response = execution.execute(outbound, body);
            observation.put("status", response.getStatusCode().value());
            return response;
        });
        try {
            Response response = client.postForObject("http://127.0.0.1:18081/api/items", request, Response.class);
            observation.put("decoded", true);
            observation.put("value", response.value);
        } catch (org.springframework.web.client.RestClientException exception) {
            observation.put("failure", exception.getClass().getSimpleName());
        }
        System.out.println("{\"status\":" + observation.get("status") + ",\"decoded\":" + observation.get("decoded") + ",\"value\":" + quoted(observation.get("value")) + ",\"failure\":" + quoted(observation.get("failure")) + "}");
        System.exit(Boolean.TRUE.equals(observation.get("decoded")) ? 0 : 1);
    }
}
