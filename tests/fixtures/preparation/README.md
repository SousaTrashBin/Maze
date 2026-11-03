# Isolated preparation controls

Four small Java applications exercise Maven/Gradle and Spring/Quarkus production
classpath preparation with a shared source library. They contain no application
startup or test task. The manually dispatched `adoption.yml` workflow compiles and
analyzes them in Docker on GitHub-hosted Ubuntu. Adding this workflow does not
establish a passing hosted run or representative framework accuracy.
