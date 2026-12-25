"""docs/IPC.md is all a plugin author has: every method, code, state and field is in it."""

import ast
import inspect
import re
import textwrap
from pathlib import Path

import pytest

from vnpatchmanager import ipc_service, scan_status
from vnpatchmanager.types import ScanGameSummary

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = (ROOT / "docs" / "IPC.md").read_text(encoding="utf-8")
SOURCE = Path(ipc_service.__file__).read_text(encoding="utf-8")


def _dispatched_methods() -> set:
    """Every name that ``_dispatch_rpc`` compares the method with, and the two lists it looks into."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(ipc_service.IPCServer._dispatch_rpc)))
    compared = {
        side.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "method"
        for side in node.comparators
        if isinstance(side, ast.Constant)
    }
    return compared | ipc_service._JOB_METHODS | ipc_service._STEAM_CLIENT_METHODS


def _constants(module, *endings) -> set:
    return {value for name, value in vars(module).items() if name.endswith(endings) and isinstance(value, str)}


def _section(start: str, end: str) -> str:
    return DOCUMENT[DOCUMENT.index(start):DOCUMENT.index(end)]


def test_every_method_has_a_heading_or_a_row():
    methods = _dispatched_methods()
    assert {"get_status", "stop", "scan_games", "steam_change_done"} < methods and len(methods) >= 19
    missing = {
        method for method in methods if not re.search(rf"^(### |\| )`{method}`", DOCUMENT, re.M)
    }
    assert missing == set()


def test_every_error_code_and_warning_is_in_a_table_or_the_text_of_the_results():
    codes = _constants(ipc_service, "_ERROR_CODE", "_WARNING")
    assert len(codes) >= 18
    results = _section("### Results", "The result of `scan_games` is a map")
    assert {code for code in codes if f"`{code}`" not in results} == set()


def test_every_code_in_the_table_exists():
    table = _section("| `error_code` | Jobs", "`warning_code` is")
    named = {code for row in table.splitlines()[2:] for code in re.findall(r"`(\w+)`", row.split("|")[1] if "|" in row else "")}
    assert named and named <= _constants(ipc_service, "_ERROR_CODE")


def test_every_request_error_is_explained():
    codes = set(re.findall(r"-32\d{3}", SOURCE))
    assert codes == {"-32700", "-32600", "-32601", "-32602", "-32000"}
    table = _section("### Errors", "`-32602` is newer")
    assert {code for code in codes if f"| `{code}` |" not in table} == set()


def test_every_state_is_named():
    statuses = {"queued", "running", "missing", *ipc_service._TERMINAL_JOB_STATUSES}
    states = {scan_status.NOT_SCANNED, scan_status.NOT_CONFIGURED, scan_status.COMPLETE, scan_status.PARTIAL,
              scan_status.FAILED}
    assert {name for name in statuses | states if f"`{name}`" not in DOCUMENT} == set()


def test_every_field_of_a_scanned_game_and_of_a_job_is_named():
    scan = _section("The result of `scan_games` is a map", "The daemon asks no questions")
    assert {name for name in ScanGameSummary.__annotations__ if name not in scan} == set()
    server = ipc_service.IPCServer(service=object(), socket_path=Path("unused"))
    server._accepting = True
    server._enqueue("scan_games", {})
    job = _section("### `get_job`", "### `list_jobs`")
    assert {name for name in server._list_jobs()[0] if f'"{name}"' not in job} == set()


@pytest.mark.parametrize("parameter", sorted({name for names in ipc_service._CONFIRM_PARAMS.values() for name in names}))
def test_every_confirmation_is_named(parameter):
    assert f'"{parameter}": true' in DOCUMENT


def test_every_exit_code_of_the_daemon_is_named():
    codes = {value for name, value in vars(ipc_service).items() if name.startswith("EXIT_")}
    assert len(codes) == 4
    assert {code for code in codes if f"| `{code}` |" not in DOCUMENT} == set()


def test_the_readme_leaves_the_contract_to_the_document():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme[readme.index("## IPC"):readme.index("## 🛠️ Project Structure")]
    assert "docs/IPC.md" in section and "$XDG_RUNTIME_DIR/vnpatchmanager/vnpm.sock" in section
    assert "get_job" not in section
