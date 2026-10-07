@RegisterRestClient(baseUri="http://producer/api") interface Client { @POST @Path("/items") @Consumes("application/json") Integer send(Item body); }
