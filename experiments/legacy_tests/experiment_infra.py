import os
from pathlib import Path
import asyncio

from orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints import HardcodedEndpointsValidator

async def main():
    mock_dir = Path("/mock_test")
    mock_dir.mkdir(parents=True, exist_ok=True)

    # 1. Quarkus @ConfigProperty
    java_code = """
import org.eclipse.microprofile.config.inject.ConfigProperty;

public class MyConfig {
    @ConfigProperty(name = "my.service.url", defaultValue = "http://localhost:8080")
    String serviceUrl;
    
    @ConfigProperty(defaultValue = "192.168.1.1")
    String ipAddress;
    
    // Should be caught
    String hardcoded = "http://10.0.0.1:9090";
}
"""
    (mock_dir / "MyConfig.java").write_text(java_code)

    # 2. YAML files with colons
    yaml_code = """
server:
  url: http://localhost:8080
  
another:
  host: "192.168.1.2"
  
nested:
  key: localhost
  
with_env:
  url: http://${HOST:localhost}:8080
  
# Should not catch openapi urls without false positives if it's not a generic file but let's test YAML anyway
"""
    (mock_dir / "config.yml").write_text(yaml_code)

    # 3. OpenAPI annotations
    java_openapi = """
import org.eclipse.microprofile.openapi.annotations.servers.Server;
import org.eclipse.microprofile.openapi.annotations.Operation;

@Server(url = "http://localhost:8080", description = "Local server")
public class ApiResource {
    @Operation(summary = "Get data", description = "Test localhost")
    public void getData() {
        // Should be caught ideally, but let's see what semgrep does
        String test = "http://10.10.10.10:8080"; 
    }
}
"""
    (mock_dir / "ApiResource.java").write_text(java_openapi)

    validator = HardcodedEndpointsValidator()
    result = await validator.validate(str(mock_dir))
    
    import json
    print(json.dumps(result.to_dict(), indent=2))

if __name__ == "__main__":
    asyncio.run(main())
