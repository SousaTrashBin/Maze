# Deferred direct-client resilience sources

Spring Cloud OpenFeign 4.3.0 / Feign 13.6 and Quarkus 3.32.2 source fragments
retain the original bounded direct-client research cases. No sample is built or
executed. The original wobbly predicate required explicitly disabled response
timeout and circuit breaker; missing guards/overrides were unknown. Parallel
operations have separate identities; the unknown case omits WAIT and customized
clients abstain. These describe research scope, not whole-program resilience.

The microFreshener detector and its evaluation manifest are retired. Source-only
resilience fact extraction and its [regression tests](../../../integration/communication/test_resilience.py)
remain deferred research capability. They add no registered logical check,
normal report or CI decision. Do not recreate runtime pilots to use these files.
