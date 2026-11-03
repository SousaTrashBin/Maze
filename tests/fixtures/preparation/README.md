# Static build-declaration and ownership fixtures

Four Maven/Gradle Spring/Quarkus source trees retain application markers, build
declarations and a shared source library. The directory name is historical:
current tests read declarations/owned sources without compiling them, resolving
target dependencies, running build hooks or starting services.

The Spring Maven tree is reused by [single-application pipeline tests](../../integration/pipeline/test_single_application.py)
and [Kubernetes context tests](../../integration/contracts/test_kubernetes_inputs.py).
Copy fixtures into isolated temporary directories before modifying them in tests.
Target binaries/classpaths are not analysis inputs. See the current
[source-only adoption guide](../../../examples/development/adoption.md).
