package sample;
import org.springframework.web.client.RestTemplate;
public class Caller {
 private RestTemplate client(){ return new RestTemplate(); }
 public String fetch(){ return client().getForObject("http://b/api/items", String.class); }
}
