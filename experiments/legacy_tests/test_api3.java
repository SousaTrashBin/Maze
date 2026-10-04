import javax.ws.rs.*;

@Path("/api")
class MyQuarkusController {
    @GET
    @Path("/v1/users")
    public void getUsers() {}

    @GET
    @Path("/users")
    public void getOldUsers() {}
}
