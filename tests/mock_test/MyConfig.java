
import org.eclipse.microprofile.config.inject.ConfigProperty;

public class MyConfig {
    @ConfigProperty(name = "my.service.url", defaultValue = "http://localhost:8080")
    String serviceUrl;
    
    @ConfigProperty(defaultValue = "192.168.1.1")
    String ipAddress;
    
    // should be caught
    String hardcoded = "http://10.0.0.1:9090";
}
