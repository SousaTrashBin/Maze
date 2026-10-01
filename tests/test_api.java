import org.springframework.web.bind.annotation.*;

@RequestMapping("/api")
class MyController {
    @GetMapping("/v1/users")
    public void getUsers() {}

    @GetMapping("/users")
    public void getOldUsers() {}
}

@RequestMapping("/v2/api")
class V2Controller {
    @GetMapping("/users")
    public void getUsers() {}
}

class UnannotatedController {
    @GetMapping("/v1/stuff")
    public void getV1() {}

    @GetMapping("/stuff")
    public void getStuff() {}
}
