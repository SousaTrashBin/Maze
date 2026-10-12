package example;
public record Item(@com.fasterxml.jackson.annotation.JsonProperty("wire_count") double count) {}
