#!/usr/bin/env python3
"""
ado_pr_review.py — Azure DevOps PR Code Review Tool

Subcommands:
    list-my-prs          List active PRs where current user is a reviewer (JSON output)
    get-pr-diff          Fetch PR metadata + git diff in one pass (JSON output)
    add-comments         Post line-level review comments to a PR in bulk (JSON output)
    get-pr-comments      Fetch all open/active review thread comments from a PR (JSON output)
    resolve-thread       Mark a PR review thread as resolved/fixed (JSON output)
    discover-claude-md   Find CLAUDE.md files relevant to changed files in a cloned repo (JSON output)
    get-git-context      Fetch git history per changed file from an existing clone (JSON output)
    get-prior-pr-comments  Fetch review threads from recent completed PRs on the same target branch (JSON output)

Auth (env vars):
    AZURE_DEVOPS_ORG_URL          e.g. https://dev.azure.com/myorg
    AZURE_PERSONAL_ACCESS_TOKEN   PAT with Code (Read) + PR Threads (Read+Write)
    AZURE_DEVOPS_PROJECT          Default project name (optional)

Usage:
    python3 scripts/ado_pr_review.py list-my-prs [--project name]
    python3 scripts/ado_pr_review.py get-pr-diff --pr-url <url>
    python3 scripts/ado_pr_review.py get-pr-diff --pr-id 123 --repo myrepo --project myproject
    python3 scripts/ado_pr_review.py add-comments --pr-url <url> --comments-file comments.json
    python3 scripts/ado_pr_review.py add-comments --pr-id 123 --repo myrepo --project myproject \\
        --comments-file comments.json [--dry-run]
    python3 scripts/ado_pr_review.py get-pr-comments --pr-url <url>
    python3 scripts/ado_pr_review.py get-pr-comments --pr-id 123 --repo myrepo --project myproject
    python3 scripts/ado_pr_review.py resolve-thread --thread-id 101 --pr-id 123 --repo myrepo --project myproject
    python3 scripts/ado_pr_review.py discover-claude-md --work-dir /tmp/pr_review_123 --file-paths src/foo.py src/bar.py
    python3 scripts/ado_pr_review.py get-git-context --work-dir /tmp/pr_review_123 --file-paths src/foo.py src/bar.py
    python3 scripts/ado_pr_review.py get-prior-pr-comments --pr-url <url>
    python3 scripts/ado_pr_review.py get-prior-pr-comments --pr-id 123 --repo myrepo --project myproject
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

try:
    from azure.devops.connection import Connection
    from azure.devops.v7_1.git.models import (
        Comment,
        CommentPosition,
        CommentThreadContext,
        GitPullRequestCommentThread,
        GitPullRequestSearchCriteria,
    )
    from msrest.authentication import BasicAuthentication
except ImportError:
    print(json.dumps({
        "error": "azure-devops package not installed. Run: pip install azure-devops",
        "code": "IMPORT_ERROR"
    }))
    sys.exit(1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_env():
    org_url = os.environ.get("AZURE_DEVOPS_ORG_URL", "").rstrip("/")
    pat = os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN", "")
    project = os.environ.get("AZURE_DEVOPS_PROJECT", "")
    errors = []
    if not org_url:
        errors.append("AZURE_DEVOPS_ORG_URL not set")
    if not pat:
        errors.append("AZURE_PERSONAL_ACCESS_TOKEN not set")
    if errors:
        print(json.dumps({"error": "; ".join(errors), "code": "ENV_MISSING"}))
        sys.exit(1)
    return org_url, pat, project


def get_connection(org_url, pat):
    creds = BasicAuthentication("", pat)
    return Connection(base_url=org_url, creds=creds)


def parse_pr_url(url):
    """Parse an ADO PR URL into org, project, repo, pr_id, org_url components."""
    parsed = urlparse(url)
    path_parts = parsed.path.strip("/").split("/")

    # https://dev.azure.com/{org}/{project}/_git/{repo}/pullrequest/{id}
    if "dev.azure.com" in parsed.netloc:
        # path_parts: [org, project, _git, repo, pullrequest, id]
        if (len(path_parts) >= 6
                and path_parts[2] == "_git"
                and path_parts[4] == "pullrequest"):
            return {
                "org": path_parts[0],
                "project": path_parts[1],
                "repo": path_parts[3],
                "pr_id": int(path_parts[5]),
                "org_url": f"https://dev.azure.com/{path_parts[0]}",
            }

    # https://{org}.visualstudio.com/{project}/_git/{repo}/pullrequest/{id}
    elif "visualstudio.com" in parsed.netloc:
        org = parsed.netloc.split(".")[0]
        # path_parts: [project, _git, repo, pullrequest, id]
        if (len(path_parts) >= 5
                and path_parts[1] == "_git"
                and path_parts[3] == "pullrequest"):
            return {
                "org": org,
                "project": path_parts[0],
                "repo": path_parts[2],
                "pr_id": int(path_parts[4]),
                "org_url": f"https://{parsed.netloc}",
            }

    raise ValueError(f"Cannot parse ADO PR URL: {url}\n"
                     "Expected: https://dev.azure.com/{{org}}/{{project}}/_git/{{repo}}/pullrequest/{{id}}")


def strip_refs_heads(branch):
    """Normalize branch name: strip 'refs/heads/' prefix if present."""
    if branch and branch.startswith("refs/heads/"):
        return branch[len("refs/heads/"):]
    return branch


def run_git(args, cwd, capture=True, env=None):
    """Run a git command; return stdout string or raise on failure."""
    git_env = os.environ.copy()
    # Prevent interactive credential prompts
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    git_env["GIT_ASKPASS"] = "/bin/true"
    if env:
        git_env.update(env)

    result = subprocess.run(
        ["git"] + args,
        cwd=cwd,
        capture_output=capture,
        text=True,
        env=git_env,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed (exit {result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout if capture else ""


def build_auth_url(clone_url, pat):
    """Embed PAT into clone URL for non-interactive git auth."""
    if clone_url.startswith("https://"):
        return clone_url.replace("https://", f"https://:{pat}@", 1)
    return clone_url


def extract_file_diff(diff_full, file_path):
    """Extract the diff hunk for a specific file from a unified diff string."""
    lines = diff_full.split("\n")
    in_file = False
    file_lines = []

    for line in lines:
        if line.startswith("diff --git "):
            if in_file:
                break
            # Check if this diff block is for our file
            # diff --git a/path b/path
            if f" b/{file_path.lstrip('/')}" in line or f" b/{file_path}" in line:
                in_file = True
        if in_file:
            file_lines.append(line)

    return "\n".join(file_lines)


def count_diff_additions_deletions(file_diff):
    """Count +/- lines in a unified diff hunk (excluding headers)."""
    additions = 0
    deletions = 0
    for line in file_diff.split("\n"):
        if line.startswith("+") and not line.startswith("+++"):
            additions += 1
        elif line.startswith("-") and not line.startswith("---"):
            deletions += 1
    return additions, deletions


SEVERITY_BADGES = {
    "critical": "[CRITICAL]",
    "warning": "[WARNING]",
    "suggestion": "[SUGGESTION]",
    "nit": "[NIT]",
    "info": "[INFO]",
}


def _get_my_vote(pr, my_id):
    """Return the current user's reviewer vote on a PR (0 if not found)."""
    if not my_id or not pr.reviewers:
        return 0
    for reviewer in pr.reviewers:
        if reviewer.id == my_id:
            return reviewer.vote
    return 0


