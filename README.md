# Maze: Zero-Execution Validation Orchestrator

## Introduction
Microservice-based applications rely on cross-service correctness to communicate, which simultaneously introduces challenges in energy efficiency and security. Currently, issues like schema mismatches, dependency cycles, and high-energy calling patterns are typically only detectable after startup and execution of the complete application.

Maze addresses this by proposing a paradigm shift: a **static, zero-execution validation** of cross-service correctness, energy efficiency, and security, designed to be integrated directly into CI/CD pipelines. This approach aims to provide developers with fast, effective feedback without the overhead of dynamic execution.

## Features (Implemented)
The project currently implements a unified static pipeline using `semgrep` for AST and source code analysis. It provides an orchestration engine with several validators analyzing microservices without executing them:

- **Contract Analysis**: 
  - Validates API versioning
  - OpenAPI and JSON schema compliance
  - gRPC schema correctness
  - Detects CRUDy service anti-patterns
- **Graph Analysis**: 
  - Detects cyclic dependencies
  - Identifies message chains
  - Highlights hub-like dependencies
- **Infrastructure Analysis**: 
  - Identifies hardcoded endpoints
  - Detects shared libraries
  - Flags shared persistency issues

## Installation
Ensure you have Python 3.13+ installed.

Install the project and its dependencies (including `semgrep`):
```bash
pip install .
```

## Usage
Run the orchestrator by pointing it to a target repository/directory to scan:
```bash
python main.py --target /path/to/project --all
```

### Command-Line Options:
- `--target`, `-t` : Target directory to scan (Required)
- `--infra`, `-i`  : Run Infrastructure Analysis validators
- `--contract`, `-c` : Run Contract Analysis validators
- `--graph`, `-g`  : Run Graph Analysis validators
- `--all`, `-a`    : Run all validators
- `--no-color`     : Disable colored output

## Architecture
The orchestration engine evaluates the codebase against static analysis rules located in the `orchestrator/rules` directory. It uses `semgrep` under the hood to perform structural and semantic code searches, producing a comprehensive validation report that highlights critical errors and warnings directly within the CI/CD pipeline.
