"""Energy work the corpus audit found missing, captured from source in one small application.

Each case is a miss the 2026-11-19 corpus-wide audit confirmed: Spring MVC view handlers, Spring
Data Mongo repositories, raw JDBC executions, wildcard-imported HTTP methods, java.util and
repository calls named like RestTemplate methods, and Quarkus OpenAPI-generator servers.
"""

import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.energy.profile import ONE, inventory, operation_profiles
from orchestrator.energy_analysis.analyzer import candidate_flow
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model

SPRING = (
    "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
    "<artifactId>{name}</artifactId><version>1</version><dependencies>"
    "<dependency><groupId>org.springframework.boot</groupId>"
    "<artifactId>spring-boot-starter-web</artifactId><version>3.4.0</version></dependency>"
    "</dependencies></project>"
)
QUARKUS = (
    "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
    "<artifactId>{name}</artifactId><version>1</version><dependencies>"
    "<dependency><groupId>io.quarkus</groupId><artifactId>quarkus-rest-jackson</artifactId>"
    "<version>3.17.0</version></dependency></dependencies></project>"
)
SPEC = """openapi: 3.0.3
info: {title: fights, version: '1'}
paths:
  /api/fights:
    get:
      operationId: getAllFights
      responses: {'200': {description: ok}}
  /api/fights/{id}:
    get:
      operationId: getFight
      parameters: [{name: id, in: path, required: true, schema: {type: string}}]
      responses: {'200': {description: ok}}
"""


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def application(root: Path) -> Path:
    java = "shop/src/main/java/shop/"
    write(
        root,
        {
            "shop/pom.xml": SPRING.format(name="shop"),
            "shop/src/main/resources/application.properties": "spring.application.name=shop\n",
            java + "Item.java": "package shop;\nclass Item { String id; }\n",
            java + "ItemRepository.java": (
                "package shop;\nimport org.springframework.data.mongodb.repository.MongoRepository;\n"
                "interface ItemRepository extends MongoRepository<Item, String> {}\n"
            ),
            java + "PageController.java": (
                "package shop;\nimport org.springframework.stereotype.Controller;\n"
                "import org.springframework.web.bind.annotation.GetMapping;\n"
                "import org.springframework.web.bind.annotation.ModelAttribute;\n"
                "import java.util.List;\n"
                "@Controller\nclass PageController {\n  private ItemRepository items;\n"
                '  @ModelAttribute("count")\n  long count() {\n    return items.count();\n  }\n'
                '  @GetMapping("/items.html")\n  String page(List<Item> added) {\n    items.findAll();\n'
                "    added.forEach(item -> items.save(item));\n"
                '    return "items";\n  }\n}\n'
            ),
            java + "Ledger.java": (
                "package shop;\nimport java.sql.Connection;\nimport java.util.HashMap;\n"
                "import java.util.Map;\nimport org.springframework.http.*;\n"
                "import io.agroal.api.AgroalDataSource;\nimport io.jsonwebtoken.Claims;\n"
                "import org.keycloak.adapters.springsecurity.client.KeycloakRestTemplate;\n"
                "import org.springframework.web.client.RestTemplate;\n"
                "import org.springframework.web.bind.annotation.GetMapping;\n"
                "import org.springframework.web.bind.annotation.RestController;\n"
                "@RestController\nclass Ledger {\n  private Connection connection;\n"
                "  private RestTemplate rest;\n  private ItemRepository items;\n"
                "  private AgroalDataSource pool;\n  private Claims claims;\n"
                "  private KeycloakRestTemplate keycloak;\n"
                '  @GetMapping("/ledger")\n  String total() throws Exception {\n'
                "    Map<String, Object> model = new HashMap<>();\n"
                '    model.put("a", 1);\n    items.delete(new Item());\n'
                '    new HashMap<String, Object>() {{ put("b", 2); }};\n'
                '    try (var statement = connection.prepareStatement("select 1")) {\n'
                "      statement.executeQuery();\n    }\n"
                "    var conn = pool.getConnection();\n"
                '    var update = conn.prepareStatement("update item set id = 1");\n'
                "    update.executeUpdate();\n"
                '    claims.put("role", "admin");\n'
                '    keycloak.put("http://fights/api/fights", "x");\n'
                '    rest.exchange("http://fights/api/fights", HttpMethod.GET, null, String.class);\n'
                '    return "ok";\n  }\n}\n'
            ),
            "fights/pom.xml": QUARKUS.format(name="fights"),
            "fights/src/main/resources/application.properties": (
                "quarkus.application.name=fights\n"
                "quarkus.openapi.generator.server.spec=openapi.yml\n"
                "quarkus.openapi.generator.server.base-package=fights.api\n"
            ),
            "fights/src/main/resources/openapi/openapi.yml": SPEC,
            "fights/src/main/java/fights/Fight.java": (
                "package fights;\nimport io.quarkus.hibernate.orm.panache.PanacheEntity;\n"
                "public class Fight extends PanacheEntity {\n"
                "  static long total() { return count(); }\n}\n"
            ),
            "fights/src/main/java/fights/FightRepository.java": (
                "package fights;\nimport io.quarkus.hibernate.orm.panache.PanacheRepository;\n"
                "public class FightRepository implements PanacheRepository<Fight> {\n"
                '  long purge(String id) { return delete("id", id); }\n}\n'
            ),
            "fights/src/main/java/fights/FightResource.java": (
                "package fights;\nimport fights.api.resources.FightsResource;\nimport java.util.List;\n"
                "public class FightResource implements FightsResource {\n"
                "  public List<Fight> getAllFights() { Fight.total(); return Fight.listAll(); }\n"
                "  public Fight getFight(String id) { return Fight.findById(Long.valueOf(id)); }\n}\n"
            ),
        },
    )
    return root


class EnergyInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_misses_are_profiled_from_source(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            model = await captured_model(application(Path(directory).resolve()))
        found = inventory(candidate_flow(model))
        shop, fights = found["shop"], found["fights"]

        routes = {(e["method"], e["path"]) for e in shop["endpoints"]}
        # The view handler is profiled for energy; source API endpoints never include it.
        self.assertIn(("GET", "/items.html"), routes)
        self.assertEqual(len([e for e in shop["endpoints"] if e["path"] == "/items.html"]), 1)
        self.assertNotIn("/items.html", {p for e in model.java.endpoints for p in e.paths})
        accesses = [(a["file"].rsplit("/", 1)[1], a["kind"]) for a in shop["data_access"]]
        self.assertIn(("PageController.java", "repository"), accesses)  # MongoRepository
        # executeQuery on a java.sql `var` statement, and executeUpdate on one prepared from an
        # unresolvable Agroal connection.
        self.assertEqual(accesses.count(("Ledger.java", "jdbc")), 2)
        self.assertTrue(all(a["reached"] for a in shop["data_access"]))
        calls = sorted((c["call"], c["method"], c["destination"]) for c in shop["http_calls"])
        # HttpMethod.GET under `import org.springframework.http.*`. Map.put, a double-brace put,
        # repository.delete and Claims.put are not HTTP; an unresolved KeycloakRestTemplate is.
        self.assertEqual(calls, [("exchange", "GET", "fights"), ("put", "PUT", "")])

        page = operation_profiles(candidate_flow(model))[("shop", "GET", "/items.html")]
        # count() via @ModelAttribute and findAll() once, save() once per element: 2 + n.
        self.assertEqual(page.demand["shop"].data_accesses, Counter({0: 2, 1: 1}))
        self.assertFalse(any("forEach" in m.calls for m in model.java.source_methods))
        self.assertEqual(
            {(i.file.rsplit("/", 1)[1], i.name) for i in model.java.iterations},
            {("PageController.java", "save")},
        )
        self.assertNotIn("save", {loop.name for loop in model.java.loops})

        generated = {(e["method"], e["path"]) for e in fights["endpoints"]}
        self.assertEqual(generated, {("GET", "/api/fights"), ("GET", "/api/fights/{id}")})
        kinds = sorted(a["kind"] for a in fights["data_access"])
        # count() inside the entity, listAll() and findById() through the entity type.
        self.assertEqual(kinds, ["panache", "panache", "panache"])
        self.assertTrue(
            all(a["reached"] for a in fights["data_access"] if "Repository" not in a["file"])
        )
        # delete(...) inside a Panache repository is the repository's own method, not HTTP.
        self.assertEqual(fights["http_calls"], [])


def remote_application(root: Path) -> Path:
    """Quarkus fights calls a Java gRPC provider and emits to stats; Spring shop sends to billing."""
    q = "src/main/java/"
    write(
        root,
        {
            "fights/pom.xml": QUARKUS.format(name="fights"),
            "fights/src/main/resources/application.properties": (
                "quarkus.application.name=fights\nmp.messaging.outgoing.fights.topic=fight-events\n"
            ),
            "fights/" + q + "fights/FightResource.java": (
                "package fights;\nimport io.quarkus.grpc.GrpcClient;\n"
                "import io.smallrye.reactive.messaging.MutinyEmitter;\n"
                "import org.eclipse.microprofile.reactive.messaging.Channel;\n"
                "import jakarta.ws.rs.*;\nimport locations.grpc.Locations;\n"
                '@Path("/fights")\npublic class FightResource {\n  private final Locations locations;\n'
                "  private final MutinyEmitter<String> emitter;\n"
                '  public FightResource(@GrpcClient("locations") Locations locations,\n'
                '      @Channel("fights") MutinyEmitter<String> emitter) {\n'
                "    this.locations = locations;\n    this.emitter = emitter;\n  }\n"
                "  @POST\n  public String fight() {\n    locations.getRandomLocation(null);\n"
                '    java.util.Optional.of("f").ifPresent(this.emitter::sendAndForget);\n'
                '    return "ok";\n  }\n}\n'
            ),
            "locations/pom.xml": QUARKUS.format(name="locations"),
            "locations/src/main/resources/application.properties": "quarkus.application.name=locations\n",
            "locations/" + q + "locations/Place.java": (
                "package locations;\nimport io.quarkus.hibernate.orm.panache.PanacheEntity;\n"
                "public class Place extends PanacheEntity {}\n"
            ),
            "locations/" + q + "locations/LocationService.java": (
                "package locations;\nimport io.quarkus.grpc.GrpcService;\n"
                "import locations.grpc.Locations;\n"
                "@GrpcService\npublic class LocationService implements Locations {\n"
                "  public Object getRandomLocation(Object request) { return Place.count(); }\n}\n"
            ),
            "stats/pom.xml": QUARKUS.format(name="stats"),
            "stats/src/main/resources/application.properties": (
                "quarkus.application.name=stats\nmp.messaging.incoming.events.topic=fight-events\n"
            ),
            "stats/" + q + "stats/Stats.java": (
                "package stats;\nimport org.eclipse.microprofile.reactive.messaging.Incoming;\n"
                'public class Stats {\n  static final String EVENTS = "events";\n'
                "  @Incoming(EVENTS)\n  public void on(String fight) {\n    int total = 1;\n"
                "    total++;\n  }\n}\n"
            ),
            "shop/pom.xml": SPRING.format(name="shop"),
            "shop/src/main/resources/application.properties": "spring.application.name=shop\n",
            "shop/" + q + "shop/Orders.java": (
                "package shop;\nimport org.springframework.kafka.core.KafkaTemplate;\n"
                "import org.springframework.web.bind.annotation.PostMapping;\n"
                "import org.springframework.web.bind.annotation.RestController;\n"
                "@RestController\nclass Orders {\n  private final KafkaTemplate<String, String> kafka;\n"
                "  Orders(KafkaTemplate<String, String> kafka) { this.kafka = kafka; }\n"
                '  @PostMapping("/orders")\n  String order() {\n'
                '    kafka.send(Topics.ORDERS, "o");\n    return "ok";\n  }\n}\n'
            ),
            "shop/" + q + "shop/Topics.java": (
                'package shop;\nfinal class Topics {\n  static final String ORDERS = "orders";\n}\n'
            ),
            "billing/pom.xml": SPRING.format(name="billing"),
            "billing/src/main/resources/application.properties": "spring.application.name=billing\n",
            "billing/" + q + "billing/Billing.java": (
                "package billing;\nimport org.springframework.kafka.annotation.KafkaListener;\n"
                'class Billing {\n  @KafkaListener(topics = "orders")\n  void bill(String order) {\n'
                "    int sum = 0;\n    sum++;\n  }\n}\n"
            ),
        },
    )
    return root


class EnergyRemoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_grpc_calls_and_message_sends_reach_their_handlers(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            model = await captured_model(remote_application(Path(directory).resolve()))
        profiles = operation_profiles(candidate_flow(model))
        fight = profiles[("fights", "POST", "/fights")]
        self.assertEqual(
            fight.demand["locations"].requests["GRPC Locations/getRandomLocation"], ONE
        )
        # The provider's Panache count() runs once per fight.
        self.assertEqual(fight.demand["locations"].data_accesses, ONE)
        # A method-reference send on a constructor-injected @Channel emitter; the topic comes
        # from both sides' configuration, the receiving channel from a constant.
        self.assertEqual(fight.demand["stats"].requests["async message fight-events"], ONE)
        self.assertEqual(fight.demand["stats"].work, Counter({0: 2}))
        order = profiles[("shop", "POST", "/orders")]
        self.assertEqual(order.demand["billing"].requests["async message orders"], ONE)
        self.assertEqual(fight.coverage + order.coverage, ())
        # Energy-only: shared messaging facts keep refusing constructor-injected producers.
        self.assertFalse(any(m.role == "producer" and not m.limits for m in model.java.messages))
