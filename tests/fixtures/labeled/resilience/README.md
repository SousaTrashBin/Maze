# Direct-client resilience cases

Spring Cloud OpenFeign 4.3.0 / Feign 13.6 and Quarkus 3.32.2 source fragments. No sample is built or executed. Wobbly warnings require explicitly disabled response timeout and circuit breaker; missing guards and omitted overrides are unknown. Parallel operations share a destination but have separate identities. The unknown case omits WAIT; customized clients abstain. Labels concern the bounded direct-client model, not whole-program resilience.
