---
description: "Review an Azure DevOps pull request: fetch diff via git, analyze code across 5 dimensions, post line-level comments"
argument-hint: "[<pr-url>] [--pr-id <id> --repo <name> --project <name>] [--focus security|performance|quality]"
---

# PR Review

Perform a complete AI-powered code review on an Azure DevOps pull request, then post precise line-level comments with user confirmation.

## Prerequisites

```bash
pip install -r scripts/requirements.txt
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
| `--focus <dim>` | Emphasize a dimension: `security`, `performance`, or `quality` |

## Step 1: Resolve the PR

Parse `$ARGUMENTS` for a PR URL or explicit `--pr-id`/`--repo`/`--project` flags.

**If a PR URL is provided** (e.g. `https://dev.azure.com/org/proj/_git/repo/pullrequest/456`):
→ Proceed directly to Step 2 with that URL.

**If no URL and no `--pr-id`** — list PRs assigned to the current user:
```bash
python3 scripts/ado_pr_review.py list-my-prs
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
python3 scripts/ado_pr_review.py get-pr-diff \
  --pr-url "$PR_URL" --work-dir "$WORK_DIR"

# Fallback — with explicit coordinates:
python3 scripts/ado_pr_review.py get-pr-diff \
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
python3 scripts/ado_pr_review.py discover-claude-md \
  --work-dir "$WORK_DIR" \
  --file-paths $(echo "$CHANGED_FILES" | tr '\n' ' ')
```

Where `$CHANGED_FILES` is the list of `path` values from the `files` array returned in Step 2.

Store the returned `claude_md_files` list. If non-empty, display: "Found N CLAUDE.md file(s): [paths]". Pass this list to the analysis step so each review dimension can reference project rules when scoring confidence.

## Step 2.6: Git History Context

Fetch commit history for changed files (uses the clone from Step 2):

```bash
python3 scripts/ado_pr_review.py get-git-context \
  --work-dir "$WORK_DIR" \
  --file-paths $(echo "$CHANGED_FILES" | tr '\n' ' ')
```

Store the returned `history` array. Display the summary line (e.g. "4 files analyzed, 2 bug-related commits in history"). Pass to the analysis step to flag files with a history of bug-fix commits.

## Step 2.7: Prior PR Comments

Fetch review threads from recent completed PRs on the same target branch:

```bash
python3 scripts/ado_pr_review.py get-prior-pr-comments \
  --pr-id "$PR_ID" --repo "$REPO" --project "$PROJECT"
```

Store the returned `related_prs` array. Display: "Found N related closed PRs with review history". Pass to the analysis step to detect repeated patterns that reviewers have flagged before.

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

## Step 4: Code Review Analysis

Analyze `diff_full` from the JSON. Focus on lines starting with `+` (newly added code) in the unified diff; use context lines (`space` prefix) for correctness and flow analysis.

For each non-skipped changed file, apply all five core dimensions plus the two context-enriched dimensions. If `--focus <dim>` was given, apply extra scrutiny to that dimension but still check security unconditionally.

**Before analyzing each file**, load any applicable CLAUDE.md files from Step 2.5. If the file's directory (or a parent) has a CLAUDE.md, read it first — explicit rules in CLAUDE.md are ground truth for that dimension.

### Security (always check — never skip)
- Hardcoded credentials, tokens, passwords, or API keys in new lines
- Logging of sensitive data: tokens, PII, passwords, session IDs (look for `log`, `print`, `logger`, `console.log`)
- Missing input validation on new endpoint parameters or request fields
- Missing auth/authz checks on new route handlers (`@router`, `@app.route`, `router.get`, etc.)
- SQL/NoSQL injection via string concatenation or f-string interpolation in queries
- Use of `eval()`, `exec()`, `pickle.loads()`, or similar on untrusted input

### Correctness
- Null/None/undefined dereference on values that could be absent (missing `.get()`, no null check)
- Off-by-one in loop bounds, slice indices, or pagination calculations
- Missing `await` on async calls in Python (async def), JavaScript/TypeScript (Promise)
- Error paths that catch exceptions and return nothing or log only (swallowed errors)
- API contract violations: wrong types, missing required fields, wrong HTTP status codes

