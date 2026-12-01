"""House rule: no single-letter identifiers except ``_``."""

import ast
from collections.abc import Iterator
from pathlib import Path

from triage.config import PROJECT_ROOT

SOURCE_DIRS = ("triage", "evals", "tests")
SKIPPED_DIR = PROJECT_ROOT / "evals" / "fixtures"
ALLOWED = "_"


def _source_files() -> list[Path]:
    return sorted(
        path
        for directory in SOURCE_DIRS
        for path in (PROJECT_ROOT / directory).rglob("*.py")
        if SKIPPED_DIR not in path.parents
    )


def _declared_names(tree: ast.AST) -> Iterator[tuple[str, int]]:
    for node in ast.walk(tree):
        match node:
            case ast.Name(ctx=ast.Store()):
                yield node.id, node.lineno
            case ast.arg():
                yield node.arg, node.lineno
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                yield node.name, node.lineno
            case ast.TypeVar() | ast.ParamSpec() | ast.TypeVarTuple():
                yield node.name, node.lineno
            case ast.ExceptHandler(name=str()):
                yield str(node.name), node.lineno
            case ast.alias(asname=str()):
                yield str(node.asname), node.lineno
            case ast.MatchAs(name=str()) | ast.MatchStar(name=str()):
                yield str(node.name), node.lineno


def single_letter_names(source: str) -> set[str]:
    return {
        name for name, _ in _declared_names(ast.parse(source)) if len(name) == 1 and name != ALLOWED
    }


def test_no_single_letter_identifiers() -> None:
    found = [
        f"{path.relative_to(PROJECT_ROOT)}: {sorted(names)}"
        for path in _source_files()
        if (names := single_letter_names(path.read_text(encoding="utf-8")))
    ]
    assert not found, "single-letter names:\n" + "\n".join(found)


def test_checker_sees_every_declaration_kind() -> None:
    source = (
        "import os as o\n"
        "def f[T](a, *, b): pass\n"
        "try:\n    pass\nexcept ValueError as e:\n    pass\n"
        "values = [x for x in range(3)]\n"
        "key = lambda k: k\n"
        "with open('file') as h:\n    pass\n"
        "_ = [_ for _ in range(2)]\n"
    )
    assert single_letter_names(source) == {"o", "f", "T", "a", "b", "e", "x", "k", "h"}
