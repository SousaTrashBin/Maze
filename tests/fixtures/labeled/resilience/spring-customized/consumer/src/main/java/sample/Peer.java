package sample;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="producer", contextId="peer", url="http://producer", configuration=Custom.class)
interface Peer {
 @GetMapping("/items") String get();
}
