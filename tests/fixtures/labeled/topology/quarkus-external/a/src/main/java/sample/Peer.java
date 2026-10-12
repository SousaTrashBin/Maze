package sample;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(baseUri="http://b.example.invalid/api")
@Path("/api/items")
interface Peer { @GET String fetch(); }
