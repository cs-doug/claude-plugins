---
description: "Review an Azure DevOps PR with multi-agent analysis, then post line-level comments"
argument-hint: "[<pr-url>] [--pr-id <id> --repo <name> --project <name>] [--focus security|performance|quality] [--aspects comments|tests|errors|types|code|simplify|all]"
---

# PR Review

Perform a complete AI-powered code review on an Azure DevOps pull request using multiple specialized agents, then post precise line-level comments with user confirmation.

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
| `--focus <dim>` | Apply extra scrutiny to a dimension: `security`, `performance`, or `quality` |
| `--aspects <list>` | Comma-separated agent aspects to run: `comments`, `tests`, `errors`, `types`, `code`, `simplify`, `all` (default: `all`) |

## Step 1: Resolve the PR

Parse `$ARGUMENTS` for a PR URL or explicit `--pr-id`/`--repo`/`--project` flags.

**If a PR URL is provided** (e.g. `https://dev.azure.com/org/proj/_git/repo/pullrequest/456`):
→ Proceed directly to Step 2 with that URL.

**If no URL and no `--pr-id`** — list PRs assigned to the current user:
```bash
python3 plugins/engineering/scripts/ado_pr_review.py list-my-prs
```
Parse the JSON output. If `total_prs` is 0, respond: "No active PRs found where you are a reviewer." and stop.

Display the PR list as a numbered table:
```
#  Title                          Repo        Source Branch      Target   Age
1  Add OAuth2 flow (#456)         myrepo      feature/oauth2  →  main     2d
2  Fix rate limiter bug (#457)    api-svc     fix/rate-limit  →  main     5h
```

Ask the user: "Which PR would you like to review? (enter number)" — wait for their selection. Extract the selected PR's `repo`, `project`, `pr_id`, and `url`.

**If `--pr-id`, `--repo`, `--project` are all provided** → use those directly.

## Step 2: Fetch PR Diff + Pre-flight Eligibility

Set the work directory: `WORK_DIR=/tmp/pr_review_${PR_ID}`

Run the diff command (use `--pr-url` when available):

```bash
# Preferred — when PR URL is known:
python3 plugins/engineering/scripts/ado_pr_review.py get-pr-diff \
  --pr-url "$PR_URL" --work-dir "$WORK_DIR"

# Fallback — with explicit coordinates:
python3 plugins/engineering/scripts/ado_pr_review.py get-pr-diff \
  --pr-id "$PR_ID" \
  --repo "$REPO" \
  --project "$PROJECT" \
  --work-dir "$WORK_DIR"
```

Parse the JSON output.
- If `errors` is non-empty and `diff_full` is empty: clean up `$WORK_DIR` and stop.
- If `errors` is non-empty but `diff_full` is present: note the errors (e.g. truncation) and continue.
- If `truncated` is true: add a note in the review summary that the diff was truncated at 200KB and some files may not be reviewed.

**Pre-flight eligibility check** — stop early (print reason and clean up `$WORK_DIR`) if any of:
- `pr.is_draft == true` → "PR #N is a draft — skipping review."
- `pr.pr_status` is `"abandoned"` or `"completed"` → "PR #N is closed — skipping review."
- `pr.my_vote` is `10` (approved) or `5` (approved with suggestions) → ask: "You already approved PR #N. Re-review anyway? [yes/no]" — stop if no.
- `pr.title` matches (case-insensitive): `[WIP]`, `[DO NOT MERGE]`, `WIP:`, `chore: bump`, `dependabot`, `automated` → "PR appears automated or WIP — skipping review."

## Step 2.5: CLAUDE.md Discovery

Find guidelines files relevant to the changed files:

```bash
python3 plugins/engineering/scripts/ado_pr_review.py discover-claude-md \
  --work-dir "$WORK_DIR" \
  --file-paths $(echo "$CHANGED_FILES" | tr '\n' ' ')
```

Where `$CHANGED_FILES` is the list of `path` values from the `files` array returned in Step 2.

Store the returned `claude_md_files` list. If non-empty, display: "Found N CLAUDE.md file(s): [paths]". Pass this list to each agent so they can reference project rules when scoring confidence.

