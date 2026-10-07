class Messaging { @org.eclipse.microprofile.reactive.messaging.Incoming("events-in")  String receive(String value) { return value; } }
