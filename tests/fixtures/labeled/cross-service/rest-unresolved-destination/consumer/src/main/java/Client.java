import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
@FeignClient(name="producer", url="${payments.url}") interface Client { @GetMapping("/items?filter=") Integer fetch(); }
