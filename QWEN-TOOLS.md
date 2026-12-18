# Dashboard tools

Use **Search** to find recent runs or QA evidence; selecting a QA result opens that attempt in the right panel. Search only reads recent local metadata and reports. Use **Tools → Local code search** for literal matching in tracked files under the repository shown in Settings. Code search uses the installed Git CLI, not network access or a model.

**Tools → Manual integrations** lists optional integrations separately. They do not run automatically or receive task prompts, repository files, or run logs. A user must enter the precise lookup fields and confirm every outbound lookup. GitHub reads need an explicitly enabled connector, the optional Python MCP SDK, and a fine-grained read-only credential supplied on the server, never in the UI. Web search is disabled unless an operator opts in and supplies the supported local SearXNG instance; SearXNG can send the supplied words onward to its configured engines. Do not use internal company text as a web query.

\`FindTool\` discovers tools already present in the local model runner. It respects the read-only tool list and does not make integrations callable in a model turn.

The Tools icon is from Tabler Icons v3.36.1; license: [third_party/tabler-icons/LICENSE](third_party/tabler-icons/LICENSE).
