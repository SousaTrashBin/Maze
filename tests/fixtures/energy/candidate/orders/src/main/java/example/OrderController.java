package example;
import org.springframework.web.bind.annotation.*;
@RestController
class OrderController {
  private StockClient client;
  @GetMapping("/orders")
  String get() {
    client.stock();
    return client.stock();
  }
}
