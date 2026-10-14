package example;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.GET;
@Path("/items/{id:[0-9]+}") @Produces("application/json") public class Provider {
@GET public String get() { throw new IllegalStateException("Do not execute target"); }
}
