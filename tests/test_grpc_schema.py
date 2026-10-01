import asyncio
import os
import sys

# Add project root to sys.path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from orchestrator.logical_analysis.contract_analysis.grpc_schema import (
    GrpcSchemaValidator,
)


async def test_validator():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp_dir:
        # Create src/main/proto
        os.makedirs(os.path.join(tmp_dir, "src", "main", "proto"))
        # Create src/test/proto
        os.makedirs(os.path.join(tmp_dir, "src", "test", "proto"))

        # File 1: all good, double quotes
        with open(
            os.path.join(tmp_dir, "src", "main", "proto", "good1.proto"), "w"
        ) as f:
            f.write("""
            syntax = "proto3";
            package com.example;
            option java_package = "com.example.proto";
            """)

        # File 2: all good, single quotes
        with open(
            os.path.join(tmp_dir, "src", "main", "proto", "good2.proto"), "w"
        ) as f:
            f.write("""
            syntax = 'proto3';
            package com.example;
            option java_package = 'com.example.proto';
            """)

        # File 3: hidden in comments (should fail)
        with open(
            os.path.join(tmp_dir, "src", "main", "proto", "bad1.proto"), "w"
        ) as f:
            f.write("""
            // syntax = "proto3";
            /* package com.example; */
            // option java_package = "com.example.proto";
            """)

        # File 4: in src/test/proto (should be ignored, even if bad)
        with open(
            os.path.join(tmp_dir, "src", "test", "proto", "ignored.proto"), "w"
        ) as f:
            f.write("""
            """)

        validator = GrpcSchemaValidator()
        res = await validator.validate(tmp_dir)
        print("Violations:", len(res["violations"]))
        for v in res["violations"]:
            print(f"{v['file']}: {v['issue']}")


asyncio.run(test_validator())
