# Test architecture: rules for the tests themselves

Gates trust the tests. A test that touches I/O, depends on the clock, asserts nothing or is skipped can be
green while checking nothing, or red at random, and an agent "fixes" it by weakening it. These rules are
architecture tests over the test code: `tests/architecture/test_test_architecture.py` (`just arch`). They run
in `just check` like the production architecture tests; the change policy blocks edits to them (gate
configuration).

| Rule | What is enforced |
|---|---|
| Mirror | `tests/unit/<layer>/test_<module>.py` for `src/kb/<layer>/<module>.py`; only `fakes.py`, `conftest.py` and `__init__.py` besides |
| Isolation | unit tests import no `kb.infrastructure`, `kb.api`, `kb.bootstrap`, `kb.cli`, `kb.mcp_server`, psycopg, httpx, anthropic, testcontainers, socket, subprocess: in-memory fakes (`tests/unit/fakes.py`) only |
| No mocks | no `unittest.mock` / `pytest-mock`: fakes implement the ports and behave like the adapters |
| Determinism | unit tests: no `datetime.now`, `time.time`/`sleep`, `uuid4`, `random`: use `FakeClock` and fixed values |
| Assertions | every `test_*` function has an `assert` or `pytest.raises` |
| Naming | `test_` + at least three words, as a sentence (`test_unknown_class_is_rejected`) |
| No skips | no `pytest.mark.skip/skipif/xfail`, `pytest.skip()`, `importorskip` |
| Integration | every module in `tests/integration` is marked `pytestmark = pytest.mark.integration` and uses PostgreSQL (Testcontainers), not the in-memory fakes or SQLite |

Unit tests are the fast inner loop: no database, network, file system, real clock or sleeps, only domain and
application code with fakes. Everything that needs I/O (SQL, AGE, HTTP, MCP, CLI, RDF files) is an
integration test. Language models are never called in tests: the integration tests script the model, CI
evals replay `eval/recordings`. A rule that blocks a legitimate test is changed by a human (and becomes part
of this document), never bypassed in the test.
