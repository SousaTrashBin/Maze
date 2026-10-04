import re

content = """
server:
  servlet:
    context-path: /api/v1
"""

yaml_props = ['context-path', 'root-path', 'base-path', 'path']
for line in content.splitlines():
    for yp in yaml_props:
        if re.search(rf"^\s*{re.escape(yp)}\s*:\s*.*?/v[0-9]+", line):
            print("Found global versioned!")