## Step 2.6: Git History Context

Fetch commit history for changed files (uses the clone from Step 2):

```bash
python3 plugins/engineering/scripts/ado_pr_review.py get-git-context \
  --work-dir "$WORK_DIR" \
  --file-paths $(echo "$CHANGED_FILES" | tr '\n' ' ')
```

Store the returned `history` array. Display the summary line (e.g. "4 files analyzed, 2 bug-related commits in history"). Pass to agents to flag files with a history of bug-fix commits.

## Step 2.7: Prior PR Comments

Fetch review threads from recent completed PRs on the same target branch:

```bash
python3 plugins/engineering/scripts/ado_pr_review.py get-prior-pr-comments \
  --pr-id "$PR_ID" --repo "$REPO" --project "$PROJECT"
```

Store the returned `related_prs` array. Display: "Found N related closed PRs with review history". Pass to agents to detect repeated patterns that reviewers have flagged before.

## Step 3: Summarize PR Context

Display a clean summary before starting the review:

```
## PR #456 — Add OAuth2 flow
Author:  Alice Dev <alice@company.com>
Branch:  feature/oauth2 → main
Created: 2026-03-20

Files changed (4):
  M  src/auth/oauth.py          (+25 / -5)
  A  src/auth/token_store.py    (+80 / -0)
  M  tests/test_auth.py         (+15 / -3)
  D  src/auth/basic_auth.py     (+0  / -120)

Skipping: [none]
```

Automatically skip (exclude from review, note in summary):
- Binary files (no diff content)
- Generated/lock files: `package-lock.json`, `yarn.lock`, `*.min.js`, `*.pb.go`, `*.generated.*`, `go.sum`

## Step 4: Determine Applicable Agents

Parse `--aspects` (default: `all`). If `--focus <dim>` is provided, add it as an emphasis hint passed to every agent.

Select agents based on what changed in the PR:

| Condition | Agent |
|-----------|-------|
| Always | **code-reviewer** — general quality, CLAUDE.md compliance, security |
| Test files changed (`test_*.py`, `*.test.ts`, `*.spec.*`) | **pr-test-analyzer** |
| Comments or docs added/modified | **comment-analyzer** |
| Error handling blocks changed (`try/catch`, `except`, `.catch(`) | **silent-failure-hunter** |
| New types, interfaces, or data models added | **type-design-analyzer** |
| `--aspects simplify` or `all` (as a final pass) | **code-simplifier** |

Display: "Running N agents: [list]"

## Step 5: Launch Review Agents

Pass the following context to every agent invocation:
- **diff_full** — the unified diff from Step 2 (agents analyze `+` lines; use context lines for flow analysis)
- **CLAUDE.md paths** from Step 2.5 (agents read applicable files before analyzing each changed file)
- **git history** from Step 2.6 (flags fragile files with bug-fix commit history)
- **prior PR threads** from Step 2.7 (detects repeated reviewer patterns)
- **--focus hint** if provided (agent applies extra scrutiny to that dimension)

Run agents **sequentially** by default (each report complete before the next). If the user passed `--aspects all parallel`, launch all agents simultaneously.

### Agent Responsibilities

**code-reviewer** — security (always, never skip), correctness, performance, CLAUDE.md compliance:
- Hardcoded credentials, logging of sensitive data, missing auth/authz checks, injection via string interpolation
- Null/None dereference, missing `await`, swallowed errors, API contract violations
- N+1 queries, synchronous blocking I/O in async handlers, missing pagination
- CLAUDE.md rule violations; recurrence of prior PR thread patterns

**pr-test-analyzer** — test coverage:
- New source files with no corresponding test file
- New functions or methods with zero test coverage visible in the diff
- New error/exception paths with no test asserting the error case

**comment-analyzer** — comment accuracy and maintainability:
- Comments that contradict what the code actually does (comment rot)
- Missing docstrings on new public functions, classes, or REST endpoints
- Non-obvious logic blocks with no explanatory comment

**silent-failure-hunter** — error handling:
- `except`/`catch` blocks that swallow exceptions without logging or re-raising
- Error paths that return empty/null instead of propagating failure
- Missing error logging in critical paths

