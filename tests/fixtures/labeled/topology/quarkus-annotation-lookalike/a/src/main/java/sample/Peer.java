package sample;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@RegisterRestClient(configKey="peer")
@Path("/api/items")
interface Peer { @GET String fetch(); }
@interface RegisterRestClient { String configKey(); }
