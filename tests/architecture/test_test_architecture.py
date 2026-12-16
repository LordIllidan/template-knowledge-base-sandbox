"""Architecture of the tests themselves (docs/references/test-architecture.md). Unit tests are fast, isolated
and deterministic, mirror the module they test, and every test asserts something. Tests that break these
rules pass while checking nothing, or fail at random."""

import ast
import re

from tests.architecture.support import ROOT, SRC, TESTS, Module, modules, top, under

UNIT = modules(TESTS / "unit")
INTEGRATION = modules(TESTS / "integration")
ALL_TESTS = UNIT + INTEGRATION
SUPPORT_FILES = {"__init__.py", "conftest.py", "fakes.py"}
TEST_NAME = re.compile(r"^test_[a-z0-9]+(_[a-z0-9]+){2,}$")
IO_MODULES = {
    "socket",
    "subprocess",
    "psycopg",
    "psycopg_pool",
    "httpx",
    "requests",
    "anthropic",
    "testcontainers",
    "urllib",
}
NON_DETERMINISTIC = re.compile(
    r"\b(datetime\.now|datetime\.utcnow|date\.today|time\.time|time\.sleep|time\.monotonic|uuid\.uuid[14]|random\.)\("
)
SKIPS = re.compile(r"pytest\.mark\.(skip|skipif|xfail)\b|pytest\.skip\(|unittest\.skip|pytest\.importorskip\(")


def functions_under_test(module: Module) -> list[ast.FunctionDef]:
    return [n for n in module.tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]


def test_unit_tests_mirror_the_module_they_test() -> None:
    problems = []
    for module in UNIT:
        relative = module.path.relative_to(TESTS / "unit")
        if relative.name in SUPPORT_FILES:
            continue
        tested = SRC / relative.parent / relative.name.removeprefix("test_")
        if not relative.name.startswith("test_") or not tested.exists():
            problems.append(f"{module.rel}: no module {tested.relative_to(ROOT).as_posix()}")
    assert problems == [], "unit tests live at tests/unit/<layer>/test_<module>.py next to src/kb/<layer>/<module>.py"


def test_unit_tests_cover_only_domain_and_application_without_io() -> None:
    problems = [
        f"{m.rel}:{line} imports {name}"
        for m in UNIT
        for line, name in m.imports()
        if top(name) in IO_MODULES
        or under(name, "kb.infrastructure", "kb.api", "kb.bootstrap", "kb.cli", "kb.mcp_server")
    ]
    assert problems == [], "unit tests use the fakes in tests/unit/fakes.py; I/O belongs to tests/integration"


def test_unit_tests_are_deterministic() -> None:
    problems = [
        f"{m.rel}:{number}: {line.strip()}"
        for m in UNIT
        for number, line in enumerate(m.path.read_text(encoding="utf-8").splitlines(), start=1)
        if NON_DETERMINISTIC.search(line)
    ]
    assert problems == [], "use FakeClock and fixed values instead of the clock, sleeping or randomness"


def test_no_test_uses_a_mocking_framework() -> None:
    problems = [
        f"{m.rel}:{line} imports {name}"
        for m in ALL_TESTS
        for line, name in m.imports()
        if under(name, "unittest.mock", "pytest_mock", "mock")
    ]
    assert problems == [], "fakes implement the ports (tests/unit/fakes.py); mocks test the wiring, not behaviour"


def test_every_test_asserts_something() -> None:
    problems = []
    for module in ALL_TESTS:
        for test in functions_under_test(module):
            body = ast.unparse(test)
            if not any(isinstance(n, ast.Assert) for n in ast.walk(test)) and "pytest.raises" not in body:
                problems.append(f"{module.rel}: {test.name}")
    assert problems == [], "a test without assert or pytest.raises passes whatever the code does"


def test_every_test_is_named_as_a_sentence() -> None:
    problems = [f"{m.rel}: {t.name}" for m in ALL_TESTS for t in functions_under_test(m) if not TEST_NAME.match(t.name)]
    assert problems == [], "test names say what is checked, e.g. test_unknown_class_is_rejected"


def test_no_test_is_skipped() -> None:
    problems = [m.rel for m in ALL_TESTS if SKIPS.search(m.path.read_text(encoding="utf-8"))]
    assert problems == [], "a skipped test checks nothing: fix it, or delete it with a human's approval"


def test_integration_tests_are_marked_and_use_the_real_database() -> None:
    problems = []
    for module in INTEGRATION:
        if module.path.name in SUPPORT_FILES - {"conftest.py"}:
            continue
        text = module.path.read_text(encoding="utf-8")
        if "pytestmark = pytest.mark.integration" not in text:
            problems.append(f"{module.rel}: missing pytestmark = pytest.mark.integration")
        if re.search(r"sqlite|InMemoryKnowledgeBase|tests\.unit", text):
            problems.append(f"{module.rel}: integration tests run against PostgreSQL, not in-memory fakes")
    assert problems == []
