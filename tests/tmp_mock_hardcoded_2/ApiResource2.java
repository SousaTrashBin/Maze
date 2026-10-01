
import org.eclipse.microprofile.openapi.annotations.servers.Server;
import org.eclipse.microprofile.openapi.annotations.Operation;
import org.eclipse.microprofile.openapi.annotations.responses.APIResponse;

@Server(url = "http://localhost:8080", description = "Local server")
public class ApiResource {
    @Operation(summary = "Get data", description = "Test localhost")
    @APIResponse(description = "Returns http://127.0.0.1 or localhost")
    public void getData() {
        String test = "http://10.10.10.10:8080"; // true positive
    }
}
