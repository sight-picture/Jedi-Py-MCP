# Privacy Policy

**Effective date:** 2026-03-27

## Overview

Python Refactor MCP (python-refactor-mcp) performs Python code analysis and refactoring on your machine. The MCP server sends no telemetry and performs no analytics or usage tracking.

## Data Processing

The server reads Python source files within your workspace. File modifications occur only when you explicitly opt in via the `apply=True` parameter on refactoring tools.

## Local Ollama Ranking

When `intent_search` finds candidates, the MCP server checks the configured local Ollama service's installed model inventory with `GET /api/tags`. This request uses numeric loopback HTTP and carries no query or candidate source. If the requested local model is installed, the MCP server sends `POST /api/chat` to the same service. This ranking request includes your query, bounded candidate source and declaration excerpts, and candidate identifiers such as candidate IDs, symbol and container names, and workspace-relative file paths.

Ollama runs as a separate process with behavior governed by its own configuration.

## Contact

If you have questions about this privacy policy, open an issue at:
https://github.com/sight-picture/Jedi-Py-MCP/issues
