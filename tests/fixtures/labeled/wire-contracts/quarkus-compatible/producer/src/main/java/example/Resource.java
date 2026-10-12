package example;
@jakarta.ws.rs.Path("/items") public class Resource {
 @jakarta.ws.rs.POST @jakarta.ws.rs.Consumes("application/json") @jakarta.ws.rs.Produces("application/json")
 public Payload send(Payload body) { return body; }
}