def _normalize_pr_status(raw_status):
    """Normalize ADO PR status to lowercase string (handles str and enum)."""
    if not raw_status:
        return "active"
    s = str(raw_status).lower()
    # Strip SDK enum prefix e.g. "pullrequeststatus.active" → "active"
    if "." in s:
        s = s.rsplit(".", 1)[-1]
    return s


# ---------------------------------------------------------------------------
# Subcommand: list-my-prs
# ---------------------------------------------------------------------------

def cmd_list_my_prs(args):
    org_url, pat, default_project = get_env()
    project = args.project or default_project
    if not project:
        print(json.dumps({
            "error": "Project required. Set AZURE_DEVOPS_PROJECT env var or pass --project.",
            "code": "PROJECT_REQUIRED"
        }))
        sys.exit(1)

    conn = get_connection(org_url, pat)
    git_client = conn.clients.get_git_client()

    # Get current user identity
    try:
        profile_client = conn.clients.get_profile_client()
        profile = profile_client.get_profile("me")
        current_user = {
            "id": profile.id,
            "display_name": profile.display_name,
            "email": getattr(profile, "email_address", ""),
        }
        my_id = profile.id
    except Exception as e:
        # Fallback: get identity from connection
        current_user = {"id": "", "display_name": "unknown", "email": ""}
        my_id = None

    # Get all repos in the project
    try:
        repos = git_client.get_repositories(project)
    except Exception as e:
        print(json.dumps({"error": f"Failed to list repositories: {e}", "code": "API_ERROR"}))
        sys.exit(1)

    pull_requests = []
    for repo in repos:
        try:
            criteria = GitPullRequestSearchCriteria(
                status="active",
                reviewer_id=my_id,
            )
            prs = git_client.get_pull_requests(repo.id, criteria, project=project)
            for pr in (prs or []):
                source_branch = strip_refs_heads(pr.source_ref_name)
                target_branch = strip_refs_heads(pr.target_ref_name)
                source_commit = (pr.last_merge_source_commit.commit_id
                                 if pr.last_merge_source_commit else "")
                target_commit = (pr.last_merge_target_commit.commit_id
                                 if pr.last_merge_target_commit else "")

                # Determine my vote
                my_vote = 0
                if pr.reviewers:
                    for reviewer in pr.reviewers:
                        if reviewer.id == my_id:
                            my_vote = reviewer.vote
                            break

                pull_requests.append({
                    "pr_id": pr.pull_request_id,
                    "title": pr.title,
                    "description": (pr.description or "")[:500],
                    "url": f"{org_url}/{project}/_git/{repo.name}/pullrequest/{pr.pull_request_id}",
                    "repo": repo.name,
                    "repo_id": str(repo.id),
                    "project": project,
                    "source_branch": source_branch,
                    "target_branch": target_branch,
                    "source_commit": source_commit,
                    "target_commit": target_commit,
                    "clone_url": repo.remote_url,
                    "author": {
                        "display_name": pr.created_by.display_name if pr.created_by else "",
                        "email": getattr(pr.created_by, "unique_name", "") if pr.created_by else "",
                    },
                    "created_date": str(pr.creation_date) if pr.creation_date else "",
                    "my_vote": my_vote,
                })
        except Exception:
            # Skip repos we can't access
            pass

    print(json.dumps({
        "current_user": current_user,
        "total_prs": len(pull_requests),
        "pull_requests": pull_requests,
    }, indent=2))


