import org.eclipse.microprofile.config.inject.ConfigProperty;

public class Test {
    @ConfigProperty(name = "some.url", defaultValue = "http://localhost:8080")
    String url;
    
    @Server(url = "http://localhost:8080")
    public void myApi() {}
    
    public void myFunc() {
        String badUrl = "http://localhost:8080";
    }
}
