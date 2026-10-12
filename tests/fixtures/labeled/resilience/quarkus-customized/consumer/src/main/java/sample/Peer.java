package sample;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
import org.eclipse.microprofile.faulttolerance.CircuitBreaker;
import org.eclipse.microprofile.faulttolerance.Timeout;
import io.vertx.core.http.HttpClientOptions;
@RegisterRestClient(configKey="peer")
@Path("/items")
interface Peer {
 @GET String get();
}