# ---------------------------------------------------------------------------
# Subcommand: get-pr-diff
# ---------------------------------------------------------------------------

def cmd_get_pr_diff(args):
    org_url, pat, default_project = get_env()

    # Resolve PR coordinates
    if args.pr_url:
        parsed = parse_pr_url(args.pr_url)
        org_url = parsed["org_url"]
        project = parsed["project"]
        repo_name = parsed["repo"]
        pr_id = parsed["pr_id"]
    else:
        project = args.project or default_project
        repo_name = args.repo
        pr_id = args.pr_id
        if not project:
            print(json.dumps({"error": "Project required. Set AZURE_DEVOPS_PROJECT or pass --project.", "code": "PROJECT_REQUIRED"}))
            sys.exit(1)
        if not repo_name or not pr_id:
            print(json.dumps({"error": "--repo and --pr-id required when --pr-url is not given.", "code": "ARGS_MISSING"}))
            sys.exit(1)

    conn = get_connection(org_url, pat)
    git_client = conn.clients.get_git_client()

    # Get current user identity for vote detection
    try:
        profile_client = conn.clients.get_profile_client()
        profile = profile_client.get_profile("me")
        my_id = profile.id
    except Exception:
        my_id = None

    # Fetch PR metadata (single API call)
    errors = []
    try:
        repo = git_client.get_repository(repo_name, project)
        pr = git_client.get_pull_request(repo.id, pr_id, project=project)
    except Exception as e:
        print(json.dumps({"error": f"Failed to fetch PR #{pr_id}: {e}", "code": "API_ERROR"}))
        sys.exit(1)

    source_branch = strip_refs_heads(pr.source_ref_name)
    target_branch = strip_refs_heads(pr.target_ref_name)
    source_commit = (pr.last_merge_source_commit.commit_id
                     if pr.last_merge_source_commit else "")
    target_commit = (pr.last_merge_target_commit.commit_id
                     if pr.last_merge_target_commit else "")
    clone_url = repo.remote_url
    auth_url = build_auth_url(clone_url, pat)

    pr_meta = {
        "pr_id": pr.pull_request_id,
        "title": pr.title,
        "description": pr.description or "",
        "url": f"{org_url}/{project}/_git/{repo.name}/pullrequest/{pr.pull_request_id}",
        "repo": repo.name,
        "repo_id": str(repo.id),
        "project": project,
        "source_branch": source_branch,
        "target_branch": target_branch,
        "source_commit": source_commit,
        "target_commit": target_commit,
        "author": {
            "display_name": pr.created_by.display_name if pr.created_by else "",
            "email": getattr(pr.created_by, "unique_name", "") if pr.created_by else "",
        },
        "created_date": str(pr.creation_date) if pr.creation_date else "",
        "is_draft": getattr(pr, "is_draft", False) or False,
        "pr_status": _normalize_pr_status(pr.status),
        "my_vote": _get_my_vote(pr, my_id),
    }

    # Create temp directory for blobless git clone
    work_dir = args.work_dir if args.work_dir else tempfile.mkdtemp(prefix=f"pr_review_{pr_id}_")
    cleanup = not bool(args.work_dir)

    diff_full = ""
    diff_stat = ""
    files = []
    truncated = False

    try:
        # Blobless clone of target branch (fast — no blob objects downloaded)
        run_git(
            ["clone", "--filter=blob:none", "--no-checkout",
             "--branch", target_branch, auth_url, work_dir],
            cwd=tempfile.gettempdir(),
        )

        # Fetch source branch so we have both sides
        run_git(
            ["fetch", "origin", f"{source_branch}:{source_branch}"],
            cwd=work_dir,
        )

        # Get the full unified diff
        diff_full_raw = run_git(
            ["diff", f"origin/{target_branch}..{source_branch}"],
            cwd=work_dir,
        )

        # Truncate if too large
        max_chars = 200_000
        truncated = len(diff_full_raw) > max_chars
        if truncated:
            diff_full = diff_full_raw[:max_chars] + "\n[TRUNCATED: diff exceeds 200KB. Showing first 200KB only]"
            errors.append("Diff truncated at 200KB — large PR, review may be incomplete.")
        else:
            diff_full = diff_full_raw

        # Get diff stat
        diff_stat = run_git(
            ["diff", "--stat", f"origin/{target_branch}..{source_branch}"],
            cwd=work_dir,
        ).strip()

        # Get per-file change list
        name_status = run_git(
            ["diff", "--name-status", f"origin/{target_branch}..{source_branch}"],
            cwd=work_dir,
        ).strip()

        for line in name_status.split("\n"):
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            change_type = parts[0].strip()
            file_path = parts[-1].strip()  # For renames: parts[2], otherwise parts[1]

            # Extract this file's diff hunk from the full diff
            file_diff = extract_file_diff(diff_full, file_path)
            additions, deletions = count_diff_additions_deletions(file_diff)

            files.append({
                "path": file_path,
                "change_type": change_type,  # A=add, M=modify, D=delete, R=rename
                "diff": file_diff,
                "additions": additions,
                "deletions": deletions,
            })

    except Exception as e:
        errors.append(f"Git operation failed: {e}")
    finally:
        if cleanup and os.path.exists(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)

    print(json.dumps({
        "pr": pr_meta,
        "diff_stat": diff_stat,
        "diff_full": diff_full,
        "files": files,
        "file_count": len(files),
        "truncated": truncated,
        "errors": errors,
    }, indent=2))


