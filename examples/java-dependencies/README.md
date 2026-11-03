# Project-local Java source dependencies

JavaParser resolves source declarations owned by each service and library modules
referenced by that service's statically declared project dependencies. Shared
library source aids type resolution without becoming a separate deployed service
or being reported as another service's call sites.

MAZE does not resolve remote target dependencies or consume target JARs, class
directories, dependency manifests, or generated build outputs. Maven/Gradle files
are read as declarations. Unavailable external types and unsupported effective
build configuration remain explicit coverage limits.

Run the normal source scan; no dependency-preparation command is required.
MAZE's own analyzer dependencies remain checksum-pinned tooling installed by
`make setup`.
