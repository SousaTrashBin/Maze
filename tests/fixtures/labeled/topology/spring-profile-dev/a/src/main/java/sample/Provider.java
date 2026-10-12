package sample;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api")
public class Provider {
 @GetMapping("/items") public String get(){ throw new IllegalStateException("Do not execute target"); }
}
