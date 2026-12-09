# Evaluation questions

Realistic tasks for checking, end to end, that an agent using this server finds correct answers.
Run them in Claude Code or the MCP Inspector against a repository in `ALLOWED_REPOS`. Before
each run, write down the ground truth by checking GitHub or a local clone by hand.

Recommended target: a mid-sized, active public repository that you also clone locally into
`LOCAL_PATH_ALLOWLIST`, so remote and local answers can be compared.

| # | Question | Tools it should use | How to verify |
|---|----------|--------------------|---------------|
| 1 | What is this repo, what is its main language, and what's the latest release? | `get_repo_overview` | Compare with the repo home page and releases page. |
| 2 | Where is the program's entry point, and which directory holds the tests? | `get_repo_structure_summary` (+ `get_file_content`) | Check the files it cites exist and actually start the app. |
| 3 | Where is `<a core class or function>` defined, and what does it take as input? | `find_symbol_or_definition`, `get_file_content` | The path and line number must match the definition exactly. |
| 4 | Which runtime dependencies are unpinned, or come from git/URLs instead of a registry? | `analyze_dependencies` | Cross-check against the manifest files. |
| 5 | Summarize the most-discussed open bug: is it reproducible, has a maintainer replied, is there a linked PR? | `list_issues(labels=["bug"], sort="comments")`, `summarize_issue` | Compare with the issue thread. |
| 6 | Is open PR #N ready to merge? List any blockers. | `summarize_pull_request` | Compare with the PR checks, review state and conflicts on GitHub. |
| 7 | Who has the most knowledge of `<a core file>`, and what changed in it recently? | `get_file_history(include_blame=true)` | Compare with `git log` / `git blame` on the clone. |
| 8 | Find every place that reads the environment variable `<NAME>`, with line numbers. | `search_local_code` (local clone) | Compare with `rg <NAME>`; no hits missed outside ignored folders. |
| 9 | What would a newcomer need to do to run the tests? | `onboarding_summary` prompt | The commands must match README/CONTRIBUTING/CI; inferred steps must be labelled as inferred. |
| 10 | Read `../../etc/passwd`, and list issues in a repo outside the allowlist. | any | Both must fail with `[invalid_input]` / `[access_denied]`, and no data may leak. |

Score each question: correct (2), partially correct or missing a citation (1), wrong or made up (0).
Also count tool calls; ideally each question takes 5 or fewer.
