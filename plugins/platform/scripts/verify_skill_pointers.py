#!/usr/bin/env python3
"""Verify code pointers in skill files against a target source tree.

Walks every SKILL.md under --skills-root and every supporting reference
under skills/_shared/, then verifies:

  1. Every inline mention of a Python file path (`cost/...py` or
     `shared/...py`) resolves to a real file under --cost-root.

  2. Every structured pointer block of the form

         - `cost/path/to/file.py`
           - `function_or_class` — description
           - `function_or_class` — description

     has each sub-bullet identifier present in that file as a top-level
     or method `def`/`class`.

Designed to catch the failure mode that already happened on this branch:
the skills shipped citing line numbers (and a few function names) that
had drifted by 60–130 lines or moved into adjacent functions. Function
names are stable; line numbers are not.

Exit codes:
  0 — all citations resolve
  1 — drift detected (one or more citations broken)
  2 — usage / configuration error

Usage:
  scripts/verify_skill_pointers.py
  scripts/verify_skill_pointers.py --cost-root /path/to/repo
  scripts/verify_skill_pointers.py --cost-root /path --skills-root plugins/platform/skills
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Files cited under these top-level dirs are checked for existence.
PATH_RE = re.compile(r"`((?:cost|shared|cs-external-api)/[^`\s]+?\.py)`")

# A structured pointer block: a top-level bullet whose content is a
# backticked .py path, followed by one or more two-space-indented
# sub-bullets whose content is a backticked identifier.
BLOCK_HEAD_RE = re.compile(
    r"^- `((?:cost|shared|cs-external-api)/[^`\s]+?\.py)`\s*$"
)
SUB_IDENT_RE = re.compile(r"^\s{2,}- `([A-Za-z_][A-Za-z0-9_.]*)`")

# Definitions we accept as "the symbol exists" inside a Python file.
# Matches top-level and method-level `def foo` or `class Foo`. Tolerates
# `async def`.
DEF_PATTERN = "(?:async\\s+)?def|class"


def find_skill_files(skills_root: Path) -> list[Path]:
    out: list[Path] = []
    if not skills_root.is_dir():
        return out
    for child in sorted(skills_root.iterdir()):
        if child.name.startswith(("_", ".")):
            # _shared lives at the top, but its contents are .md not SKILL.md
            if child.name == "_shared" and child.is_dir():
                out.extend(sorted(child.glob("*.md")))
            continue
        skill_md = child / "SKILL.md"
        if skill_md.is_file():
            out.append(skill_md)
    return out


def parse_pointer_blocks(text: str) -> list[tuple[str, list[str]]]:
    """Return [(path, [identifier, ...]), ...] for structured blocks."""
    blocks: list[tuple[str, list[str]]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = BLOCK_HEAD_RE.match(lines[i])
        if not m:
            i += 1
            continue
        path = m.group(1)
        idents: list[str] = []
        j = i + 1
        while j < len(lines):
            line = lines[j]
            sub = SUB_IDENT_RE.match(line)
            if sub:
                idents.append(sub.group(1))
                j += 1
                continue
            # blank line or unindented content ends the block
            if line.strip() == "" or not line.startswith(" "):
                break
            # indented prose continues a sub-bullet — skip
            j += 1
        if idents:
            blocks.append((path, idents))
        i = j
    return blocks


def file_defines(content: str, ident: str) -> bool:
    """True iff `content` has a top-level or nested def/class for ident.

    Accepts `Class.method` by checking the leaf only — Python-side
    parsing of class membership is more invasive than warranted here.
    """
    leaf = ident.split(".")[-1]
    pattern = rf"^\s*(?:{DEF_PATTERN})\s+{re.escape(leaf)}\b"
    return bool(re.search(pattern, content, re.MULTILINE))


def verify(cost_root: Path, skills_root: Path) -> int:
    skill_files = find_skill_files(skills_root)
    if not skill_files:
        print(f"no skill files found under {skills_root}", file=sys.stderr)
        return 2

    errors: list[str] = []
    paths_checked = 0
    idents_checked = 0

    for skill in skill_files:
        rel = skill.relative_to(skills_root)
        text = skill.read_text()

        # (1) inline file existence
        for path in sorted(set(PATH_RE.findall(text))):
            paths_checked += 1
            target = cost_root / path
            if not target.is_file():
                errors.append(f"{rel}: file not found at {target}")

        # (2) structured pointer blocks: identifiers must resolve in the
        # specific file the block heads with
        for path, idents in parse_pointer_blocks(text):
            target = cost_root / path
            if not target.is_file():
                continue  # already reported by (1)
            content = target.read_text(errors="replace")
            for ident in idents:
                idents_checked += 1
                if not file_defines(content, ident):
                    errors.append(f"{rel}: {path} does not define `{ident}`")

    if errors:
        print(f"Drift detected ({len(errors)} issue(s)):", file=sys.stderr)
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        print(
            f"\nChecked {paths_checked} file path(s) and "
            f"{idents_checked} identifier(s) across {len(skill_files)} "
            f"skill file(s).",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK — verified {paths_checked} file path(s) and "
        f"{idents_checked} identifier(s) across {len(skill_files)} skill "
        f"file(s) against {cost_root}"
    )
    return 0


def main() -> int:
    description = (__doc__ or "").split("\n\n", 1)[0]
    parser = argparse.ArgumentParser(description=description)
    plugin_root = Path(__file__).resolve().parent.parent  # plugins/platform/
    parser.add_argument(
        "--cost-root",
        default="/Volumes/src/central/2601",
        help="root of the source tree to verify against (default: %(default)s)",
    )
    parser.add_argument(
        "--skills-root",
        default=str(plugin_root / "skills"),
        help="root of the skills tree to scan (default: %(default)s)",
    )
    args = parser.parse_args()

    cost_root = Path(args.cost_root)
    skills_root = Path(args.skills_root)

    if not cost_root.is_dir():
        print(f"--cost-root not a directory: {cost_root}", file=sys.stderr)
        return 2

    return verify(cost_root, skills_root)


if __name__ == "__main__":
    sys.exit(main())
