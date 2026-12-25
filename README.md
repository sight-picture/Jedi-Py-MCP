# Jedi-Py-MCP

[![CI](https://github.com/sight-picture/Jedi-Py-MCP/actions/workflows/ci.yml/badge.svg)](https://github.com/sight-picture/Jedi-Py-MCP/actions/workflows/ci.yml)

Production-oriented Python MCP server for code analysis and refactoring, combining three backends behind bounded tool profiles.

| Backend | Role |
|---------|------|
| Pyright | Semantic analysis, references, diagnostics, definitions, call hierarchy |
| Jedi | Fallback analysis for dynamic or weakly typed code |
| rope | Edit generation and refactoring-safe file mutations |

**109-tool catalog** across analysis, navigation, refactoring, search, metrics, history, and utilities. Default `refactoring` profile advertises 76; read-only `analysis` profile advertises 57. Full table: [`docs/tool-reference.md`](docs/tool-reference.md); source map: [`ai_docs/architecture.md`](ai_docs/architecture.md).

## Documentation

| Audience | Start here |
|----------|------------|
| **Humans** | [`docs/`](docs/README.md) -- setup, usage, tool reference, troubleshooting |
| **AI agents** | [`ai_docs/README.md`](ai_docs/README.md) -- routing index for agent-facing docs |
| **Session bootstrap** | [`AGENTS.md`](AGENTS.md) -- canonical read order for AI sessions |

## Quick Start

```powershell
python -m pip install -e ".[dev]"
python -P -m python_refactor_mcp C:\path\to\python\project
```

- Full installation, build, and MCP client configuration: [`docs/setup.md`](docs/setup.md)

## Development

```powershell
just ci    # run full local CI gate (lint, type check, test)
just --list  # see all available recipes
```

- Development setup: [`docs/setup.md`](docs/setup.md) · Merge-gate requirements: [`CI_POLICY.md`](CI_POLICY.md)

## Privacy Policy

Python Refactor MCP runs locally with no telemetry. When `intent_search` finds candidates, it checks the configured local Ollama service's model inventory with `GET /api/tags` over numeric loopback HTTP. If the requested local model is installed, the MCP server sends the query, bounded candidate source excerpts and candidate identifiers to that same service for ranking. Ollama runs as a separate process with behavior governed by its own configuration.

- Full policy: [`PRIVACY.md`](PRIVACY.md)

## Support

- **Issues:** https://github.com/sight-picture/Jedi-Py-MCP/issues
