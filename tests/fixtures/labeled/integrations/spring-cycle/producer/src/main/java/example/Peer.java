package example;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="consumer", url="http://consumer:8080/api") public interface Peer {
@GetMapping("/items") String get();
}
