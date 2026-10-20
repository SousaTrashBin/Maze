package pilot;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpMethod;
import org.springframework.http.ResponseEntity;
import org.springframework.web.client.RestTemplate;
public class Consumer {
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
            ResponseEntity<Response> response = client.exchange("http://127.0.0.1:18081/api/items", HttpMethod.POST, new HttpEntity<>(request), Response.class);
            observation.put("decoded", true);
            observation.put("value", response.getBody().value);
        } catch (org.springframework.web.client.RestClientException exception) {
            observation.put("failure", exception.getClass().getSimpleName());
        }
        System.out.println(new ObjectMapper().writeValueAsString(observation));
        System.exit(Boolean.TRUE.equals(observation.get("decoded")) ? 0 : 1);
    }
}
