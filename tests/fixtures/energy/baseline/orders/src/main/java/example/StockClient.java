package example;
import org.springframework.web.client.RestTemplate;
class StockClient {
  private RestTemplate rest;
  String stock() {
    return rest.getForObject("http://stock/stock/items", String.class);
  }
}
