package pilot;
@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://127.0.0.1:18082")
@jakarta.ws.rs.Path("/api/items")
public interface Client {
    @jakarta.ws.rs.POST
    @jakarta.ws.rs.Consumes("application/json")
    @jakarta.ws.rs.Produces("application/json")
    Response send(Request request);
}
