package example;
import org.springframework.web.bind.annotation.*;
@RestController
class StockController {
  private ItemRepository repository;
  @GetMapping("/stock/items")
  String items() {
    repository.findAll();
    return String.valueOf(repository.count());
  }
}
