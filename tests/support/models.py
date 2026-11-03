"""Small captured models for checks that do not need source extraction."""

from dataclasses import replace
from typing import Any

from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.protobuf import ProtoBundle


def application_model(**changes: Any) -> ApplicationModel:
    return replace(
        ApplicationModel(
            services=(),
            calls=(),
            contracts=(),
            modules=(),
            rest=RestExtraction(()),
            protobuf=ProtoBundle((), (), False),
        ),
        **changes,
    )
