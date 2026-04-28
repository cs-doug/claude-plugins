---
description: "Review an Azure DevOps PR with multi-agent analysis, then post precise inline line-level comments"
argument-hint: "[<pr-url>] [--pr-id <id> --repo <name> --project <name>] [--focus security|performance|quality] [--aspects comments|tests|errors|types|code|simplify|all] [--sequential]"
---

# PR Review

Perform a complete AI-powered code review on an Azure DevOps pull request using multiple specialized agents running in parallel, then post precise inline line-level comments with user confirmation.

## Prerequisites

```bash
pip install -r plugins/engineering/scripts/requirements.txt
export AZURE_DEVOPS_ORG_URL="https://dev.azure.com/your-org"
export AZURE_PERSONAL_ACCESS_TOKEN="your-pat"
export AZURE_DEVOPS_PROJECT="YourProject"   # optional default
```

PAT scopes required: **Code (Read)**, **Pull Request Threads (Read & Write)**.

**Environment auto-sourcing:** If `AZURE_PERSONAL_ACCESS_TOKEN` is not set, attempt to source it automatically before failing:
```bash
if [ -z "$AZURE_PERSONAL_ACCESS_TOKEN" ]; then
  source ~/.zshrc 2>/dev/null || source ~/.bashrc 2>/dev/null
fi
```
If still missing after sourcing, print the exact export commands needed and stop.

## Arguments

| Argument | Description |
|----------|-------------|
| `<pr-url>` | Full ADO PR URL — auto-extracts org/project/repo/ID |
| `--pr-id <n>` | PR number (use with `--repo` and `--project`) |
| `--repo <name>` | Repository name |
| `--project <name>` | ADO project name (overrides env var) |
| `--focus <dim>` | Apply extra scrutiny to a dimension: `security`, `performance`, or `quality` |
| `--aspects <list>` | Comma-separated agent aspects to run: `comments`, `tests`, `errors`, `types`, `code`, `simplify`, `all` (default: `all`) |
| `--sequential` | Run agents one at a time instead of in parallel (default: parallel) |

## Step 0: Resolve Script Path + Env Vars

Before any other step, resolve the helper script location and validate environment:

```python
import os, subprocess, sys, shlex

# 1. Resolve script path — check plugin cache first, fall back to repo-relative
import glob
candidates = glob.glob(os.path.expanduser(
    "~/.claude/plugins/cache/*/engineering/*/scripts/ado_pr_review.py"
))
ADO_SCRIPT = max(candidates, key=os.path.getmtime) if candidates else "plugins/engineering/scripts/ado_pr_review.py"

if not os.path.exists(ADO_SCRIPT):
    print(f"ERROR: ado_pr_review.py not found. Checked: {ADO_SCRIPT}")
    sys.exit(1)

# 2. Validate env vars — auto-source shell profile if missing
source_errors = []
if not os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN"):
    for profile, shell_path in [
        ("~/.zshrc", "/bin/zsh"),
        ("~/.bashrc", "/bin/bash"),
        ("~/.bash_profile", "/bin/bash"),
    ]:
        expanded = os.path.expanduser(profile)
        if os.path.exists(expanded) and os.path.exists(shell_path):
            result = subprocess.run(
                f"source {shlex.quote(expanded)} && env", shell=True, capture_output=True, text=True, executable=shell_path
            )
            if result.returncode != 0:
                source_errors.append(
                    f"Failed to source {expanded} with {shell_path}: {result.stderr.strip() or 'unknown error'}"
                )
                continue
            for line in result.stdout.splitlines():
                if "=" in line:
                    k, _, v = line.partition("=")
                    if k in ("AZURE_PERSONAL_ACCESS_TOKEN", "AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_PROJECT"):
                        os.environ[k] = v
            if os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN"):
                break

PAT = os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN", "")
ORG = os.environ.get("AZURE_DEVOPS_ORG_URL", "")
if not PAT or not ORG:
    if source_errors:
        print("Auto-sourcing failed:")
        for error in source_errors:
            print(f"  {error}")
    print("ERROR: AZURE_DEVOPS_ORG_URL and AZURE_PERSONAL_ACCESS_TOKEN must be set.")
    print('  export AZURE_DEVOPS_ORG_URL="https://dev.azure.com/your-org"')
    print('  export AZURE_PERSONAL_ACCESS_TOKEN="your-pat"')
    sys.exit(1)

import base64
B64 = base64.b64encode(f":{PAT}".encode()).decode()
```

## Step 1: Resolve the PR

