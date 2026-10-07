import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="producer", url="http://producer/api")
interface Client { @GetMapping("/removed?filter=") Integer fetch(); }
