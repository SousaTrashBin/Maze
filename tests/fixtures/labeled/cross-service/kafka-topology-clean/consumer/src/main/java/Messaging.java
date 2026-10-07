class Messaging { org.springframework.kafka.core.KafkaTemplate<String, String> kafka; void publish() { kafka.send("events", "value"); }  }
