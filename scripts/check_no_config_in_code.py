"""Fail if behaviour config has crept back into the Python: model ids, retrieval and model
numbers, or long prompt-like text. These belong in deployments/<name>/deployment.yaml and the
prompt files it names, where they are hashed into every conversation's config.

    python scripts/check_no_config_in_code.py [root]

Scans agent/**/*.py and eval/**/*.py (not their tests/), kb/indexer.py and scripts/*.py. Prints
`path:line: rule: excerpt` per finding and exits 1 if there are any. Standard library only,
so it runs in a stock python image.

Rules:
  model_id          a string (f-string parts too) that looks like a model id
  retrieval_number  a number bound to a setting name: assignment, keyword argument or default
  long_text         a string or f-string over 200 characters with a newline in it; docstrings
                    and SQL are allowed

It's pattern-based: a short string or an unlisted name gets past it. The tests that compare
request bodies with the prompt files cover what reaches the model.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

# Written so this file doesn't match itself.
MODEL_ID = re.compile(r"claude[-][a-z0-9]|BAAI[/]")
SETTING_NAME = re.compile(
    r"top_k|candidates|rrf_k|chunk_size|relevance_threshold|threshold|max_retries|timeout_s|max_tokens|temperature",
    re.IGNORECASE)
SQL_KEYWORDS = ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "CREATE")
LONG_TEXT = 200
# The bounds in config.py's validation tables are limits on settings, not settings.
EXCLUDED_TABLES = {"agent/config.py": ("RETRIEVAL_RULES", "SETTING_RULES")}
# max_retries=0 switches the SDK's own retries off; the provider's retries are config.
EXCLUDED_KEYWORDS = {("agent/provider.py", "max_retries", 0)}


def package(root: Path, name: str) -> list[Path]:
    return [p for p in sorted((root / name).rglob("*.py")) if p.relative_to(root / name).parts[0] != "tests"]


def files(root: Path) -> list[Path]:
    return [*package(root, "agent"), *package(root, "eval"),
            *[p for p in [root / "kb" / "indexer.py"] if p.is_file()], *sorted((root / "scripts").glob("*.py"))]


def is_number(node: ast.AST | None) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def target_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Attribute):
        return [target.attr]
    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) and isinstance(target.slice.value, str):
        return [target.slice.value]
    return []


def docstrings(tree: ast.Module) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def excluded_nodes(tree: ast.Module, rel: str) -> set[int]:
    tables = EXCLUDED_TABLES.get(rel, ())
    ids: set[int] = set()
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(name in tables for t in targets for name in target_names(t)):
            ids |= {id(n) for n in ast.walk(node)}
    return ids


def text_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def excerpt(value: str) -> str:
    shown = value if len(value) <= 60 else value[:57] + "..."
    return '"' + shown.replace("\n", "\\n") + '"'


def check_file(path: Path, root: Path) -> list[str]:
    rel = path.relative_to(root).as_posix()
    tree = ast.parse(path.read_text(), filename=rel)
    skip_text = docstrings(tree)
    skip_numbers = excluded_nodes(tree, rel)
    in_fstring = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    found: list[tuple[int, str, str]] = []

    def number(name: str, value: ast.AST | None, line: int) -> None:
        if is_number(value) and SETTING_NAME.search(name) and id(value) not in skip_numbers:
            found.append((line, "retrieval_number", f"{name} = {ast.unparse(value)}"))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and MODEL_ID.search(node.value):
            found.append((node.lineno, "model_id", excerpt(node.value)))
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, (ast.Tuple, ast.List)) and isinstance(node.value, (ast.Tuple, ast.List)):
                    for element, value in zip(t.elts, node.value.elts):
                        for name in target_names(element):
                            number(name, value, node.lineno)
                for name in target_names(t):
                    number(name, node.value, node.lineno)
        elif isinstance(node, ast.AnnAssign):
            for name in target_names(node.target):
                number(name, node.value, node.lineno)
        elif isinstance(node, ast.keyword) and node.arg:
            if not (isinstance(node.value, ast.Constant) and (rel, node.arg, node.value.value) in EXCLUDED_KEYWORDS):
                number(node.arg, node.value, node.value.lineno)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            for arg, default in zip(positional[len(positional) - len(args.defaults):], args.defaults):
                number(arg.arg, default, default.lineno)
            for arg, default in zip(args.kwonlyargs, args.kw_defaults):
                if default is not None:
                    number(arg.arg, default, default.lineno)
        if id(node) in skip_text or id(node) in in_fstring:
            continue
        value = text_of(node)
        if (value is not None and len(value) > LONG_TEXT and "\n" in value
                and (value.split() or [""])[0].upper() not in SQL_KEYWORDS):
            found.append((node.lineno, "long_text", excerpt(value)))
    return [f"{rel}:{line}: {rule}: {text}" for line, rule, text in sorted(set(found))]


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parent.parent
    findings = [f for path in files(root) for f in check_file(path, root)]
    for finding in findings:
        print(finding)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
