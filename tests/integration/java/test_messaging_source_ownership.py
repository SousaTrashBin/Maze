"""Messaging facts require qualified source declarations and owned send receivers."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.source import source_identity as fingerprint
from orchestrator.core.tooling.toolchain import tool_command

MP = "org.eclipse.microprofile.reactive.messaging"
KAFKA = "org.springframework.kafka"


class MessagingSourceOwnershipTests(unittest.TestCase):
    def facts(self, source: str, config: str = "") -> dict:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            java = root / "src/main/java/example/Messaging.java"
            java.parent.mkdir(parents=True)
            java.write_text("package example;\n" + source)
            if config:
                properties = root / "src/main/resources/application.properties"
                properties.parent.mkdir(parents=True)
                properties.write_text(config)
            before = fingerprint(root)
            result = subprocess.run(
                (*tool_command("javaparser"), str(root)),
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )
            self.assertEqual(fingerprint(root), before)
            self.assertEqual(list(root.rglob("*.class")), [])
            return json.loads(result.stdout)

    def bindings(self, facts: dict) -> set[tuple[str, str, tuple[str, ...]]]:
        return {
            (row["framework"], row["role"], tuple(row["names"]))
            for row in facts["messages"]
            if row["names"] is not None and not row["limits"]
        }

    def test_spring_listener_and_field_sends_have_qualified_source_owners(self):
        facts = self.facts(
            f"import {KAFKA}.core.KafkaTemplate;\n"
            f"import {KAFKA}.annotation.KafkaListener;\n"
            "class Messaging { KafkaTemplate<String,String> kafka;\n"
            'void publish() { kafka.send("events", "value"); this.kafka.sendDefault("value"); }\n'
            '@KafkaListener(topics={"acks", "errors"}) void consume(String value) {} }'
        )
        self.assertEqual(
            self.bindings(facts),
            {
                ("spring", "producer", ("events",)),
                ("spring", "producer", ("@default",)),
                ("spring", "consumer", ("acks", "errors")),
            },
        )
        self.assertEqual(facts["endpoints"], [])

    def test_quarkus_only_used_emitters_and_annotated_methods_produce_facts(self):
        facts = self.facts(
            f"import {MP}.Channel; import {MP}.Emitter;\n"
            "import io.smallrye.reactive.messaging.MutinyEmitter;\n"
            f"import {MP}.Incoming; import {MP}.Outgoing;\n"
            'class Messaging { @Channel("events") Emitter<String> used;\n'
            '@jakarta.inject.Inject @Channel("mutiny") MutinyEmitter<String> mutiny;\n'
            '@Channel("unused") Emitter<String> unused;\n'
            'void publish() { used.send("value"); this.mutiny.send("value"); }\n'
            '@Incoming("in") @Outgoing("out") String consume(String value) { return value; } }'
        )
        self.assertEqual(
            self.bindings(facts),
            {
                ("quarkus", "producer", ("events",)),
                ("quarkus", "producer", ("mutiny",)),
                ("quarkus", "consumer", ("in",)),
                ("quarkus", "producer", ("out",)),
            },
        )
        self.assertEqual(facts["endpoints"], [])
        event = next(row for row in facts["messages"] if row["names"] == ["events"])
        self.assertEqual(event["line"], 8)

    def test_unused_channel_declaration_and_configuration_do_not_produce(self):
        facts = self.facts(
            f'class Messaging {{ @{MP}.Channel("events") {MP}.Emitter<String> emitter; }}',
            "mp.messaging.outgoing.events.connector=smallrye-kafka\n"
            "mp.messaging.outgoing.events.topic=events\nkafka.bootstrap.servers=bus:9092\n",
        )
        self.assertEqual(facts["messages"], [])
        self.assertEqual(self.bindings(facts), set())

    def test_same_names_in_fake_namespaces_do_not_supply_framework_evidence(self):
        facts = self.facts(
            "import fake.KafkaTemplate; import fake.KafkaListener; import fake.Channel;\n"
            "import fake.Emitter; import fake.MutinyEmitter; import fake.Incoming; import fake.Outgoing;\n"
            'class Messaging { KafkaTemplate<String,String> kafka; @Channel("events") Emitter<String> emitter;\n'
            '@Channel("mutiny") MutinyEmitter<String> mutiny;\n'
            'void publish() { kafka.send("events", "value"); emitter.send("value"); mutiny.send("value"); }\n'
            '@KafkaListener(topics="events") @Incoming("in") @Outgoing("out") void consume(String value) {} }'
        )
        self.assertEqual(facts["messages"], [])

    def test_local_same_name_declarations_do_not_inherit_imported_ownership(self):
        facts = self.facts(
            f"import {MP}.Channel; import {MP}.Emitter;\n"
            "@interface Channel { String value(); } interface Emitter<T> { void send(T value); }\n"
            'class Messaging { @Channel("events") Emitter<String> emitter; void publish() { emitter.send("value"); } }'
        )
        self.assertEqual(self.bindings(facts), set())

    def test_qualified_channel_does_not_make_a_fake_emitter_a_producer(self):
        facts = self.facts(
            f'class Messaging {{ @{MP}.Channel("events") fake.Emitter<String> emitter; '
            'void publish() { emitter.send("value"); } }'
        )
        self.assertEqual(self.bindings(facts), set())
        self.assertTrue(any(row["limits"] for row in facts["messages"]))

    def test_mutable_escaping_or_custom_emitter_injection_remains_unknown(self):
        cases = (
            ('@Channel("events") Emitter<String> emitter = supplied;', 'emitter.send("value");'),
            (
                '@Channel("events") Emitter<String> emitter;',
                'emitter = supplied; emitter.send("value");',
            ),
            (
                '@Channel("events") Emitter<String> emitter;',
                'take(emitter); emitter.send("value");',
            ),
            (
                '@Channel("events") Emitter<String> emitter;',
                'take(this.emitter); this.emitter.send("value");',
            ),
            (
                '@jakarta.inject.Named("custom") @Channel("events") Emitter<String> emitter;',
                'emitter.send("value");',
            ),
            (
                '@fake.Qualifier @Channel("events") Emitter<String> emitter;',
                'emitter.send("value");',
            ),
            ('@Channel("events") static Emitter<String> emitter;', 'emitter.send("value");'),
        )
        for field, body in cases:
            with self.subTest(field=field, body=body):
                facts = self.facts(
                    f"import {MP}.Channel; import {MP}.Emitter;\n"
                    f"class Messaging {{ {field} void publish() {{ {body} }} }}"
                )
                self.assertEqual(self.bindings(facts), set())
                self.assertTrue(any(row["limits"] for row in facts["messages"]))
                self.assertTrue(all(row["names"] is None for row in facts["messages"]))

    def test_local_parameter_and_shadowed_receivers_cannot_borrow_field_channels(self):
        bodies = (
            'void publish(Emitter<String> emitter) { emitter.send("value"); }',
            'void publish() { Emitter<String> emitter = supplied; emitter.send("value"); }',
            'void publish(Object emitter) { emitter.send("value"); }',
        )
        for body in bodies:
            with self.subTest(body=body):
                facts = self.facts(
                    f"import {MP}.Channel; import {MP}.Emitter;\n"
                    f'class Messaging {{ @Channel("events") Emitter<String> emitter; {body} }}'
                )
                self.assertEqual(self.bindings(facts), set())
                self.assertTrue(any(row["limits"] for row in facts["messages"]))
                self.assertTrue(all(row["names"] is None for row in facts["messages"]))

    def test_spring_mutable_custom_and_local_template_bindings_are_not_topics(self):
        cases = (
            (
                "KafkaTemplate<String,String> kafka = supplied;",
                'void publish() { kafka.send("events", "value"); }',
            ),
            (
                "KafkaTemplate<String,String> kafka;",
                'void publish() { kafka = supplied; kafka.send("events", "value"); }',
            ),
            (
                '@org.springframework.beans.factory.annotation.Qualifier("custom") KafkaTemplate<String,String> kafka;',
                'void publish() { kafka.send("events", "value"); }',
            ),
            (
                "KafkaTemplate<String,String> kafka;",
                'void publish() { take(kafka); kafka.send("events", "value"); }',
            ),
            (
                "KafkaTemplate<String,String> kafka;",
                'void publish(Object kafka) { kafka.send("events", "value"); }',
            ),
            (
                "",
                'void publish() { KafkaTemplate<String,String> kafka = supplied; kafka.send("events", "value"); }',
            ),
        )
        for field, body in cases:
            with self.subTest(field=field, body=body):
                facts = self.facts(
                    f"import {KAFKA}.core.KafkaTemplate;\nclass Messaging {{ {field} {body} }}"
                )
                self.assertEqual(self.bindings(facts), set())
                self.assertTrue(any(row["limits"] for row in facts["messages"]))
                self.assertTrue(all(row["names"] is None for row in facts["messages"]))

    def test_invalid_or_unmodeled_send_overloads_do_not_supply_channel_names(self):
        for source in (
            f'class Messaging {{ @{MP}.Channel("events") {MP}.Emitter<String> emitter; void publish() {{ emitter.send(); }} }}',
            f"class Messaging {{ {KAFKA}.core.KafkaTemplate<String,String> kafka; void publish() {{ kafka.sendDefault(); }} }}",
            f'class Messaging {{ {KAFKA}.core.KafkaTemplate<String,String> kafka; void publish() {{ kafka.send("events"); }} }}',
        ):
            with self.subTest(source=source):
                facts = self.facts(source)
                self.assertEqual(self.bindings(facts), set())
                self.assertTrue(any(row["limits"] for row in facts["messages"]))

    def test_actual_unsupported_listeners_and_custom_factories_keep_coverage(self):
        facts = self.facts(
            f"class Messaging {{ {KAFKA}.core.ProducerFactory<String,String> custom;\n"
            '@org.springframework.amqp.rabbit.annotation.RabbitListener(queues="events") void receive(String value) {} }'
        )
        self.assertEqual(self.bindings(facts), set())
        self.assertTrue(
            any("Custom Kafka" in limit for row in facts["messages"] for limit in row["limits"])
        )
        self.assertTrue(
            any("RabbitListener" in limit for row in facts["messages"] for limit in row["limits"])
        )
        fake = self.facts(
            'class Messaging { fake.ProducerFactory<String,String> custom; @fake.RabbitListener(queues="events") void receive(String value) {} }'
        )
        self.assertEqual(fake["messages"], [])
