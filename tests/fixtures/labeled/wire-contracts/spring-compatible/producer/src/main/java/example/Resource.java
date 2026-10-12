package example;
@org.springframework.web.bind.annotation.RestController
public class Resource {
 @org.springframework.web.bind.annotation.PostMapping(value="/items", consumes="application/json", produces="application/json")
 public Payload send(@org.springframework.web.bind.annotation.RequestBody Payload body) { return body; }
}