# ---------------------------------------------------------------------------
# Subcommand: add-comments
# ---------------------------------------------------------------------------

def cmd_add_comments(args):
    org_url, pat, default_project = get_env()

    # Resolve PR coordinates
    if args.pr_url:
        parsed = parse_pr_url(args.pr_url)
        org_url = parsed["org_url"]
        project = parsed["project"]
        repo_name = parsed["repo"]
        pr_id = parsed["pr_id"]
    else:
        project = args.project or default_project
        repo_name = args.repo
        pr_id = args.pr_id
        if not project:
            print(json.dumps({"error": "Project required. Set AZURE_DEVOPS_PROJECT or pass --project.", "code": "PROJECT_REQUIRED"}))
            sys.exit(1)
        if not repo_name or not pr_id:
            print(json.dumps({"error": "--repo and --pr-id required when --pr-url is not given.", "code": "ARGS_MISSING"}))
            sys.exit(1)

    # Load comments file
    try:
        with open(args.comments_file, "r") as f:
            comments_data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(json.dumps({"error": f"Cannot read comments file: {e}", "code": "FILE_ERROR"}))
        sys.exit(1)

    comments = comments_data.get("comments", [])
    total = len(comments)

    if args.dry_run:
        # Show what would be posted without making API calls
        dry_run_results = []
        for i, c in enumerate(comments):
            badge = SEVERITY_BADGES.get(c.get("severity", "info").lower(), "[INFO]")
            dry_run_results.append({
                "index": i,
                "file_path": c.get("file_path"),
                "line": c.get("line"),
                "severity": c.get("severity"),
                "category": c.get("category"),
                "content_preview": f"{badge} {c.get('content', '')[:120]}",
                "would_be": "line-level" if c.get("file_path") else "general-thread",
            })
        print(json.dumps({
            "dry_run": True,
            "total": total,
            "posted": 0,
            "failed": 0,
            "skipped_dry_run": total,
            "results": dry_run_results,
            "errors": [],
        }, indent=2))
        return

    conn = get_connection(org_url, pat)
    git_client = conn.clients.get_git_client()

    # Resolve repo
    try:
        repo = git_client.get_repository(repo_name, project)
        repo_id = repo.id
    except Exception as e:
        print(json.dumps({"error": f"Failed to get repository '{repo_name}': {e}", "code": "API_ERROR"}))
        sys.exit(1)

    posted = 0
    failed = 0
    results = []
    errors = []

    for i, comment in enumerate(comments):
        file_path = comment.get("file_path")
        line = comment.get("line")
        line_end = comment.get("line_end") or line
        side = comment.get("side", "right")
        severity = comment.get("severity", "info").lower()
        content = comment.get("content", "")

        # Prefix with severity badge
        badge = SEVERITY_BADGES.get(severity, "[INFO]")
        full_content = f"{badge} {content}"

        try:
            # Build thread context for line-level comments
            thread_context = None
            if file_path and line:
                position = CommentPosition(line=int(line), offset=1)
                position_end = CommentPosition(line=int(line_end), offset=100)

                if side == "left":
                    thread_context = CommentThreadContext(
                        file_path=file_path,
                        left_file_start=position,
                        left_file_end=position_end,
                    )
                else:
                    thread_context = CommentThreadContext(
                        file_path=file_path,
                        right_file_start=position,
                        right_file_end=position_end,
                    )

            thread = GitPullRequestCommentThread(
                comments=[Comment(content=full_content)],
                status="active",
                thread_context=thread_context,
            )

            created = git_client.create_thread(thread, repo_id, pr_id, project=project)
            posted += 1
            results.append({
                "index": i,
                "file_path": file_path,
                "line": line,
                "status": "posted",
                "thread_id": created.id if created else None,
            })

        except Exception as e:
            err_msg = str(e)
            failed += 1
            results.append({
                "index": i,
                "file_path": file_path,
                "line": line,
                "status": "failed",
                "error": err_msg,
            })
            if "403" in err_msg or "Unauthorized" in err_msg or "Forbidden" in err_msg:
                errors.append(
                    "403 Forbidden: PAT may lack required scopes. "
                    "Ensure Code (Read) + Pull Request Threads (Read & Write) are enabled."
                )
            else:
                errors.append(f"Comment {i} failed: {err_msg}")

    print(json.dumps({
        "total": total,
        "posted": posted,
        "failed": failed,
        "skipped_dry_run": 0,
        "results": results,
        "errors": errors,
    }, indent=2))


