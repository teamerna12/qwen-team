# Dashboard tools

Use **Search** to find recent runs or QA evidence; selecting a QA result opens that attempt in the right panel. Search only reads recent local metadata and reports. Use **Tools → Local code search** for literal matching in tracked files under the repository shown in Settings. Code search uses the installed Git CLI, not network access or a model.

**Tools → Manual integrations** lists optional integrations separately. They do not run automatically or receive task prompts, repository files, or run logs. A user must enter the precise lookup fields and confirm every outbound lookup. GitHub reads need an explicitly enabled connector, the optional Python MCP SDK, and a fine-grained read-only credential supplied on the server, never in the UI. Web search is disabled unless an operator opts in and supplies the supported local SearXNG instance; SearXNG can send the supplied words onward to its configured engines. Do not use internal company text as a web query.

`FindTool` discovers tools already present in the local model runner. It respects the read-only tool list and does not make integrations callable in a model turn.

The Tools icon is from Tabler Icons v3.36.1; license: [third_party/tabler-icons/LICENSE](third_party/tabler-icons/LICENSE).

## Optional Planner search of public GitHub repositories

In Settings → Public GitHub search, enter public keywords and explicitly approve them for the next run. During planning, Qwen may call `SearchPublicGitHub` with no arguments. The only outbound request uses the exact approved keywords (normalized spaces), plus a fixed public-only filter, sent to the official GitHub repository search API without a token. No files, prompts, model-generated keywords, account credentials, code retrieval, cloning, or repository writes are part of this tool. It returns at most five repositories (public links and minimal metadata), does not fetch their contents, and reuses one response if the tool is called again. It is off by default, is cleared after an accepted run, and does not send again when a run is resumed. Public API rate limits apply. The existing GitHub MCP and SearXNG integrations are separate.


## Reviewed Draft PR publishing in the dashboard

Dashboard runs with GitHub publishing enabled still stop after making their local commit. Use Changes to inspect the exact diff and record a decision. Recording Approve does not send anything to GitHub. A separate Publish reviewed draft action is required, and the run rechecks the recorded approval, unchanged branch/worktree and GitHub origin before any write. GitHub publishing remains off by default. The existing direct CLI workflow is separate from dashboard approval.


## Local diagnostics and Cloud Codex patches

Performance displays current Windows and NVIDIA measurements with up to 60 seconds of history while open. Preflight Doctor checks selected model availability, a conservative memory lower bound, and the configured test runner. It does not install dependencies or guarantee that a context size fits.

The Repository setting identifies the working Git repository. New run worktrees live under its .qwen-team/worktrees directory on separate branches; Git metadata stays protected. Review the right-hand Changes and Timeline & QA tabs before publishing.

When Cloud Codex is explicitly enabled, Qwen uses the existing ChatGPT sign-in and configured machine proxy. It sends only bounded, allowlisted tracked UTF-8 files from the run, rejecting sensitive filenames, detected secrets, symlinks, and oversized inputs. Codex proposes a structured patch without workspace write access. Qwen applies only changes bound to the original file snapshot; supported existing text files only. Post-Codex tests require an approved local Docker image and run without network. A failed, empty, or out-of-scope patch does not pass validation. Only opt in for source you may share with ChatGPT.