### Performance
- N+1 query: a database/API call inside a `for`/`while` loop
- Synchronous blocking I/O in an async handler (`open()`, `requests.get()` without async)
- Endpoints returning all records from a collection without limit/offset pagination
- Unbounded in-memory data accumulation in loops

### Code Quality
- Duplicated logic that appears in 2+ places and should be a shared function
- Functions exceeding ~30 lines with multiple distinct concerns
- Missing docstrings on new public functions, classes, or REST endpoints
- Non-obvious logic block with no explanatory comment

### Test Coverage
- New source files with no corresponding test file
- New functions or methods with zero test coverage visible in the diff
- New error/exception paths with no test asserting the error case

### Git History Analysis (uses Step 2.6 data)
For each changed file, check the `history` data:
- Files with 3+ bug-fix commits in recent history are fragile — apply extra scrutiny and note the pattern.
- If the changed lines were recently added by a different author than the PR author, verify the change is intentional and correct (potential context mismatch).

### CLAUDE.md Compliance (uses Step 2.5 data)
For each issue found, check whether the relevant CLAUDE.md explicitly rules on it:
- If a CLAUDE.md rule directly applies → note which file/rule it violates.
- If prior PR threads (Step 2.7) flagged the same pattern on this file → note the recurrence.

## Step 4.5: Confidence Scoring and Filtering

For every issue collected across all dimensions, assign a confidence score 0–100, then **drop any issue scoring below 80**.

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
- `-20` if the issue is on a line **not** modified in this PR (pre-existing)
- `-10` if purely stylistic with no CLAUDE.md backing

**If zero issues survive the filter**, output:
> "No issues found above the 80-confidence threshold. Reviewed: security, correctness, performance, code quality, test coverage, git history, and CLAUDE.md compliance."
Then skip to Step 8.

## Step 5: Generate Structured Review

Output the review using only issues that survived the confidence filter (Step 4.5), in this exact format:

```
## Code Review: PR #456 — Add OAuth2 flow

**Author:** Alice Dev  |  **Branch:** feature/oauth2 → main  |  **4 files changed**

---

### CRITICAL — Must Fix Before Merge

- **[src/auth/oauth.py:42]** `Security` — Token logged in plain text.
  `logger.info(f'access_token={token}')` at line 42 will expose tokens in CI logs and monitoring systems.
  **Fix:** Remove this log line entirely, or replace with `logger.info("OAuth token acquired")`.

- **[src/auth/oauth.py:88]** `Correctness` — `user` may be `None` but accessed without null check.
  `get_user_by_id()` can return `None` (line 85), but line 88 accesses `user.email` unconditionally.
  **Fix:** Add `if user is None: raise HTTPException(status_code=404, detail="User not found")` after line 85.

---

### WARNING — Strongly Recommended

- **[src/auth/token_store.py:34]** `Performance` — N+1 query pattern.
  `get_permission(user_id)` is called inside the `for user_id in user_ids` loop at line 34.
  **Fix:** Replace with `get_permissions_bulk(user_ids)` and look up in a dict, reducing N queries to 1.

---

### SUGGESTION — Recommended Improvements

- **[src/auth/oauth.py:15]** `Quality` — `handle_callback()` is 72 lines with 3 distinct concerns.
  **Fix:** Extract token exchange (lines 20–35) and session creation (lines 55–68) into separate private functions.

---

### NIT — Optional

- **[tests/test_auth.py:8]** `Quality` — Test name `test_flow` is too vague to communicate intent.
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

## Step 6: Human-in-the-Loop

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

## Step 7: Post Comments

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
python3 scripts/ado_pr_review.py add-comments \
  --pr-id "$PR_ID" \
  --repo "$REPO" \
  --project "$PROJECT" \
  --comments-file "/tmp/pr_review_comments_${PR_ID}.json"
```

Parse the output. Note any failures.

## Step 8: Final Summary + Cleanup

```
## Review Complete — PR #456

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
# Full review from PR URL
/engineering:pr-review https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456

# Review by explicit coordinates
/engineering:pr-review --pr-id 456 --repo myrepo --project myproject

# Security-focused review
/engineering:pr-review --focus security https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/789

# List and select a PR
/engineering:pr-review
```