# ---------------------------------------------------------------------------
# Subcommand: get-pr-comments
# ---------------------------------------------------------------------------

def cmd_get_pr_comments(args):
    org_url, pat, default_project = get_env()

    if args.pr_url:
        parsed = parse_pr_url(args.pr_url)
        org_url = parsed["org_url"]
        project = parsed["project"]
        repo_name = parsed["repo"]
        pr_id = parsed["pr_id"]
        pr_url = args.pr_url
    else:
        project = args.project or default_project
        repo_name = args.repo
        pr_id = args.pr_id
        if not project:
            print(json.dumps({"error": "Project required. Set AZURE_DEVOPS_PROJECT or pass --project.", "code": "PROJECT_REQUIRED"}))
            sys.exit(1)
        if not repo_name or not pr_id:
            print(json.dumps({"error": "--repo and --pr-id required when --pr-url is not given.", "code": "ARGS_MISSING"}))
            sys.exit(1)
        pr_url = f"{org_url}/{project}/_git/{repo_name}/pullrequest/{pr_id}"

    conn = get_connection(org_url, pat)
    git_client = conn.clients.get_git_client()

    try:
        repo = git_client.get_repository(repo_name, project)
        repo_id = repo.id
    except Exception as e:
        print(json.dumps({"error": f"Failed to get repository '{repo_name}': {e}", "code": "API_ERROR"}))
        sys.exit(1)

    try:
        threads = git_client.get_threads(repo_id, pr_id, project=project)
    except Exception as e:
        print(json.dumps({"error": f"Failed to get PR threads: {e}", "code": "API_ERROR"}))
        sys.exit(1)

    open_threads = []
    for thread in (threads or []):
        # Filter to active threads only; skip system threads (no comments or system-generated)
        status_val = str(thread.status).lower() if thread.status is not None else ""
        is_active = status_val in ("active", "1")
        if not is_active:
            continue

        comments_list = []
        for c in (thread.comments or []):
            # Skip system/deleted comments
            if getattr(c, "comment_type", None) in ("system", 1):
                continue
            if getattr(c, "is_deleted", False):
                continue
            comments_list.append({
                "comment_id": c.id,
                "author": c.author.display_name if c.author else "unknown",
                "content": c.content or "",
                "published_date": str(c.published_date) if c.published_date else "",
            })

        if not comments_list:
            continue

        # Extract file/line context
        file_path = None
        line = None
        side = None
        if thread.thread_context:
            file_path = thread.thread_context.file_path
            if thread.thread_context.right_file_start:
                line = thread.thread_context.right_file_start.line
                side = "right"
            elif thread.thread_context.left_file_start:
                line = thread.thread_context.left_file_start.line
                side = "left"

        open_threads.append({
            "thread_id": thread.id,
            "status": "active",
            "file_path": file_path,
            "line": line,
            "side": side,
            "comments": comments_list,
        })

    print(json.dumps({
        "pr_id": pr_id,
        "repo": repo_name,
        "project": project,
        "url": pr_url,
        "open_thread_count": len(open_threads),
        "threads": open_threads,
    }, indent=2))


