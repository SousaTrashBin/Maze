package sample;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="b", url="http://b")
interface Peer { @GetMapping("/api/items") String fetch(); }
