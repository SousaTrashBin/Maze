package sample;
import jakarta.ws.rs.*;
@Path("/api/items")
public class Provider {
 @GET public String get(){ throw new IllegalStateException("Do not execute target"); }
}
