import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="producer") interface Client { @GetMapping("/items") Integer fetch(); }