**type-design-analyzer** — type design (only when new types/interfaces added):
- Types that leak internal implementation details
- Missing invariant enforcement at construction time
- Overly permissive types that allow invalid states

**code-simplifier** — polish pass (runs last):
- Functions exceeding ~30 lines with multiple distinct concerns
- Duplicated logic that should be extracted into a shared helper
- Complex conditionals that can be simplified

## Step 6: Aggregate Results with Confidence Filter

After all agents complete, collect every issue and assign a confidence score 0–100. **Drop any issue scoring below 80.**

**Scoring rubric:**

| Score | Meaning |
|-------|---------|
| 0–24 | False positive — pre-existing, or doesn't survive scrutiny |
| 25–49 | Possible but unverifiable — stylistic concern not in CLAUDE.md |
| 50–74 | Real but minor — low frequency or limited impact |
| 75–89 | Verified — likely to occur in practice, important |
| 90–100 | Definitive — directly confirmed, high-frequency, critical |

**Adjustments:**
- `+15` if the issue explicitly violates a CLAUDE.md rule from Step 2.5
- `+10` if a prior PR comment (Step 2.7) flagged the same pattern on this file
- `+10` if the file has 3+ bug-fix commits in git history (Step 2.6)
- `-20` if the issue is on a line **not** modified in this PR (pre-existing)
- `-10` if purely stylistic with no CLAUDE.md backing

**If zero issues survive the filter**, output:
> "No issues found above the 80-confidence threshold. Reviewed by N agents: [list]."
Then skip to Step 9.

## Step 7: Generate Structured Review

Output the review using only issues that survived the confidence filter, in this exact format:

```
## Code Review: PR #456 — Add OAuth2 flow

**Author:** Alice Dev  |  **Branch:** feature/oauth2 → main  |  **4 files changed**
**Agents:** code-reviewer, pr-test-analyzer, silent-failure-hunter

---

### CRITICAL — Must Fix Before Merge

- **[src/auth/oauth.py:42]** `Security` [code-reviewer] — Token logged in plain text.
  `logger.info(f'access_token={token}')` at line 42 will expose tokens in CI logs and monitoring systems.
  **Fix:** Remove this log line entirely, or replace with `logger.info("OAuth token acquired")`.

- **[src/auth/oauth.py:88]** `Correctness` [code-reviewer] — `user` may be `None` but accessed without null check.
  `get_user_by_id()` can return `None` (line 85), but line 88 accesses `user.email` unconditionally.
  **Fix:** Add `if user is None: raise HTTPException(status_code=404, detail="User not found")` after line 85.

---

### WARNING — Strongly Recommended

- **[src/auth/token_store.py:34]** `Performance` [code-reviewer] — N+1 query pattern.
  `get_permission(user_id)` is called inside the `for user_id in user_ids` loop at line 34.
  **Fix:** Replace with `get_permissions_bulk(user_ids)` and look up in a dict, reducing N queries to 1.

- **[src/auth/token_store.py:0]** `Tests` [pr-test-analyzer] — No test file found for `token_store.py`.
  **Fix:** Add `tests/test_token_store.py` covering storage, retrieval, and expiry logic.

---

### SUGGESTION — Recommended Improvements

- **[src/auth/oauth.py:15]** `Quality` [code-simplifier] — `handle_callback()` is 72 lines with 3 distinct concerns.
  **Fix:** Extract token exchange (lines 20–35) and session creation (lines 55–68) into separate private functions.

---

### NIT — Optional

- **[tests/test_auth.py:8]** `Quality` [comment-analyzer] — Test name `test_flow` is too vague to communicate intent.
  **Fix:** Rename to `test_oauth_callback_sets_session_cookie_on_valid_code`.

---

### Skipped Files
- (none)

---

### Overall Recommendation: **REQUEST CHANGES**
2 critical issues must be resolved before this can be merged.
Test coverage for `src/auth/token_store.py` appears absent — add tests for the token storage and expiry logic.
```

If no findings: conclude with `### Overall Recommendation: APPROVE — no issues found.`

