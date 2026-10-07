class Messaging { @org.eclipse.microprofile.reactive.messaging.Incoming("events-in") @org.eclipse.microprofile.reactive.messaging.Outgoing("acks-out") String receive(String value) { return value; } }
