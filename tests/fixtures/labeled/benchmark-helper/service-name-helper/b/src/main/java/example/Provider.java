package example;
@org.springframework.web.bind.annotation.RestController
public class Provider {
 @org.springframework.web.bind.annotation.GetMapping("/api/items/{id}")
 public String get() { throw new AssertionError("Static fixture must not execute"); }
}
