// Intentionally invalid: none of these findings should enter production analysis.
@FeignClient(name = "orders")
interface TestClient {}
@RestController
class TestOnly {
    @PostMapping("/unversioned")
    Order create(@RequestBody Order order) {
        return order;
    }
    String endpoint = "http://127.0.0.1:8080";
}
