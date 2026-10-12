package sample;
public class Caller {
 private final RestTemplate restTemplate=new RestTemplate();
 public String fetch(){ return restTemplate.getForObject("http://b/api/items", String.class); }
}
class RestTemplate { String getForObject(String url, Class<String> type){ return "local-only"; } }
