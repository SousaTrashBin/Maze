"""Run the production ingestion boundary in isolated source tests."""

from pathlib import Path

from orchestrator.core.application import ApplicationModel


async def captured_model(
    target: Path,
    baseline: Path | None = None,
    *,
    deployment_context: Path | None = None,
) -> ApplicationModel:
    from orchestrator.pipeline.ingestion import build_application_model

    return await build_application_model(target, baseline, deployment_context=deployment_context)
