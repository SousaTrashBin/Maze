class Client { void call() { client.getForObject("http://producer/missing", Integer.class); } }
