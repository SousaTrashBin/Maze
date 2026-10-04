import asyncio
import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from orchestrator.logical_analysis.contract_analysis.grpc_schema import (
    GrpcSchemaValidator,
)


async def test_validator():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_dir:
        os.makedirs(os.path.join(tmp_dir, "src", "test", "proto"))

        # Test 4: In src/test/proto
        with open(
            os.path.join(tmp_dir, "src", "test", "proto", "test_schema.proto"), "w"
        ) as f:
            f.write('syntax = "proto2";\n')  # Should have violations if not ignored

        current_dir = os.getcwd()
        os.chdir(tmp_dir)
        try:
            validator = GrpcSchemaValidator()
            # Run on relative 'src'
            res = await validator.validate("src")
            print(f"Violations found: {len(res['violations'])}")
            for v in res["violations"]:
                print(f"{v['file']}: {v['issue']}")
        finally:
            os.chdir(current_dir)


asyncio.run(test_validator())
