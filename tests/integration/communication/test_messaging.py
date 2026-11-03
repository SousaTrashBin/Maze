"""Kafka topology uses real JavaParser facts and never contacts a broker."""

import os
import unittest
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.topology import CommunicationKind, extract_topology
from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


def clear_java(target):
    for path in target.rglob("*.java"):
        path.unlink()


def source(target, service, text, name="Messaging.java"):
    imports = "import org.springframework.kafka.core.KafkaTemplate; import org.springframework.kafka.core.ProducerFactory; import org.springframework.kafka.annotation.KafkaListener; import org.springframework.context.annotation.Bean; import org.springframework.amqp.rabbit.core.RabbitTemplate; import org.eclipse.microprofile.reactive.messaging.Incoming; import org.eclipse.microprofile.reactive.messaging.Outgoing; import org.eclipse.microprofile.reactive.messaging.Channel; import io.smallrye.reactive.messaging.MutinyEmitter;\n"
    (target / service / "src/main/java" / name).write_text(imports + text)


def config(target, service, text):
    (target / service / "src/main/resources/application.properties").write_text(text)


class MessagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_framework_cycle_survives_ingestion(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            clear_java(target)
            source(
                target,
                "orders",
                """
                class Messaging {
                    org.springframework.kafka.core.KafkaTemplate<String, String> kafka;
                    void publish() { kafka.send(
                        "${events.topic}", "value"); kafka.sendDefault("value"); }
                    @org.springframework.kafka.annotation.KafkaListener(topics={"acks"})
                    void receive(String value) {}
                }
            """,
            )
            source(
                target,
                "payments",
                """
                class Messaging {
                    @org.eclipse.microprofile.reactive.messaging.Incoming("events-in")
                    @org.eclipse.microprofile.reactive.messaging.Outgoing("acks-out")
                    String process(String value) { return value; }
                }
            """,
            )
            config(
                target,
                "orders",
                "spring.kafka.bootstrap-servers=bus:9092\nevents.topic=events\nspring.kafka.template.default-topic=events\n",
            )
            config(
                target,
                "payments",
                """
                kafka.bootstrap.servers=bus:9092
                mp.messaging.incoming.events-in.connector=smallrye-kafka
                mp.messaging.incoming.events-in.topic=events
                mp.messaging.outgoing.acks-out.connector=smallrye-kafka
                mp.messaging.outgoing.acks-out.topic=acks
            """,
            )
            model = await captured_model(target)
            self.assertEqual(set(model.edges), {("orders", "payments"), ("payments", "orders")})
            self.assertTrue(
                all(
                    call.communication is CommunicationKind.ASYNCHRONOUS_MESSAGE
                    for call in model.calls
                )
            )
            result = await CyclicDependencyValidator().validate(model)
            self.assertTrue(result.warnings)
            self.assertFalse(result.errors)

    async def test_emitter_fanout_requires_matching_broker_and_topic(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            clear_java(target)
            source(
                target,
                "orders",
                'class Messaging { @Channel("events") MutinyEmitter<String> emitter; void send() { emitter.send("value"); } }',
            )
            config(
                target,
                "orders",
                "kafka.bootstrap.servers=BUS:9092\nmp.messaging.outgoing.events.connector=smallrye-kafka\n",
            )
            for service in ("payments", "inventory"):
                source(
                    target,
                    service,
                    'class Messaging { @Incoming("events") void consume(String value) {} }',
                )
                config(
                    target,
                    service,
                    "kafka.bootstrap.servers=bus:9092\nmp.messaging.incoming.events.connector=smallrye-kafka\n",
                )
            graph = await extract_topology(target, cache=ExtractionCache(target))
            self.assertEqual(set(graph.edges), {("orders", "payments"), ("orders", "inventory")})
            self.assertFalse(
                [issue for issue in graph.graph["coverage"] if "Code2DFD" not in issue.detail]
            )
            config(
                target,
                "inventory",
                "kafka.bootstrap.servers=another-bus:9092\nmp.messaging.incoming.events.connector=smallrye-kafka\n",
            )
            graph = await extract_topology(target, cache=ExtractionCache(target))
            self.assertEqual(set(graph.edges), {("orders", "payments")})
            self.assertTrue(
                any(issue.file.startswith("inventory/") for issue in graph.graph["coverage"])
            )
            self.assertTrue(
                any(
                    call.source == "inventory" and call.destination is None
                    for call in graph.graph["calls"]
                )
            )

    async def test_expressions_profiles_and_unmodeled_apis_remain_unresolved(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            clear_java(target)
            source(
                target,
                "orders",
                """
                class Messaging {
                    KafkaTemplate<String, String> kafka;
                    void publish() { kafka.send(TOPIC, "value"); }
                    @KafkaListener(topics=TOPIC) void listen(String value) {}
                    @KafkaListener(topicPattern=".*") void pattern(String value) {}
                    RabbitTemplate rabbit;
                }
            """,
            )
            source(
                target,
                "payments",
                'class Messaging { @Incoming("events") void consume(String value) {} }',
            )
            config(target, "orders", "spring.kafka.bootstrap-servers=${BROKER}\n")
            config(
                target,
                "payments",
                "%prod.kafka.bootstrap.servers=bus:9092\nmp.messaging.incoming.events.connector=smallrye-kafka\n",
            )
            source(
                target,
                "inventory",
                'class Documentation { String example = """\n@KafkaListener(topics="events")\n@Channel("events") Emitter<String> emitter;\n"""; }',
            )
            examples = target / "inventory/docs"
            examples.mkdir()
            (examples / "Example.java").write_text(
                'class Example { @Incoming("events") void example(String value) {} }'
            )
            model = await captured_model(target)
            self.assertFalse(model.edges)
            self.assertTrue(model.coverage)
            self.assertFalse(any(issue.file.startswith("inventory/") for issue in model.coverage))
            self.assertTrue(any("RabbitTemplate" in issue.detail for issue in model.coverage))

    async def test_custom_factories_and_shadowed_receivers_cannot_invent_edges(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            clear_java(target)
            source(
                target,
                "orders",
                """
                class Messaging {
                    KafkaTemplate<String, String> kafka;
                    void publish(Object kafka) { kafka.send("events", "value"); }
                }
            """,
            )
            source(
                target,
                "payments",
                'class Messaging { @KafkaListener(topics="events") void listen(String value) {} }',
            )
            for service in ("orders", "payments"):
                config(target, service, "spring.kafka.bootstrap-servers=bus:9092\n")
            graph = await extract_topology(target, cache=ExtractionCache(target))
            self.assertFalse(graph.edges)
            self.assertTrue(any("shadowed" in issue.detail for issue in graph.graph["coverage"]))
            source(
                target,
                "orders",
                'class Messaging { KafkaTemplate<String,String> kafka; void publish() { kafka.send("events", "value"); } }',
            )
            source(
                target,
                "orders",
                "class Configuration { ProducerFactory<String,String> custom; }",
                name="Configuration.java",
            )
            graph = await extract_topology(target, cache=ExtractionCache(target))
            self.assertFalse(graph.edges)
            self.assertTrue(any("Custom" in issue.detail for issue in graph.graph["coverage"]))
            (target / "orders/src/main/java/Configuration.java").unlink()
            source(
                target,
                "orders",
                'class Messaging { KafkaTemplate<String,String> kafka; Messaging(KafkaTemplate<String,String> supplied) { this.kafka = supplied; } void publish() { kafka.send("events", "value"); } }',
            )
            graph = await extract_topology(target, cache=ExtractionCache(target))
            self.assertFalse(graph.edges)
            self.assertTrue(any("constructor" in issue.detail for issue in graph.graph["coverage"]))
            source(
                target,
                "orders",
                'class Messaging { KafkaTemplate<String,String> kafka; void publish() { kafka.send("events", "value"); } @Bean KafkaTemplate<String,String> custom() { return suppliedTemplate; } }',
            )
            graph = await extract_topology(target, cache=ExtractionCache(target))
            self.assertFalse(graph.edges)
            self.assertTrue(any("Custom" in issue.detail for issue in graph.graph["coverage"]))
