import org.springframework.web.bind.annotation.*;

@RequestMapping("/api")
class MyController {
    @GetMapping("/users")
    public void getOldUsers() {}
}
