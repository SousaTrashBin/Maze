package example;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="producer", url="http://producer:8080/api") public interface Peer {
@GetMapping("/removed") String get();
}
