import os
import asyncio
import json
from pathlib import Path

async def main():
    mock_dir = Path("/mock_test_2")
    mock_dir.mkdir(parents=True, exist_ok=True)

    java_openapi = """
import org.eclipse.microprofile.openapi.annotations.servers.Server;
import org.eclipse.microprofile.openapi.annotations.Operation;
import org.eclipse.microprofile.openapi.annotations.responses.APIResponse;

@Server(url = "http://localhost:8080", description = "Local server")
public class ApiResource {
    @Operation(summary = "Get data", description = "Test localhost")
    @APIResponse(description = "Returns http://127.0.0.1 or localhost")
    public void getData() {
        String test = "http://10.10.10.10:8080"; // true positive
    }
}
"""
    (mock_dir / "ApiResource2.java").write_text(java_openapi)

    target_dir = str(mock_dir.absolute())
    rules_path = str(Path("/path/to/PycharmProjects/Maze/orchestrator/rules/infra-rules.yml").absolute())

    cmd = [
        "/path/to/Library/Python/3.9/bin/semgrep", "scan", 
        "--config", rules_path, 
        "--json", 
        "--quiet",
        target_dir
    ]
    
    env = os.environ.copy()
    env["PATH"] = f"/path/to/Library/Python/3.9/bin:{env.get('PATH', '')}"

    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env
    )
    
    stdout, stderr = await process.communicate()
    print("STDOUT:")
    print(stdout.decode())

if __name__ == "__main__":
    asyncio.run(main())
