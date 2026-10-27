package pilot;
@jakarta.ws.rs.Path("/items")
public class Provider {
    @jakarta.ws.rs.POST
    @jakarta.ws.rs.Consumes("application/json")
    @jakarta.ws.rs.Produces("application/json")
    public Response send(Request request) {
        Response response = new Response();
        response.value = "provider-ok";
        return response;
    }
}
