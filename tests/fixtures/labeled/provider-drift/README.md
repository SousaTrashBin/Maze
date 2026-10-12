# Provider operation drift regression corpus

Twelve hand-labeled Spring/Quarkus source-fragment cases compare current provider declarations with current documentation. Labels follow literal annotations and manually selected specifications, not analyzer output. Agreement and parameter-name controls accompany undocumented operations, method and prefix mismatches, and constrained route templates.

Only positive supported generated declarations warn. Declared-only operations remain coverage gaps. All cases retain generation limits; zero findings do not establish complete agreement or runtime behavior. These fragments are not representative applications or dynamic ground truth. Target bodies must never execute.

Run the existing evaluator with `--manifest tests/fixtures/labeled/provider-drift/manifest.json`; add `--compare-integrations` to retain native, Code2DFD, AutoOAS and combined preparations. Native/Code2DFD variants explicitly skip without generated evidence and are unevaluated, not missed detections.
