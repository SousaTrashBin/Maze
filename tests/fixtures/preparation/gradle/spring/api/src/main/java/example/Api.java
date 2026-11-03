package example;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
@RestController public class Api {
  private Value value;
  @GetMapping("/v1/hello") public String hello() { return "hello"; }
}
