class InventoryClient {
    org.springframework.web.client.RestTemplate client;
    void call() {
        client.getForObject("http://inventory/items", String.class);
        WebClient.builder().baseUrl("http://inventory:8080");
        WebClient.create("https://api.example.com");
    }
}