Parse `$ARGUMENTS` for a PR URL or explicit `--pr-id`/`--repo`/`--project` flags.

**If a PR URL is provided** (e.g. `https://dev.azure.com/org/proj/_git/repo/pullrequest/456`):
→ Extract `ORG`, `PROJECT`, `REPO`, `PR_ID` from the URL and proceed to Step 2.

**If no URL and no `--pr-id`** — list PRs assigned to the current user (`AZURE_DEVOPS_PROJECT` must be set for this mode):
```bash
python3 "$ADO_SCRIPT" list-my-prs --project "$AZURE_DEVOPS_PROJECT"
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

## Step 2: Fetch PR Metadata + Diff

### 2a. Fetch PR metadata via REST API

```python
import json, urllib.request

def ado_get(path):
    url = f"{ORG}/{PROJECT}/_apis/git/repositories/{REPO}/{path}"
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {B64}"})
    with urllib.request.urlopen(req) as r:
        body = r.read()
        charset = r.headers.get_content_charset() or "utf-8"
        # Try JSON first (covers application/json and mistyped responses);
        # fall back to text then raw bytes for file-content endpoints.
        try:
            return json.loads(body.decode(charset))
        except (UnicodeDecodeError, json.JSONDecodeError):
            try:
                return body.decode(charset)
            except UnicodeDecodeError:
                return body

pr = ado_get(f"pullRequests/{PR_ID}?api-version=7.1")
SOURCE_COMMIT = pr["lastMergeSourceCommit"]["commitId"]
TARGET_COMMIT = pr["lastMergeTargetCommit"]["commitId"]

# Get latest iteration ID (needed for inline comment anchoring in Step 9)
iterations = ado_get(f"pullRequests/{PR_ID}/iterations?api-version=7.1")["value"]
LATEST_ITER = max(i["id"] for i in iterations)
FIRST_ITER  = min(i["id"] for i in iterations)   # typically 1
```

### 2b. Fetch changed files list

```python
changes_resp = ado_get(
    f"pullRequests/{PR_ID}/iterations/{LATEST_ITER}/changes?api-version=7.1"
)
changed_files = [
    c["item"]["path"]
    for c in changes_resp.get("changeEntries", [])
    if not c["item"].get("isFolder")
]
```

### 2c. Reconstruct diff via REST API (no git clone needed)

**Do NOT use `get-pr-diff` / git clone** — it fails in many environments due to hostname construction issues. Instead, fetch file content directly and build the diff in Python:

```python
import difflib, urllib.parse, urllib.error, concurrent.futures

def fetch_file(path, commit):
    encoded = urllib.parse.quote(path)
    try:
        result = ado_get(
            f"items?path={encoded}&version={commit}&versionType=commit&api-version=7.1"
        )
        if isinstance(result, (bytes, bytearray)):
            return result.decode("utf-8", errors="replace")
        if isinstance(result, dict):
            return json.dumps(result, indent=2)
        return result or ""
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return ""  # File added or deleted — treat missing side as empty
        raise  # 403, 500, network errors should surface

def build_file_diff(path):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f_old = ex.submit(fetch_file, path, TARGET_COMMIT)
        f_new = ex.submit(fetch_file, path, SOURCE_COMMIT)
        old_content = f_old.result()
        new_content = f_new.result()

    old_lines = old_content.splitlines(keepends=True) if old_content else []
    new_lines = new_content.splitlines(keepends=True) if new_content else []
    return "".join(difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a{path}", tofile=f"b{path}", n=8
    ))

# Fetch all file diffs concurrently
SKIP_PATTERNS = {
    "package-lock.json", "yarn.lock", "go.sum",
    ".min.js", ".pb.go", ".generated.", ".min.css",
}
reviewable_files = [
    p for p in changed_files
    if not any(pat in p for pat in SKIP_PATTERNS)
]

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
    diffs = dict(zip(reviewable_files, ex.map(build_file_diff, reviewable_files)))

diff_full = "\n".join(diffs.values())
```

**Send agents only diff hunks, not full file contents.** Trim the diff to changed lines plus 8 lines of surrounding context (the `n=8` parameter above). This reduces agent context by 70–80% for large files and is the single biggest speed improvement.

**Pre-flight eligibility check** — stop early if any of:
- `pr["isDraft"] == True` → "PR #N is a draft — skipping review."
- `pr["status"]` is `"abandoned"` or `"completed"` → "PR #N is closed — skipping review."
- Current user's vote is `10` (approved) or `5` (approved with suggestions) → ask: "You already approved PR #N. Re-review anyway? [yes/no]" — stop if no.
- `pr["title"]` matches (case-insensitive): `[WIP]`, `[DO NOT MERGE]`, `WIP:`, `chore: bump`, `dependabot`, `automated` → "PR appears automated or WIP — skipping review."

## Steps 2.5 + 2.6 + 2.7: Run Concurrently

Launch all three commands **in parallel** (single message, multiple tool calls). Proceed to Step 3 once all three complete.

### 2.5 — CLAUDE.md Discovery

```python
import subprocess, sys

