package sample;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="c", url="http://c")
interface Peer { @GetMapping("/api/items") String fetch(); }
