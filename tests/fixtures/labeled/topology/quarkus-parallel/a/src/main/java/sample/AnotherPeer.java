package sample;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(baseUri="http://b")
@Path("/api/items")
interface AnotherPeer { @GET String fetch(); }
