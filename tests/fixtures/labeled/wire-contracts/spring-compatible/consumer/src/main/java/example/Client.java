package example;
@org.springframework.cloud.openfeign.FeignClient(name="producer", url="http://producer")
public interface Client {
 @org.springframework.web.bind.annotation.PostMapping(value="/items", consumes="application/json", produces="application/json")
 Payload send(@org.springframework.web.bind.annotation.RequestBody Payload body);
}
