package example;
import org.springframework.web.bind.annotation.*;
@RestController public class Provider {
@GetMapping(value="/items/{id}", produces="application/json") public String get() { throw new IllegalStateException("Do not execute target"); }
}
