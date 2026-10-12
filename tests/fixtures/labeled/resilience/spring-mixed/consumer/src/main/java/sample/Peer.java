package sample;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="producer", contextId="peer", url="http://producer")
interface Peer {
 @GetMapping("/items") String get();
}
@FeignClient(name="producer", contextId="protected", url="http://producer")
interface ProtectedPeer {
 @GetMapping("/items") String get();
}
