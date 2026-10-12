package sample;
public class Caller {
 public String fetch(){ return RestClientBuilder.fetch("http://b/api/items"); }
}
class RestClientBuilder { static String fetch(String url){ return "local-only"; } }
