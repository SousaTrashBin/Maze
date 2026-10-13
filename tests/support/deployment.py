"""Explicit deployment selection fixtures."""

import json
from pathlib import Path


def manifest(root: Path, *, framework="quarkus", environment=None, routes=None):
    directory = root / "consumer/src/main/resources"
    directory.mkdir(parents=True, exist_ok=True)
    (root / "provider").mkdir(exist_ok=True)
    config = directory / "application.properties"
    if not config.exists():
        config.write_text("peer/mp-rest/url=${PEER_URL:http://provider:8080/api}\n")
    source = root / "deployment.yaml"
    source.write_text("selected: prod\n")
    data = {
        "schema_version": 1,
        "name": "compose-prod",
        "sources": ["deployment.yaml"],
        "services": [
            {
                "root": "consumer",
                "framework": framework,
                "profile": "prod",
                "config_files": [config.relative_to(root).as_posix()],
                "environment": environment or {},
            },
            {
                "root": "provider",
                "framework": framework,
                "profile": "prod",
                "config_files": ["provider/application.properties"],
                "environment": {},
            },
        ],
        "routes": routes or [],
    }
    (root / "provider/application.properties").write_text("quarkus.application.name=provider\n")
    path = root / "maze-context.json"
    path.write_text(json.dumps(data))
    return path, data
