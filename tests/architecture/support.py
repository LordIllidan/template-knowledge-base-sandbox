"""Source helpers for the architecture tests (AST based: imports, calls, functions)."""

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "kb"
TESTS = ROOT / "tests"


@dataclass(frozen=True)
class Module:
    path: Path
    tree: ast.Module

    @property
    def name(self) -> str:
        relative = self.path.relative_to(ROOT / "src" if self.path.is_relative_to(ROOT / "src") else ROOT)
        return ".".join(relative.with_suffix("").parts).removesuffix(".__init__")

    @property
    def rel(self) -> str:
        return self.path.relative_to(ROOT).as_posix()

    def imports(self) -> Iterator[tuple[int, str]]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                yield from ((node.lineno, alias.name) for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                yield node.lineno, node.module


def modules(folder: Path) -> list[Module]:
    return [
        Module(path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        for path in sorted(folder.rglob("*.py"))
    ]


def top(name: str) -> str:
    return name.split(".", maxsplit=1)[0]


def under(name: str, *packages: str) -> bool:
    return any(name == p or name.startswith(f"{p}.") for p in packages)