# ---------------------------------------------------------------------------
# Subcommand: resolve-thread
# ---------------------------------------------------------------------------

def cmd_resolve_thread(args):
    org_url, pat, default_project = get_env()

    project = args.project or default_project
    repo_name = args.repo
    pr_id = args.pr_id
    thread_id = args.thread_id

    if not project:
        print(json.dumps({"error": "Project required. Set AZURE_DEVOPS_PROJECT or pass --project.", "code": "PROJECT_REQUIRED"}))
        sys.exit(1)
    if not repo_name or not pr_id or not thread_id:
        print(json.dumps({"error": "--repo, --pr-id, and --thread-id are all required.", "code": "ARGS_MISSING"}))
        sys.exit(1)

    conn = get_connection(org_url, pat)
    git_client = conn.clients.get_git_client()

    try:
        repo = git_client.get_repository(repo_name, project)
        repo_id = repo.id
    except Exception as e:
        print(json.dumps({"error": f"Failed to get repository '{repo_name}': {e}", "code": "API_ERROR"}))
        sys.exit(1)

    try:
        patch = GitPullRequestCommentThread(status="fixed")
        updated = git_client.update_thread(patch, repo_id, pr_id, thread_id, project=project)
        result_status = str(updated.status).lower() if updated and updated.status else "fixed"
        print(json.dumps({
            "thread_id": thread_id,
            "status": result_status,
            "success": True,
        }))
    except Exception as e:
        err_msg = str(e)
        print(json.dumps({
            "thread_id": thread_id,
            "success": False,
            "error": err_msg,
            "code": "403_FORBIDDEN" if "403" in err_msg else "API_ERROR",
        }))
        sys.exit(1)


# ---------------------------------------------------------------------------
# Subcommand: discover-claude-md
# ---------------------------------------------------------------------------

def cmd_discover_claude_md(args):
    """Find CLAUDE.md files relevant to the changed files in a cloned repo."""
    work_dir = args.work_dir
    file_paths = args.file_paths or []

    if not work_dir or not os.path.isdir(work_dir):
        print(json.dumps({"error": f"--work-dir '{work_dir}' does not exist or is not a directory", "code": "INVALID_DIR"}))
        sys.exit(1)

    # Discover all CLAUDE.md files (case-insensitive), skipping .git
    all_claude_mds = []
    for root, dirs, files in os.walk(work_dir):
        dirs[:] = [d for d in dirs if d != ".git"]
        for fname in files:
            if fname.lower() == "claude.md":
                rel = os.path.relpath(os.path.join(root, fname), work_dir)
                all_claude_mds.append(rel.replace("\\", "/"))

    if not file_paths:
        print(json.dumps({"claude_md_files": sorted(all_claude_mds)}))
        return

    # Include root CLAUDE.md and any CLAUDE.md whose directory is an ancestor of a changed file
    relevant = set()
    for claude_md in all_claude_mds:
        claude_dir = os.path.dirname(claude_md).replace("\\", "/")
        if claude_dir in ("", "."):
            relevant.add(claude_md)
            continue
        for fp in file_paths:
            fp_normalized = fp.replace("\\", "/")
            if fp_normalized.startswith(claude_dir + "/") or fp_normalized == claude_dir:
                relevant.add(claude_md)
                break

    print(json.dumps({"claude_md_files": sorted(relevant)}))


# ---------------------------------------------------------------------------
# Subcommand: get-git-context
# ---------------------------------------------------------------------------

