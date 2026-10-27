package pilot;
import java.util.LinkedHashMap;
import java.util.Map;
import jakarta.ws.rs.client.ClientResponseFilter;
import org.jboss.resteasy.client.jaxrs.ResteasyClient;
import org.jboss.resteasy.client.jaxrs.ResteasyClientBuilder;
import org.jboss.resteasy.client.jaxrs.ResteasyWebTarget;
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
        try (ResteasyClient transport = (ResteasyClient) ResteasyClientBuilder.newBuilder().build()) {
            transport.register((ClientResponseFilter) (outbound, inbound) -> observation.put("status", inbound.getStatus()));
            ResteasyWebTarget target = transport.target("http://127.0.0.1:18082");
            Client client = target.proxy(Client.class);
            Response response = client.send(request);
            observation.put("decoded", true);
            observation.put("value", response.value);
        } catch (jakarta.ws.rs.ProcessingException | jakarta.ws.rs.WebApplicationException exception) {
            observation.put("failure", exception.getClass().getSimpleName());
        }
        System.out.println("{\"status\":" + observation.get("status") + ",\"decoded\":" + observation.get("decoded") + ",\"value\":" + quoted(observation.get("value")) + ",\"failure\":" + quoted(observation.get("failure")) + "}");
        System.exit(Boolean.TRUE.equals(observation.get("decoded")) ? 0 : 1);
    }
}
