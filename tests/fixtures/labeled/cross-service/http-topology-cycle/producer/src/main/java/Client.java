import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(baseUri="http://consumer") interface Client { @GET @Path("/items") Integer fetch(); }
