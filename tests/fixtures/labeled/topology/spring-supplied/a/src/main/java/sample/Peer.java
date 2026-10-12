package sample;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="peer", url="${peer.url}")
interface Peer { @GetMapping("/api/items") String fetch(); }
