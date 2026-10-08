class Client { org.springframework.web.client.RestTemplate client; void call() { client.getForObject("http://producer/missing", Integer.class); } }
