package example;
import jakarta.ws.rs.*;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
@RegisterRestClient(configKey="peer") public interface Peer {
@GET @Path("/removed") String get();
}
