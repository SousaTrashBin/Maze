import java.util.Map;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(baseUri="http://producer/api") interface Client { @GET @Path("/items?filter=") Map<String, Object> fetch(); }
