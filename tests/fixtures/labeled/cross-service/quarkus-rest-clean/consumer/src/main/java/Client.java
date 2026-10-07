import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(configKey="producer", baseUri="http://producer/api")
interface Client { @GET @Path("/items?filter=") Integer fetch(); }
