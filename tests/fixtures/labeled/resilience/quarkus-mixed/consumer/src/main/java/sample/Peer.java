package sample;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
import org.eclipse.microprofile.faulttolerance.CircuitBreaker;
import org.eclipse.microprofile.faulttolerance.Timeout;
@RegisterRestClient(configKey="peer")
@Path("/items")
interface Peer {
 @Timeout(1000)
 @CircuitBreaker
 @GET String get();
 @Timeout(1000)
 @CircuitBreaker
 @GET String protectedGet();
}