# Steps 2.5 and 2.6 are advisory — skip gracefully if the script reports INVALID_DIR
# (no git clone was performed, so work-dir will not exist)
result_25 = subprocess.run(
    [sys.executable, ADO_SCRIPT, "discover-claude-md",
     "--work-dir", f"/tmp/pr_review_{PR_ID}",
     "--file-paths"] + changed_files,
    capture_output=True, text=True,
)
if result_25.returncode == 0:
    claude_md_data = json.loads(result_25.stdout)
    claude_md_files = claude_md_data.get("claude_md_files", [])
    if claude_md_files:
        print(f"Found {len(claude_md_files)} CLAUDE.md file(s): {claude_md_files}")
else:
    claude_md_files = []
    # Only suppress INVALID_DIR (work-dir doesn't exist); surface all other failures
    try:
        err_data = json.loads(result_25.stdout)
        if err_data.get("code") != "INVALID_DIR":
            print(f"WARN: discover-claude-md failed: {err_data}")
    except (json.JSONDecodeError, ValueError):
        print(f"WARN: discover-claude-md failed (exit {result_25.returncode}): {result_25.stderr.strip() or result_25.stdout.strip()}")
```

Store the returned `claude_md_files` list. If non-empty, display: "Found N CLAUDE.md file(s): [paths]". Pass to each agent.

### 2.6 — Git History Context

```python
result_26 = subprocess.run(
    [sys.executable, ADO_SCRIPT, "get-git-context",
     "--work-dir", f"/tmp/pr_review_{PR_ID}",
     "--file-paths"] + changed_files,
    capture_output=True, text=True,
)
if result_26.returncode == 0:
    git_context = json.loads(result_26.stdout)
    history = git_context.get("history", [])
    if history:
        print(f"Git history: {git_context.get('summary', '')}")
else:
    history = []
    # Only suppress INVALID_DIR (work-dir doesn't exist); surface all other failures
    try:
        err_data = json.loads(result_26.stdout)
        if err_data.get("code") != "INVALID_DIR":
            print(f"WARN: get-git-context failed: {err_data}")
    except (json.JSONDecodeError, ValueError):
        print(f"WARN: get-git-context failed (exit {result_26.returncode}): {result_26.stderr.strip() or result_26.stdout.strip()}")
```

Store the returned `history` array. Display the summary line. Pass to agents.

### 2.7 — Prior PR Comments

```bash
python3 "$ADO_SCRIPT" get-prior-pr-comments \
  --pr-id "$PR_ID" --repo "$REPO" --project "$PROJECT"
```

Store the returned `related_prs` array. Display: "Found N related closed PRs with review history". Pass to agents.

## Step 3: Summarize PR Context

Display a clean summary before starting the review:

```
## PR #456 — Add OAuth2 flow
Author:  Alice Dev <alice@company.com>
Branch:  feature/oauth2 → main
Created: 2026-03-20
Iterations: 2 (LATEST_ITER=2, used for inline comment anchoring)

Files changed (4):
  M  src/auth/oauth.py          (+25 / -5)
  A  src/auth/token_store.py    (+80 / -0)
  M  tests/test_auth.py         (+15 / -3)
  D  src/auth/basic_auth.py     (+0  / -120)

