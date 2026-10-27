package pilot;
@org.springframework.boot.autoconfigure.SpringBootApplication
@org.springframework.web.bind.annotation.RestController
public class Provider {
    public static void main(String[] args) {
        org.springframework.boot.SpringApplication.run(Provider.class, args);
    }
    @org.springframework.web.bind.annotation.PostMapping("/items")
    public Response send(@org.springframework.web.bind.annotation.RequestBody Request request) {
        Response response = new Response();
        response.value = "provider-ok";
        return response;
    }
}
