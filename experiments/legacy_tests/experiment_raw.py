import os
import asyncio
import json
from pathlib import Path

async def main():
    target_dir = str(Path("/mock_test").absolute())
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
