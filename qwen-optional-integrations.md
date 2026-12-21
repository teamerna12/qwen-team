# Optional integrations

Local project / Run search and tool discovery do not make network requests. External lookup tools are disabled by default and are for manual use. Selecting a tool or typing into its form does not send data. Use only after organizational approval, and only when the exact user-entered arguments are safe to disclose. No external lookup is wired into the model's tool loop.

## GitHub MCP (read only)

Install the official MCP Python SDK from requirements-mcp.txt into the dashboard's approved Python environment if needed. With a fine-grained GitHub token restricted to approved repositories and read-only access to Issues and Pull Requests, provide QWEN_GITHUB_MCP_TOKEN and set QWEN_GITHUB_MCP_ENABLED=1 in the dashboard process environment. Do not put credentials in this repository, prompts or the browser. The adapter only calls the official fixed GitHub MCP read-only endpoint for a single Issue or PR by number, using the read-only header and an exact allowlist. The token's scope is a separate boundary; never use a write-capable or broad token.

Official documentation: https://github.com/github/github-mcp-server/blob/main/docs/remote-server.md

## Public web search (optional)

Provide an approved, separately installed SearXNG service listening only on 127.0.0.1:8888, configured for JSON, and set QWEN_SEARXNG_ENABLED=1. No service is installed or started automatically. SearXNG forwards search terms to its configured upstream engines. Enter only a public query: never paste internal code, file paths, project names, credentials or logs. The dashboard only lists returned text and URLs; it does not fetch result pages.

Official documentation: https://docs.searxng.org/dev/search_api.html
