package example;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
@Path("/v1/hello") public class Api {
  private Value value;
  @GET public String hello() { return "hello"; }
}
