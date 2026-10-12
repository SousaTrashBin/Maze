package sample;
import jakarta.ws.rs.*;
@Path("/api/items") interface PlainPeer { @GET String fetch(); }
