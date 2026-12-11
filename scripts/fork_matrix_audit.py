#!/usr/bin/env python3
"""Audit fork-test-matrix.txt against an upstream tag (see FORK-UPGRADES.md §3).

Usage:
    python3 scripts/fork_matrix_audit.py --tag v1.0.0          # report
    python3 scripts/fork_matrix_audit.py --tag v1.0.0 --check  # exit 1 on drift

Run it after every upstream merge, before the fork matrix run. It reads git and
the working tree only (stdlib, no project imports, about a second).

Drift (fails --check):
  - matrix paths that do not exist
  - fork-owned test files (absent from the tag) missing from [files], and
    [files] entries that are upstream-owned
  - tests the fork added or changed inside upstream test files that are in
    neither [nodes] nor [adapted], and entries there now identical to the tag
  - upstream test files the fork changed that are missing from [upstream-pass]
  - test functions nested inside another function in a changed or fork test
    file (pytest never collects them; usually a bad merge insertion)

Trim candidates (review by hand, never automatic):
  - [files] entries whose imported repo modules are all identical to the tag,
    i.e. the fork patch they tested may have been retired
  - upstream test files whose fixtures or helpers the fork changed
  - upstream tests the fork renamed or removed (confirm each is deliberate)
"""
from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MATRIX = ROOT / "fork-test-matrix.txt"
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def at_tag(tag: str, path: str) -> str:
    return git("show", f"{tag}:{path}")


def sections() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    cur = None
    for line in MATRIX.read_text().splitlines():
        s = line.strip()
        if s.startswith("["):
            cur = s.strip("[]")
            out[cur] = set()
        elif cur and s and not s.startswith("#"):
            out[cur].add(s.split()[0])
    return out


def is_test(node: ast.AST) -> bool:
    return isinstance(node, FUNCS) and node.name.startswith("test")


def tests_by_id(source: str) -> tuple[dict[str, str], str]:
    """{node-suffix: ast dump} for collected test functions, plus a dump of everything else."""
    found: dict[str, str] = {}
    rest = []
    for node in ast.parse(source).body:
        if is_test(node):
            found[node.name] = ast.dump(node)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for sub in node.body:
                if is_test(sub):
                    found[f"{node.name}::{sub.name}"] = ast.dump(sub)
                else:
                    rest.append(ast.dump(sub))
            rest.append(ast.dump(ast.ClassDef(node.name, node.bases, node.keywords, [], node.decorator_list)))
        else:
            rest.append(ast.dump(node))
    return found, "\n".join(rest)


def nested_tests(source: str) -> list[str]:
    """Test functions defined inside another function body: pytest never collects them."""
    out = []
    for outer in ast.walk(ast.parse(source)):
        if isinstance(outer, FUNCS):
            out += [f"{outer.name} > {n.name}" for n in ast.walk(outer) if n is not outer and is_test(n)]
    return out


def repo_module_paths(source: str) -> set[str]:
    """Repo files a test imports."""
    paths: set[str] = set()
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
            names += [f"{node.module}.{a.name}" for a in node.names]
    for name in names:
        if name.split(".")[0] in {"tests", "conftest"}:
            continue
        base = ROOT / Path(*name.split("."))
        for cand in (base.with_suffix(".py"), base / "__init__.py"):
            if cand.is_file():
                paths.add(str(cand.relative_to(ROOT)))
    return paths


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True, help="upstream tag the fork is based on, e.g. v1.0.0")
    ap.add_argument("--check", action="store_true", help="exit 1 if the matrix has drifted")
    args = ap.parse_args()

    m = sections()
    files, nodes, adapted, upass = (m.get(k, set()) for k in ("files", "nodes", "adapted", "upstream-pass"))
    drift: list[str] = []
    review: list[str] = []

    for entry in sorted(files | nodes | adapted | upass):
        if not (ROOT / entry.split("::")[0]).is_file():
            drift.append(f"missing path: {entry}")

    all_tests = {p for p in git("ls-files", "tests").splitlines()
                 if Path(p).name.startswith("test_") and p.endswith(".py") and (ROOT / p).is_file()}
    tagged = set(git("ls-tree", "-r", "--name-only", args.tag, "--", "tests").splitlines())
    upstream = all_tests & tagged
    fork_owned = all_tests - tagged

    for p in sorted(fork_owned - files):
        drift.append(f"fork-owned test file not in [files]: {p}")
    for p in sorted(files & upstream):
        drift.append(f"[files] entry is upstream-owned (use [nodes] + [upstream-pass]): {p}")

    changed = set(git("diff", "--name-only", args.tag, "--", "tests").splitlines())
    differs: set[str] = set()
    for p in sorted(changed & upstream):
        if p not in upass:
            drift.append(f"upstream test file changed by the fork is not in [upstream-pass]: {p}")
        old, old_rest = tests_by_id(at_tag(args.tag, p))
        new, new_rest = tests_by_id((ROOT / p).read_text())
        differs |= {f"{p}::{tid}" for tid, dump in new.items() if old.get(tid) != dump}
        for tid in sorted(set(old) - set(new)):
            review.append(f"upstream test renamed or removed by the fork (confirm deliberate): {p}::{tid}")
        if old_rest != new_rest:
            module = p[:-3].replace("/", ".")
            users = sorted(f for f in fork_owned if module in (ROOT / f).read_text())
            note = f" (fork tests import it: {', '.join(users)})" if users else ""
            review.append(f"fork changed fixtures/helpers in upstream file; restore from {args.tag} "
                          f"only if no fork test needs the adaptation{note}: {p}")
    for n in sorted(differs - nodes - adapted):
        drift.append(f"fork-added/changed test in neither [nodes] nor [adapted]: {n}")
    for n in sorted((nodes | adapted) - differs):
        drift.append(f"[nodes]/[adapted] entry no longer differs from {args.tag} (drop it): {n}")
    for n in sorted(nodes & adapted):
        drift.append(f"entry is in both [nodes] and [adapted]: {n}")

    for p in sorted((changed & upstream) | fork_owned):
        for name in nested_tests((ROOT / p).read_text()):
            drift.append(f"test nested inside a function, never collected: {p}: {name}")

    src_changed = set(git("diff", "--name-only", args.tag, "--", ".", ":!tests").splitlines())
    for p in sorted(files & fork_owned):
        mods = repo_module_paths((ROOT / p).read_text())
        if mods and not (mods & src_changed):
            review.append(f"[files] entry imports only modules identical to {args.tag} "
                          f"(patch retired? check what it exercises): {p}")

    print(f"fork matrix audit against {args.tag}: {len(files)} files, {len(nodes)} nodes, "
          f"{len(adapted)} adapted, {len(upass)} upstream-pass")
    print(f"\nDrift ({len(drift)}):")
    print("\n".join(f"  {d}" for d in drift) or "  none")
    print(f"\nTrim candidates to review ({len(review)}):")
    print("\n".join(f"  {r}" for r in review) or "  none")
    return 1 if args.check and drift else 0


if __name__ == "__main__":
    sys.exit(main())
