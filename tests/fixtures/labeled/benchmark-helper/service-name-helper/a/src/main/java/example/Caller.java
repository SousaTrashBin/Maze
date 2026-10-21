package example;
import org.springframework.web.client.RestTemplate;
public class Caller {
 private RestTemplate rest;
 private String serviceUrl(String name) { return "http://" + name; }
 public void fetch(String id) {
   String base = serviceUrl("b");
   rest.exchange(base + "/api/items/" + id, null, null, String.class);
 }
}
