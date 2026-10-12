package example;
import jakarta.ws.rs.*;
@Path("/items") @Produces("application/json") public class Provider {
@GET public String get() { throw new IllegalStateException("Do not execute target"); }
}