## Step 8: Human-in-the-Loop

Ask the user explicitly (do not proceed without a response):

```
Found N findings (X critical, Y warnings, Z suggestions, W nits).

Post comments to PR #456?
  [1] Yes — post all N comments
  [2] Critical + warnings only (X+Y comments)
  [3] Critical only (X comments)
  [4] No — keep review local, don't post
```

Wait for user response. Map responses to a filter:
- `1` or `yes` or `all` → include all severity levels
- `2` → include `critical` and `warning` only
- `3` → include `critical` only
- `4` or `no` or `skip` → stop here, do not post anything

## Step 9: Post Comments

Build the filtered comments list. Write it to a temp file using the Write tool:

File path: `/tmp/pr_review_comments_${PR_ID}.json`

Format:
```json
{
  "pr_id": 456,
  "repo": "myrepo",
  "project": "myproject",
  "overall_status": "request_changes",
  "comments": [
    {
      "file_path": "src/auth/oauth.py",
      "line": 42,
      "line_end": 42,
      "side": "right",
      "severity": "critical",
      "category": "security",
      "content": "Token logged in plain text. logger.info(f'access_token={token}') at line 42 will expose tokens in CI logs. Fix: remove this log line or replace with logger.info(\"OAuth token acquired\")."
    },
    {
      "file_path": null,
      "line": null,
      "line_end": null,
      "side": null,
      "severity": "info",
      "category": "overall",
      "content": "2 critical issues must be resolved before merge. Test coverage for src/auth/token_store.py appears absent."
    }
  ]
}
```

**Line number guidance:** Use the line number in the **head/new file** (right side) for all added or modified lines. For deletions, use `"side": "left"`. Derive line numbers from `@@` hunk headers in the unified diff — `@@ -old_start,count +new_start,count @@` tells you the new file line starts at `new_start`.

**overall_status** values: `"approve"`, `"approve_with_suggestions"`, `"request_changes"`.

Then run:
```bash
python3 plugins/engineering/scripts/ado_pr_review.py add-comments \
  --pr-id "$PR_ID" \
  --repo "$REPO" \
  --project "$PROJECT" \
  --comments-file "/tmp/pr_review_comments_${PR_ID}.json"
```

Parse the output. Note any failures.

## Step 10: Final Summary + Cleanup

```
## Review Complete — PR #456

  Agents run:       code-reviewer, pr-test-analyzer, silent-failure-hunter
  Comments posted:  4 of 5
  Failed:           1 (src/auth/oauth.py:42 — line not in diff range)
  Overall:          REQUEST CHANGES
  CLAUDE.md rules checked: 2 file(s)
  Git history: 4 files analyzed, 1 bug-related commit found
  Prior PR threads reviewed: 3 related PRs

  PR link: https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456
```

If any comments failed, list the file:line and suggest the user manually add them in the ADO UI.

Clean up the clone directory:
```bash
rm -rf "$WORK_DIR"
```

## Error Handling Reference

| Error | Response |
|-------|----------|
| `list-my-prs` returns `total_prs: 0` | "No active PRs found where you are a reviewer." |
| `get-pr-diff` has empty `diff_full` and non-empty `errors` | Report the error; stop |
| `diff_full` truncated | Note in review summary: "Diff truncated at 200KB — review may be incomplete" |
| `add-comments` returns 403 error | "PAT is missing Code (Read) or Pull Request Threads (Read+Write) scopes. Update your PAT and retry." |
| PR URL cannot be parsed | "Cannot parse PR URL. Please provide `--pr-id`, `--repo`, and `--project` explicitly." |
| Binary-only PR (all files have no diff) | "This PR contains only binary file changes. No code review performed." |

## Usage Examples

```bash
# Full multi-agent review from PR URL
/engineering:pr-review https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456

# Review by explicit coordinates
/engineering:pr-review --pr-id 456 --repo myrepo --project myproject

# Security-focused review
/engineering:pr-review --focus security https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/789

# Run only test and error-handling agents
/engineering:pr-review --aspects tests,errors https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456

# List and select a PR, then run full review
/engineering:pr-review
```
