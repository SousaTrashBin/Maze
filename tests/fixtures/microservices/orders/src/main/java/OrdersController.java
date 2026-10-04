@RestController
class OrdersController {
    @PostMapping("/api/v1/orders")
    Order create(@RequestBody @Valid Order order) {
        return order;
    }
}
