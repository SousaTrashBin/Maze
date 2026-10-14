package example;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.GetMapping;
@RestController public class Provider {
@GetMapping(value="/items/{id:[0-9]+}", produces="application/json") public String get() { throw new IllegalStateException("Do not execute target"); }
}
