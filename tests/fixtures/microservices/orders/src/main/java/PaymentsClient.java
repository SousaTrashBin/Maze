import org.springframework.cloud.openfeign.FeignClient;
@FeignClient(name = "${payments.url}")
interface PaymentsClient {}
