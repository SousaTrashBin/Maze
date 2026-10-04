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
        test_dir = os.path.join(tmp_dir, "src", "test", "proto")
        os.makedirs(test_dir)

        with open(os.path.join(test_dir, "ignored.proto"), "w") as f:
            f.write("")

        current_dir = os.getcwd()
        os.chdir(tmp_dir)
        try:
            validator = GrpcSchemaValidator()
            # Pass relative path 'src/test/proto'
            res = await validator.validate("src/test/proto")
            print("Violations with relative path:", len(res["violations"]))

            # Pass absolute path
            res2 = await validator.validate(os.path.abspath("src/test/proto"))
            print("Violations with absolute path:", len(res2["violations"]))
        finally:
            os.chdir(current_dir)


asyncio.run(test_validator())
