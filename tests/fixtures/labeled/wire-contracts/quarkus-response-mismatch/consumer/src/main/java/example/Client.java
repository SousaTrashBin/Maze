package example;
@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://producer")
@jakarta.ws.rs.Path("/items") public interface Client {
 @jakarta.ws.rs.POST @jakarta.ws.rs.Consumes("application/json") @jakarta.ws.rs.Produces("application/json")
 Payload send(Payload body);
}