def cmd_get_git_context(args):
    """Fetch git commit history per changed file from an existing clone directory."""
    work_dir = args.work_dir
    file_paths = args.file_paths or []

    if not work_dir or not os.path.isdir(work_dir):
        print(json.dumps({"error": f"--work-dir '{work_dir}' does not exist or is not a directory", "code": "INVALID_DIR"}))
        sys.exit(1)

    if not file_paths:
        print(json.dumps({"history": [], "summary": "No file paths provided"}))
        return

    BUG_KEYWORDS = {"fix", "bug", "hotfix", "revert", "patch", "broken", "regression", "crash", "error", "fail"}

    history = []
    for file_path in file_paths:
        try:
            log_output = run_git(
                ["log", "--oneline", "-10", "--", file_path],
                cwd=work_dir,
            ).strip()
            commits = []
            for line in log_output.split("\n"):
                if not line.strip():
                    continue
                parts = line.strip().split(" ", 1)
                message = parts[1] if len(parts) > 1 else ""
                commits.append({"hash": parts[0], "message": message})

            bug_indicators = [
                c for c in commits
                if any(kw in c["message"].lower() for kw in BUG_KEYWORDS)
            ]
            history.append({
                "file": file_path,
                "recent_commits": commits,
                "bug_indicator_count": len(bug_indicators),
                "bug_indicators": bug_indicators,
            })
        except Exception as e:
            history.append({"file": file_path, "recent_commits": [], "bug_indicator_count": 0, "error": str(e)})

    total_bugs = sum(h.get("bug_indicator_count", 0) for h in history)
    print(json.dumps({
        "history": history,
        "summary": f"{len(file_paths)} files analyzed, {total_bugs} bug-related commits in history",
    }, indent=2))


# ---------------------------------------------------------------------------
# Subcommand: get-prior-pr-comments
# ---------------------------------------------------------------------------

