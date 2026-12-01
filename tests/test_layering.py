"""One-directional layering, checked on the AST of every module (no imports are executed)."""

import ast
from pathlib import Path

from triage.config import PROJECT_ROOT

ALLOWED_FOR_FIXTURE = {"triage.enums", "triage.models"}


def _imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not node.level, f"{path}: relative imports hide the layering; use absolute ones"
            assert node.module
            if node.module in {"triage", "evals"}:  # ``from triage import cli`` names a module
                modules.update(f"{node.module}.{alias.name}" for alias in node.names)
            else:
                modules.add(node.module)
    return modules


def _under(modules: set[str], package: str) -> set[str]:
    return {name for name in modules if name == package or name.startswith(f"{package}.")}


def _all_imports(directory: str) -> dict[Path, set[str]]:
    return {
        path: _imported_modules(path)
        for path in sorted((PROJECT_ROOT / directory).rglob("*.py"))
        if "fixtures" not in path.parts
    }


def test_triage_never_imports_evals() -> None:
    offenders = {
        path.name: _under(modules, "evals") for path, modules in _all_imports("triage").items()
    }
    assert {name: found for name, found in offenders.items() if found} == {}


def test_evals_never_import_cli() -> None:
    offenders = {
        path.name: _under(modules, "triage.cli") for path, modules in _all_imports("evals").items()
    }
    assert {name: found for name, found in offenders.items() if found} == {}


def test_graders_do_not_import_tools() -> None:
    modules = _imported_modules(PROJECT_ROOT / "evals" / "graders.py")
    assert _under(modules, "triage.tools") == set()


def test_fixture_imports_only_enums_and_models_from_triage() -> None:
    modules = _imported_modules(PROJECT_ROOT / "triage" / "fixture.py")
    assert _under(modules, "triage") <= ALLOWED_FOR_FIXTURE
    assert _under(modules, "evals") == set()
