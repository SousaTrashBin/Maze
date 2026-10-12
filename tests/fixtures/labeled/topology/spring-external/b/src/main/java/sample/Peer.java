package sample;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="a", url="http://a")
interface Peer { @GetMapping("/api/items") String fetch(); }
