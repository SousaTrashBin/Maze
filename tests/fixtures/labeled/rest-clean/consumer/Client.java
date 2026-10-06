class Client { void call() { client.getForObject("http://producer/orders", Integer.class); } }