Skipping: package-lock.json (generated)
```

Automatically skip (exclude from review, note in summary):
- Binary files (no diff content)
- Generated/lock files: `package-lock.json`, `yarn.lock`, `*.min.js`, `*.pb.go`, `*.generated.*`, `go.sum`, `swagger.json` (if auto-generated)

## Step 4: Determine Applicable Agents

Parse `--aspects` (default: `all`). If `--focus <dim>` is provided, add it as an emphasis hint to every agent.

**Fast-path exclusions** — skip an agent if the diff gives it nothing to do:

| Agent | Skip if |
|-------|---------|
| **silent-failure-hunter** | No `try`, `except`, `catch`, `.catch(`, `rescue` in diff |
| **type-design-analyzer** | No new `class`, `interface`, `dataclass`, `@dataclass`, `struct` in diff |
| **comment-analyzer** | No `#`, `"""`, `'''`, `//`, `/*` changes in diff |
| **code-simplifier** | Total changed lines < 20 |
| **pr-test-analyzer** | No new source files and no new functions in diff |

Select remaining agents based on what changed:

| Condition | Agent |
|-----------|-------|
| Always | **code-reviewer** — general quality, CLAUDE.md compliance, security |
| Test files changed (`test_*.py`, `*.test.ts`, `*.spec.*`) OR new source files | **pr-test-analyzer** |
| Comments or docs added/modified | **comment-analyzer** |
| Error handling blocks changed | **silent-failure-hunter** |
| New types, interfaces, or data models added | **type-design-analyzer** |
| `--aspects simplify` or `all` and changed lines ≥ 20 | **code-simplifier** |

Display: "Running N agents in parallel: [list]"

## Step 5: Launch Review Agents

Pass the following context to every agent invocation:
- **diff hunks only** — the unified diff from Step 2c (NOT full file contents; `+`/`-` lines plus 8 lines context)
- **CLAUDE.md paths** from Step 2.5
- **git history** from Step 2.6
- **prior PR threads** from Step 2.7
- **--focus hint** if provided

**Run agents in parallel by default** — launch all selected agents in a single message as concurrent Agent tool calls. All agents are independent and analyse the same diff; there is no ordering dependency between them.

Use `--sequential` flag to opt into one-at-a-time mode (useful for debugging or token budget constraints).

**Model assignment:**
- `code-reviewer`, `silent-failure-hunter`, `pr-test-analyzer`, `type-design-analyzer` → **sonnet** (reasoning required)
- `code-simplifier`, `comment-analyzer` → **haiku** (text pattern matching only; 5× faster, same quality for these tasks)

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

**code-simplifier** — polish pass:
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
**Agents:** code-reviewer, pr-test-analyzer, silent-failure-hunter (parallel)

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

- **[src/auth/token_store.py:1]** `Tests` [pr-test-analyzer] — No test file found for `token_store.py`.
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
- package-lock.json (generated)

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

## Step 9: Post Inline Comments

**Critical implementation notes — read before posting:**

1. **Always use the raw ADO REST API** — do NOT use `ado_pr_review.py add-comments`. The script posts threads via `create_thread` with only `thread_context` and does not set `pullRequestThreadContext` / `iterationContext`, which means comments appear as general threads rather than inline anchors. The implementation below includes both fields and correctly spans a real diff range.

2. **File paths must start with `/`** — `threadContext.filePath` must be `/src/auth/oauth.py`, not `src/auth/oauth.py`. ADO silently accepts the bare form but will not render it inline.

3. **iterationContext must span a real diff** — `firstComparingIteration` must be less than `secondComparingIteration`. Use `FIRST_ITER` (captured in Step 2a) for first and `LATEST_ITER` for second.

4. **Summary/overall comments** (no file anchor) — omit `threadContext` and `pullRequestThreadContext` entirely for the overall review summary. These correctly post as general threads.

5. **Clean up stale threads before retrying** — if a previous posting attempt left incorrect threads (e.g. general instead of inline), resolve them first using `resolve-thread` before reposting. Never leave duplicate threads open.

### Posting implementation

```python
import json, urllib.request

THREADS_URL = f"{ORG}/{PROJECT}/_apis/git/repositories/{REPO}/pullRequests/{PR_ID}/threads?api-version=7.1"

SEVERITY_BADGE = {
    "critical":   "[CRITICAL]",
    "warning":    "[WARNING]",
    "suggestion": "[SUGGESTION]",
    "nit":        "[NIT]",
    "info":       "[INFO]",
}

def post_thread(file_path, line, content, severity="info"):
    badge = SEVERITY_BADGE.get(severity, "[INFO]")
    body = {"comments": [{"content": f"{badge} {content}", "commentType": 1}], "status": 1}

    if file_path and line:
        # Inline comment — requires leading / and correct iterationContext
        if not file_path.startswith("/"):
            raise ValueError(f"file_path must start with /: {file_path}")
        body["threadContext"] = {
            "filePath": file_path,
            "rightFileStart": {"line": int(line), "offset": 1},
            "rightFileEnd":   {"line": int(line), "offset": 200},
        }
        body["pullRequestThreadContext"] = {
            "changeTrackingId": 1,
            "iterationContext": {
                "firstComparingIteration":  FIRST_ITER,   # e.g. 1
                "secondComparingIteration": LATEST_ITER,  # e.g. 2
            }
        }
    # else: general thread — omit threadContext entirely (correct for overall summary)

    data = json.dumps(body).encode()
    req = urllib.request.Request(THREADS_URL, data=data, headers={
        "Authorization": f"Basic {B64}",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)

# Post each comment and verify inline anchoring
results = []
for comment in filtered_comments:
    result = post_thread(
        file_path=comment.get("file_path"),   # must start with / if set
        line=comment.get("line"),
        content=comment["content"],
        severity=comment.get("severity", "info"),
    )
    thread_id = result.get("id")

    # Verify the comment was anchored inline (not silently downgraded to general thread)
    anchored = bool(result.get("threadContext", {}).get("filePath"))
    status = "posted_inline" if anchored else "posted_general"
    if comment.get("file_path") and not anchored:
        status = "WARN: expected inline but got general thread"

    results.append({
        "thread_id": thread_id,
        "file": comment.get("file_path"),
        "line": comment.get("line"),
        "status": status,
    })
```

**If any comment shows `WARN: expected inline but got general thread`:**
- Check that `file_path` starts with `/`
- Check that `firstComparingIteration < secondComparingIteration`
- Check that the line number falls within the diff for iterations `FIRST_ITER → LATEST_ITER`
- Resolve the incorrect thread, fix the parameters, and repost

## Step 10: Final Summary + Cleanup

```
## Review Complete — PR #456

  Agents run:       code-reviewer, pr-test-analyzer, silent-failure-hunter (parallel)
  Model used:       sonnet (code-reviewer, pr-test-analyzer), haiku (code-simplifier)
  Comments posted:  7 inline + 1 general summary
  Failed/degraded:  0
  Overall:          REQUEST CHANGES
  CLAUDE.md rules checked: 2 file(s)
  Git history:      4 files analyzed, 1 bug-related commit found
  Prior PR threads: 3 related PRs reviewed
  Iterations used:  firstComparingIteration=1, secondComparingIteration=2

  PR link: https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456
```

If any comments failed to anchor inline, list each one with file:line and instruct the user to add them manually in the ADO Files tab.

No `WORK_DIR` to clean up (no git clone was performed).

## Error Handling Reference

| Error | Response |
|-------|----------|
| `AZURE_PERSONAL_ACCESS_TOKEN` not set | Auto-source from `~/.zshrc` / `~/.bashrc`; print export commands and stop if still missing |
| `ado_pr_review.py` not found at hardcoded path | Search `~/.claude/plugins/cache/**/ado_pr_review.py`; use newest match |
| `list-my-prs` returns `total_prs: 0` | "No active PRs found where you are a reviewer." |
| Items API returns 404 for a file | File is new (added) or deleted — treat missing side as empty string for diff |
| `diff_full` is empty (all skipped files) | "This PR contains only generated or binary file changes. No code review performed." |
| `post_thread` returns HTTP 403 | "PAT is missing Pull Request Threads (Read+Write) scope. Update your PAT and retry." |
| Comment posts as general thread instead of inline | Verify: (1) `file_path` starts with `/`, (2) `firstComparingIteration < secondComparingIteration`, (3) line is in the diff for that iteration range |
| PR URL cannot be parsed | "Cannot parse PR URL. Provide `--pr-id`, `--repo`, and `--project` explicitly." |
| PR is draft | "PR #N is a draft — skipping review." |
| PR is abandoned or completed | "PR #N is closed — skipping review." |

## Timing Budget

Target end-to-end time: **≤ 7 minutes** for a typical PR (< 20 files, < 500 lines changed).

| Phase | Target |
|-------|--------|
| Steps 0–2: metadata + diff via REST API | ≤ 30 sec |
| Steps 2.5 + 2.6 + 2.7 (parallel) | ≤ 30 sec |
| Agents (parallel, diff-hunks only) | ≤ 5 min |
| Steps 8–9: confirm + post | ≤ 30 sec |

If a single agent exceeds 4 minutes, check that only diff hunks (not full file contents) were passed to it.

## Usage Examples

```bash
# Full multi-agent parallel review from PR URL
/engineering:pr-review https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456

# Review by explicit coordinates
/engineering:pr-review --pr-id 456 --repo myrepo --project myproject

# Security-focused review
/engineering:pr-review --focus security https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/789

# Run only test and error-handling agents
/engineering:pr-review --aspects tests,errors https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456

# Sequential mode for debugging
/engineering:pr-review --sequential https://dev.azure.com/myorg/myproject/_git/myrepo/pullrequest/456

# List and select a PR interactively, then run full review
/engineering:pr-review
```