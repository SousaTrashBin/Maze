
import org.eclipse.microprofile.openapi.annotations.servers.Server;
import org.eclipse.microprofile.openapi.annotations.Operation;

@Server(url = "http://localhost:8080", description = "Local server")
public class ApiResource {
    @Operation(summary = "Get data", description = "Test localhost")
    public void getData() {
        // should be caught
        String test = "http://10.10.10.10:8080"; 
    }
}
