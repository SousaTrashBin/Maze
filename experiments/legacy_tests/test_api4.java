import org.springframework.web.bind.annotation.*;
class Test {
    @GetMapping
    public void noUrl() {}
    @GetMapping("/withUrl")
    public void withUrl() {}
}