def cmd_get_prior_pr_comments(args):
    """Fetch review threads from recent completed PRs on the same target branch."""
    org_url, pat, default_project = get_env()

    if args.pr_url:
        parsed = parse_pr_url(args.pr_url)
        org_url = parsed["org_url"]
        project = parsed["project"]
        repo_name = parsed["repo"]
        pr_id = parsed["pr_id"]
    else:
        project = args.project or default_project
        repo_name = args.repo
        pr_id = args.pr_id
        if not project:
            print(json.dumps({"error": "Project required. Set AZURE_DEVOPS_PROJECT or pass --project.", "code": "PROJECT_REQUIRED"}))
            sys.exit(1)
        if not repo_name or not pr_id:
            print(json.dumps({"error": "--repo and --pr-id required when --pr-url is not given.", "code": "ARGS_MISSING"}))
            sys.exit(1)

    conn = get_connection(org_url, pat)
    git_client = conn.clients.get_git_client()

    try:
        repo = git_client.get_repository(repo_name, project)
        current_pr = git_client.get_pull_request(repo.id, pr_id, project=project)
        target_branch = strip_refs_heads(current_pr.target_ref_name)
    except Exception as e:
        print(json.dumps({"error": f"Failed to fetch PR #{pr_id}: {e}", "code": "API_ERROR"}))
        sys.exit(1)

    # Fetch recent completed PRs on the same target branch
    try:
        criteria = GitPullRequestSearchCriteria(
            status="completed",
            target_ref_name=f"refs/heads/{target_branch}",
        )
        completed_prs = git_client.get_pull_requests(repo.id, criteria, project=project, top=10) or []
    except Exception:
        completed_prs = []

    related_prs = []
    for completed_pr in completed_prs[:5]:
        if completed_pr.pull_request_id == pr_id:
            continue
        try:
            threads = git_client.get_threads(repo.id, completed_pr.pull_request_id, project=project) or []
            thread_data = []
            for thread in threads:
                comments_list = []
                for c in (thread.comments or []):
                    if getattr(c, "comment_type", None) in ("system", 1):
                        continue
                    if getattr(c, "is_deleted", False):
                        continue
                    comments_list.append({
                        "author": c.author.display_name if c.author else "unknown",
                        "content": (c.content or "")[:500],
                    })
                if not comments_list:
                    continue
                file_path = None
                if thread.thread_context:
                    file_path = thread.thread_context.file_path
                thread_status = _normalize_pr_status(thread.status) if thread.status else "unknown"
                thread_data.append({
                    "thread_id": thread.id,
                    "status": thread_status,
                    "file_path": file_path,
                    "comments": comments_list,
                })
            if thread_data:
                related_prs.append({
                    "pr_id": completed_pr.pull_request_id,
                    "title": completed_pr.title or "",
                    "url": f"{org_url}/{project}/_git/{repo_name}/pullrequest/{completed_pr.pull_request_id}",
                    "threads": thread_data[:20],
                })
        except Exception:
            pass

    print(json.dumps({
        "target_branch": target_branch,
        "related_pr_count": len(related_prs),
        "related_prs": related_prs,
    }, indent=2))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Azure DevOps PR Code Review Tool"
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # --- list-my-prs ---
    p_list = subparsers.add_parser("list-my-prs", help="List active PRs where you are a reviewer")
    p_list.add_argument("--project", help="ADO project name (overrides AZURE_DEVOPS_PROJECT)")

    # --- get-pr-diff ---
    p_diff = subparsers.add_parser("get-pr-diff", help="Fetch PR metadata + git diff")
    p_diff.add_argument("--pr-url", help="Full ADO PR URL (auto-parses org/project/repo/id)")
    p_diff.add_argument("--pr-id", type=int, help="PR number")
    p_diff.add_argument("--repo", help="Repository name or ID")
    p_diff.add_argument("--project", help="ADO project name")
    p_diff.add_argument("--work-dir", help="Directory for git clone (default: auto temp dir, cleaned up after)")

    # --- add-comments ---
    p_comments = subparsers.add_parser("add-comments", help="Post review comments to a PR")
    p_comments.add_argument("--pr-url", help="Full ADO PR URL")
    p_comments.add_argument("--pr-id", type=int, help="PR number")
    p_comments.add_argument("--repo", help="Repository name or ID")
    p_comments.add_argument("--project", help="ADO project name")
    p_comments.add_argument("--comments-file", required=True, help="Path to JSON file with comments")
    p_comments.add_argument("--dry-run", action="store_true", help="Show what would be posted without making API calls")

    # --- get-pr-comments ---
    p_get_comments = subparsers.add_parser("get-pr-comments", help="Fetch all open/active review threads from a PR")
    p_get_comments.add_argument("--pr-url", help="Full ADO PR URL (auto-parses org/project/repo/id)")
    p_get_comments.add_argument("--pr-id", type=int, help="PR number")
    p_get_comments.add_argument("--repo", help="Repository name")
    p_get_comments.add_argument("--project", help="ADO project name")

    # --- resolve-thread ---
    p_resolve = subparsers.add_parser("resolve-thread", help="Mark a PR review thread as resolved")
    p_resolve.add_argument("--thread-id", type=int, required=True, help="Thread ID to resolve")
    p_resolve.add_argument("--pr-id", type=int, required=True, help="PR number")
    p_resolve.add_argument("--repo", required=True, help="Repository name")
    p_resolve.add_argument("--project", help="ADO project name")

    # --- discover-claude-md ---
    p_claude_md = subparsers.add_parser("discover-claude-md", help="Find CLAUDE.md files relevant to changed files")
    p_claude_md.add_argument("--work-dir", required=True, help="Directory of the cloned repo")
    p_claude_md.add_argument("--file-paths", nargs="*", default=[], help="Changed file paths to filter by")

    # --- get-git-context ---
    p_git_ctx = subparsers.add_parser("get-git-context", help="Fetch git history per changed file")
    p_git_ctx.add_argument("--work-dir", required=True, help="Directory of the cloned repo")
    p_git_ctx.add_argument("--file-paths", nargs="*", default=[], help="Changed file paths")

    # --- get-prior-pr-comments ---
    p_prior = subparsers.add_parser("get-prior-pr-comments", help="Fetch review threads from recent completed PRs")
    p_prior.add_argument("--pr-url", help="Full ADO PR URL")
    p_prior.add_argument("--pr-id", type=int, help="PR number")
    p_prior.add_argument("--repo", help="Repository name")
    p_prior.add_argument("--project", help="ADO project name")

    args = parser.parse_args()

    if args.subcommand == "list-my-prs":
        cmd_list_my_prs(args)
    elif args.subcommand == "get-pr-diff":
        cmd_get_pr_diff(args)
    elif args.subcommand == "add-comments":
        cmd_add_comments(args)
    elif args.subcommand == "get-pr-comments":
        cmd_get_pr_comments(args)
    elif args.subcommand == "resolve-thread":
        cmd_resolve_thread(args)
    elif args.subcommand == "discover-claude-md":
        cmd_discover_claude_md(args)
    elif args.subcommand == "get-git-context":
        cmd_get_git_context(args)
    elif args.subcommand == "get-prior-pr-comments":
        cmd_get_prior_pr_comments(args)


if __name__ == "__main__":
    main()
