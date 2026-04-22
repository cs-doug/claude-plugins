---
description: "Fetch open review comments from an ADO PR, optionally run a code review, then fix and auto-resolve selected threads"
argument-hint: "[<pr-url>] [--pr-id <id> --repo <name> --project <name>] [--review] [--no-review] [--all]"
---

# PR Fix Comments

Fetch every open review thread on an Azure DevOps pull request, optionally layer in a fresh AI code review, let you choose which comments to fix, apply the code changes, and auto-resolve each fixed thread — all in one workflow.

## Prerequisites

```bash
pip install -r plugins/engineering/scripts/requirements.txt
export AZURE_DEVOPS_ORG_URL="https://dev.azure.com/your-org"
export AZURE_PERSONAL_ACCESS_TOKEN="your-pat"
export AZURE_DEVOPS_PROJECT="YourProject"   # optional default
```

PAT scopes required: **Code (Read)**, **Pull Request Threads (Read & Write)**.

## Arguments

| Argument | Description |
|----------|-------------|
| `<pr-url>` | Full ADO PR URL — auto-extracts org/project/repo/ID |
| `--pr-id <n>` | PR number (use with `--repo` and `--project`) |
| `--repo <name>` | Repository name |
| `--project <name>` | ADO project name (overrides env var) |
| `--review` | Always run a code review and append new findings (skips the prompt) |
| `--no-review` | Skip the code review step entirely (skips the prompt) |
| `--all` | Fix all open comments without per-comment prompts (non-interactive mode) |

## Step 1: Resolve the PR

Parse `$ARGUMENTS` for a PR URL or explicit `--pr-id`/`--repo`/`--project` flags.

**If a PR URL is provided** → proceed directly to Step 2.

**If no URL and no `--pr-id`** — list PRs:
```bash
python3 plugins/engineering/scripts/ado_pr_review.py list-my-prs
```
Display as a numbered table and ask: "Which PR? (enter number)" — wait for selection.

**If `--pr-id`, `--repo`, `--project` all provided** → use those directly.

## Step 2: Fetch Open Threads

```bash
python3 plugins/engineering/scripts/ado_pr_review.py get-pr-comments --pr-url "$PR_URL"
# or:
python3 plugins/engineering/scripts/ado_pr_review.py get-pr-comments \
  --pr-id "$PR_ID" --repo "$REPO" --project "$PROJECT"
```

Parse the JSON. If `open_thread_count == 0`: respond **"No open review comments on PR #N."** and stop.

## Step 3: Display Open Comment Table

Show all open threads as a numbered list:

```
Open review comments on PR #456 — Add OAuth2 flow (3 open):

#  File                       Line  Author      Comment
1  src/auth/oauth.py            42  Alice Dev   "Token is logged in plain text here — please remove."
2  src/auth/token_store.py      34  Bob Sec     "N+1 query pattern inside this loop — use bulk fetch."
3  (PR-level)                    —  Carol QA    "Missing test for the token expiry edge case."
```

For multi-comment threads (conversation chains), show the **first** comment as the summary; display replies inline when the user views that comment in Step 5.

## Step 4: Optional Code Review

**If `--no-review` flag given** → skip to Step 5.

**If `--review` flag given** → run code review automatically.

**Otherwise** → ask:
```
Run a full AI code review and include new findings? [yes/no]
```

If yes (or `--review`):
```bash
python3 plugins/engineering/scripts/ado_pr_review.py get-pr-diff --pr-url "$PR_URL"
```

Analyze `diff_full` across all 5 dimensions (Security, Correctness, Performance, Code Quality, Test Coverage). Append findings as new entries to the comment list, tagged `[NEW]`:

```
#  File                       Line  Author      Comment
1  src/auth/oauth.py            42  Alice Dev   "Token logged in plain text..."
2  src/auth/token_store.py      34  Bob Sec     "N+1 query pattern..."
3  (PR-level)                    —  Carol QA    "Missing test..."
4  src/auth/oauth.py            88  [NEW] AI    "[CRITICAL] user may be None but accessed..."
5  src/auth/token_store.py      60  [NEW] AI    "[WARNING] Missing docstring on public method."
```

## Step 5: Per-Comment Fix Loop

Iterate through the numbered list in order. For each entry:

**Show the full comment:**
```
──────────────────────────────────────────────────
Comment #1 — src/auth/oauth.py:42 [ACTIVE]
Author: Alice Dev  |  2026-03-21

  "Token is logged in plain text here — logger.info(f'access_token={token}')
   at line 42 will expose tokens in CI logs and monitoring. Please remove."
──────────────────────────────────────────────────

Fix this comment? [yes / skip / stop]
```

**If `--all` flag** → treat every comment as `yes` without prompting.

**Responses:**
- `yes` → go to Fix & Resolve (below)
- `skip` → print `— Skipped` → move to next comment
- `stop` → break loop → go to Step 6

### Fix & Resolve (for each "yes")

1. Read the relevant file using the `Read` tool (use line context from `file_path` + `line`)
2. Understand the change the comment requests
3. Apply a targeted edit with the `Edit` tool — change only what the comment asks for
4. Immediately resolve the thread:
   ```bash
   python3 plugins/engineering/scripts/ado_pr_review.py resolve-thread \
     --thread-id "$THREAD_ID" --pr-id "$PR_ID" \
     --repo "$REPO" --project "$PROJECT"
   ```
5. Report outcome:
   - Success: `✓ Fixed and resolved — thread #N`
   - Resolve failed: `✓ Code fixed — WARNING: could not resolve thread #N in ADO (error: ...)`

**For PR-level comments** (no `file_path`): show full content, ask for fix, apply the edit or note it as manual (e.g., "add a test file"), then resolve the thread.

## Step 6: Final Summary

```
## PR #456 — Comment Resolution Complete

  Fixed & resolved:  2
  Skipped:           1
  Remaining open:    1

  PR: https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456
```

If any thread resolutions failed (code was fixed but ADO resolve call errored), list them explicitly so the user can manually resolve in the ADO UI.

## Error Handling

| Error | Response |
|-------|----------|
| `open_thread_count: 0` | "No open review comments on this PR." → stop |
| `resolve-thread` returns 403 | Apply fix but warn: PAT missing PR Threads (Write) scope |
| File not found when trying to edit | "Cannot find `{file_path}` in working directory — skipping" |
| `get-pr-diff` errors on optional review | "Code review step failed: {error} — continuing with existing threads only" |

## Usage Examples

```bash
# Fix comments from PR URL
/engineering:pr-fix-comments https://dev.azure.com/myorg/proj/_git/repo/pullrequest/456

# Fix with a code review pass included
/engineering:pr-fix-comments --review https://dev.azure.com/myorg/proj/_git/repo/pullrequest/456

# Fix all comments non-interactively (subagent / CI use)
/engineering:pr-fix-comments --all --no-review --pr-id 456 --repo myrepo --project myproject

# List and select a PR, then fix comments
/engineering:pr-fix-comments
```
