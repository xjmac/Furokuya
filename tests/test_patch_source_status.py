"""What a scan says about the patch folder, and which patches it keeps when it could not read it."""

import io
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import cli
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.exceptions import PatchSourceError
from vnpatchmanager.gui import patch_question
from vnpatchmanager.ipc_service import IPCServer, VNPMClient, VNPMService
from vnpatchmanager.patch_repository import PatchRepository
from vnpatchmanager.scan_status import ScanStatus

SECRET = "-".join(["sample", "share", "credential"])
SMB = {
    "mode": "smb", "smb_server": "nas.example", "smb_share": "VNShare", "smb_path": "Patches",
    "smb_username": "vnuser", "smb_password": SECRET,
}


def add(folder, app_id):
    folder.mkdir(parents=True)
    (folder / "patch.json").write_text(json.dumps({"steam_app_id": app_id, "actions": []}))


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "Patches"
    add(folder / "Alpha", "900001")
    add(folder / "Beta", "900002")
    return folder


@pytest.fixture
def repo(root):
    return PatchRepository(SimpleNamespace(config={"mode": "local", "local_path": str(root)}))


@pytest.fixture
def unreadable(monkeypatch):
    """Folders that cannot be listed. Changing their mode would not stop root."""
    blocked: dict = {}
    real = os.scandir

    def scandir(path="."):
        if str(path) in blocked:
            raise blocked[str(path)]
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return blocked


def test_a_complete_scan(repo, root):
    assert repo.scan_status.state == "not_scanned"
    repo.refresh_patches()
    assert repo.scan_status == ScanStatus("complete", folder=str(root))


def test_an_empty_folder_is_complete_and_says_where_it_looked(repo, root, tmp_path):
    repo.refresh_patches()
    empty = tmp_path / "Empty"
    empty.mkdir()
    repo.cm.config["local_path"] = str(empty)
    repo.refresh_patches()
    assert repo.scan_status.state == "complete"
    assert repo.scan_status.message == f"No patches found in {empty}."
    assert repo.available_patches == {}


@pytest.mark.parametrize("config", [{"local_path": " "}, {"mode": "smb", "smb_server": "nas.example"}])
def test_nothing_is_set_up(repo, config):
    repo.refresh_patches()
    repo.cm.config = {"mode": "local", **config}
    repo.refresh_patches()
    assert repo.scan_status.state == "not_configured" and "Settings" in repo.scan_status.message
    assert repo.available_patches == {} and repo.smb_offline is False


@pytest.mark.parametrize("error, reason, words", [
    (FileNotFoundError(2, "x"), "folder_missing", "was not found"),
    (NotADirectoryError(20, "x"), "not_a_folder", "is not a folder"),
    (PermissionError(13, "x"), "not_readable", "may not read"),
    (OSError(5, "Input/output error"), "not_readable", "Input/output error"),
])
def test_a_folder_that_cannot_be_read_keeps_the_patches(repo, root, unreadable, error, reason, words):
    repo.refresh_patches()
    unreadable[str(root)] = error
    repo.refresh_patches()
    status = repo.scan_status
    assert (status.state, status.reason) == ("failed", reason)
    assert words in status.message and str(root) in status.message
    assert set(repo.available_patches) == {"900001", "900002"}
    assert repo.smb_offline is False
    unreadable.clear()
    repo.refresh_patches()
    assert repo.scan_status.state == "complete"


def test_a_missing_folder_really_is_missing(repo, root):
    repo.refresh_patches()
    root.rename(root.with_name("Away"))
    repo.refresh_patches()
    assert repo.scan_status.reason == "folder_missing"
    assert set(repo.available_patches) == {"900001", "900002"}


def test_a_file_instead_of_a_folder(repo, tmp_path):
    (tmp_path / "file").write_text("x")
    repo.cm.config["local_path"] = str(tmp_path / "file")
    repo.refresh_patches()
    assert repo.scan_status.reason == "not_a_folder"


def test_patches_of_another_folder_are_not_kept(repo, root, tmp_path):
    repo.refresh_patches()
    repo.cm.config["local_path"] = str(tmp_path / "Other")
    repo.refresh_patches()
    assert repo.scan_status.reason == "folder_missing"
    assert repo.available_patches == {}


def test_one_unreadable_folder_keeps_only_its_own_patches(repo, root, unreadable):
    repo.refresh_patches()
    unreadable[str(root / "Beta")] = PermissionError(13, "x")
    (root / "Alpha" / "patch.json").unlink()
    add(root / "Beta 2", "900003")
    repo.refresh_patches()
    assert repo.scan_status.state == "partial"
    assert repo.scan_status.warnings == (f"VNPM could not read {root / 'Beta'}.",)
    assert set(repo.available_patches) == {"900002", "900003"}
    (root / "Beta" / "patch.json").unlink()
    unreadable.clear()
    repo.refresh_patches()
    assert set(repo.available_patches) == {"900003"}


def test_a_kept_patch_comes_back_in_its_old_place(repo, root, unreadable):
    add(root / "Beta 2", "900002")
    repo.refresh_patches()
    unreadable[str(root / "Beta")] = PermissionError(13, "x")
    repo.refresh_patches()
    assert repo.available_patches["900002"]["patch_source_dir"] == str(root / "Beta")


def test_folders_beyond_a_limit_keep_their_patches(repo, monkeypatch):
    repo.refresh_patches()
    monkeypatch.setattr("vnpatchmanager.patch_repository._LocalPatchSource.MAX_FOLDERS", 2)
    repo.refresh_patches()
    assert (repo.scan_status.state, repo.scan_status.reason) == ("partial", "limit")
    assert set(repo.available_patches) == {"900001", "900002"}


def test_an_unexpected_error_is_a_failed_scan(repo):
    repo.refresh_patches()
    with patch.object(repo, "_scan_local", side_effect=RuntimeError("sample problem")):
        with pytest.raises(RuntimeError):
            repo.refresh_patches()
    assert repo.scan_status.state == "failed" and "sample problem" in repo.scan_status.message
    assert set(repo.available_patches) == {"900001", "900002"}


# --- a share ---------------------------------------------------------------------------


def answer(name, *args):
    """An error as smbprotocol raises it."""
    from smbprotocol import exceptions
    from smbprotocol.header import NtStatus, SMB2HeaderResponse

    if name.startswith("STATUS_"):
        header = SMB2HeaderResponse()
        header["status"] = getattr(NtStatus, name)
        header["data"] = exceptions.SMB2ErrorResponse()
        return exceptions.SMBResponseException(header)
    return getattr(exceptions, name)(*args)


def failed_connect(cause):
    error = ValueError(f"Failed to connect to 'nas.example:445': {cause}")
    error.__cause__ = cause
    return error


def login_errors():
    import socket

    return [
        (failed_connect(OSError(113, "No route to host")), "server_unreachable", "not reachable"),
        (failed_connect(TimeoutError("timed out")), "server_unreachable", "not reachable"),
        (failed_connect(socket.gaierror(-2, "unknown")), "server_unreachable", "no SMB server called nas.example"),
        (answer("STATUS_LOGON_FAILURE"), "login_refused", "refused the login"),
        (answer("STATUS_ACCESS_DENIED"), "login_refused", "refused the login"),
        (answer("SMBAuthenticationError", "no"), "login_refused", "refused the login"),
        (RuntimeError(f"{SECRET} is odd"), "connection_failed", "*** is odd"),
    ]


@pytest.mark.parametrize("number", range(7))
def test_why_a_server_cannot_be_used(number):
    error, reason, words = login_errors()[number]
    repo = PatchRepository(SimpleNamespace(config=dict(SMB)))
    with patch("smbclient.register_session", side_effect=error):
        repo.refresh_patches()
        repo.refresh_patches()  # no new attempt so soon, and the same reason
    assert (repo.scan_status.state, repo.scan_status.reason) == ("failed", reason)
    assert words in repo.scan_status.message
    assert SECRET not in repo.scan_status.message
    assert repo.smb_offline is True


@pytest.mark.parametrize("name, reason", [
    ("STATUS_BAD_NETWORK_NAME", "share_missing"),
    ("STATUS_NO_SUCH_FILE", "folder_missing"),
    ("STATUS_OBJECT_PATH_NOT_FOUND", "folder_missing"),
    ("STATUS_NOT_A_DIRECTORY", "not_a_folder"),
    ("STATUS_ACCESS_DENIED", "not_readable"),
    ("SMBConnectionClosed", "connection_lost"),
])
def test_why_a_share_cannot_be_used(name, reason):
    repo = PatchRepository(SimpleNamespace(config=dict(SMB)))
    with patch("smbclient.register_session"), patch("smbclient.listdir", side_effect=answer(name)), \
            patch("smbclient.scandir", side_effect=answer(name)):
        repo.refresh_patches()
    assert (repo.scan_status.state, repo.scan_status.reason) == ("failed", reason)


def test_the_map_of_another_server_is_not_kept():
    repo = PatchRepository(SimpleNamespace(config=dict(SMB)))
    repo._map_origin = ("smb", r"\\nas.example\vnshare\patches")
    repo.available_patches = {"900001": {"steam_app_id": "900001"}}
    with patch("smbclient.register_session", side_effect=OSError("down")):
        repo.refresh_patches()
        assert set(repo.available_patches) == {"900001"}
        repo.cm.config["smb_username"] = "another"
        repo.refresh_patches()
        assert set(repo.available_patches) == {"900001"}
        repo.cm.config["smb_server"] = "other.example"
        repo.refresh_patches()
        assert repo.available_patches == {}


# --- who shows it ----------------------------------------------------------------------


@pytest.fixture
def service(temp_config_dir, root):
    manager = ConfigManager()
    manager.config["local_path"] = str(root)
    manager.save_config()
    daemon = VNPMService()
    daemon.steam_scanner = MagicMock()
    daemon.steam_scanner.get_steam_root.return_value = None
    daemon.steam_scanner.get_owned_games.return_value = {}
    daemon.steam_scanner.get_installed_games.return_value = {}
    return daemon


def test_the_daemon_tells_the_state(service, root):
    assert service.get_status()["patch_source"]["state"] == "not_scanned"
    service.scan_games()
    assert service.get_status()["patch_source"] == {
        "state": "complete", "reason": "", "message": "", "folder": str(root), "warnings": [],
    }


@pytest.mark.parametrize("scanned_before", [True, False])
def test_the_daemon_says_why_there_is_no_patch(service, root, scanned_before):
    if scanned_before:
        service.scan_games()
    root.rename(root.with_name("Away"))
    result = service.apply_patch("900001")
    assert result["success"] is False
    assert result["error_code"] == "patch_source_unavailable"
    assert result["error"] == f"The patch folder {root} was not found."


def test_no_patch_in_a_folder_that_was_read(service):
    result = service.apply_patch("900009")
    assert "error_code" not in result and "No patch available" in result["error"]


def test_a_share_that_goes_away_during_the_copy(service, tmp_path):
    def gone(_log):
        raise PatchSourceError("The SMB share did not answer.", "server_not_answering")

    result = service._run_mutation(str(tmp_path), None, gone)
    assert result["error_code"] == "patch_source_unavailable" and result["error"] == "The SMB share did not answer."


def test_the_scan_job_carries_the_state(service, root, tmp_path):
    server = IPCServer(service, socket_path=tmp_path / "s.sock")
    root.rename(root.with_name("Away"))
    server.start(background=True)
    try:
        client = VNPMClient(tmp_path / "s.sock")
        record = client.wait_job(client.submit("scan_games")["job_id"], timeout=20)
    finally:
        server.stop()
    assert record["result"] == {}
    assert record["patch_source"]["reason"] == "folder_missing"


def test_the_list_command_says_it(service, root, capsys):
    root.rename(root.with_name("Away"))
    cli.cmd_list_games(None)
    assert f"Patch folder: The patch folder {root} was not found." in capsys.readouterr().out


def test_the_line_in_the_window(repo, root, unreadable):
    repo.refresh_patches()
    assert patch_question.scan_note(repo) == ""
    unreadable[str(root)] = PermissionError(13, "x")
    repo.refresh_patches()
    assert patch_question.scan_note(repo) == (
        f"VNPM may not read the patch folder {root}. The patches found before are still shown."
    )
    repo.scan_status = ScanStatus("partial", "limit", "One.", warnings=("One.", "Two."))
    assert patch_question.scan_note(repo) == "One. (1 more in the log.)"
    repo.scan_status = ScanStatus("complete")
    repo.questions = [{"patch": "p", "name": "p", "candidates": [], "answer": None}]
    assert patch_question.scan_note(repo) == "1 patch fits more than one game. Open the game to choose."


# --- the listing of a share --------------------------------------------------------------

FOLDER, FILE, LINK = 0x10, 0x20, 0x410
SYMLINK_TAG, JUNCTION_TAG, DEDUP_TAG = 0xA000000C, 0xA0000003, 0x80000013


class ListedShare:
    """A share that answers one listing per folder, and no ``stat`` at all."""

    def __init__(self, folders):
        self.folders = folders
        self.listed: list = []
        self.opened: list = []

    def scandir(self, path):
        self.listed.append(path)
        content = self.folders[path]
        if isinstance(content, Exception):
            raise content
        for name, attributes, tag in content:
            yield SimpleNamespace(name=name, smb_info=SimpleNamespace(file_attributes=attributes, ea_size=tag))

    def open_file(self, path, mode):
        self.opened.append(path)
        return io.BytesIO(json.dumps({"steam_app_id": 900001, "actions": []}).encode())

    def scan(self, repo):
        no_stat = AssertionError("one more question per file")
        with patch("smbclient.register_session"), patch("smbclient.scandir", self.scandir), \
                patch("smbclient.stat", side_effect=no_stat), patch("smbclient.listdir", side_effect=no_stat), \
                patch("smbclient.open_file", self.open_file):
            repo.refresh_patches()


BASE = r"\\nas.example\VNShare\Patches"


@pytest.fixture
def smb_repo():
    return PatchRepository(SimpleNamespace(config=dict(SMB)))


def test_one_listing_per_folder_is_enough(smb_repo):
    share = ListedShare({
        BASE: [("Alpha", FOLDER, 0), ("notes.md", FILE, 0)],
        rf"{BASE}\Alpha": [("patch.json", FILE, 0), ("data.bin", FILE, 0)],
    })
    share.scan(smb_repo)
    assert share.listed == [BASE, rf"{BASE}\Alpha"]
    assert share.opened == [rf"{BASE}\Alpha\patch.json"]
    assert smb_repo.available_patches["900001"]["patch_source_dir"] == rf"{BASE}\Alpha"
    assert smb_repo.scan_status.state == "complete"


@pytest.mark.parametrize("tag, followed", [(SYMLINK_TAG, False), (JUNCTION_TAG, False), (DEDUP_TAG, True)])
def test_links_on_a_share_are_not_followed(smb_repo, tag, followed):
    share = ListedShare({BASE: [("Again", LINK, tag)], rf"{BASE}\Again": []})
    share.scan(smb_repo)
    assert (rf"{BASE}\Again" in share.listed) is followed


def test_a_share_that_leads_back_into_itself_is_a_partial_scan(smb_repo):
    class Loop(dict):
        def __missing__(self, path):
            return [("Up", FOLDER, 0)]

    share = ListedShare(Loop())
    share.scan(smb_repo)
    assert len(share.listed) == 11
    assert (smb_repo.scan_status.state, smb_repo.scan_status.reason) == ("partial", "limit")


def test_a_folder_the_login_may_not_open_does_not_hide_the_others(smb_repo):
    share = ListedShare({
        BASE: [("Alpha", FOLDER, 0), ("Private", FOLDER, 0)],
        rf"{BASE}\Private": answer("STATUS_ACCESS_DENIED"),
        rf"{BASE}\Alpha": [("patch.json", FILE, 0)],
    })
    share.scan(smb_repo)
    assert set(smb_repo.available_patches) == {"900001"}
    assert smb_repo.scan_status.state == "partial"
    assert rf"{BASE}\Private" in smb_repo.scan_status.message


def test_a_connection_lost_halfway_keeps_the_map(smb_repo):
    share = ListedShare({BASE: [("Alpha", FOLDER, 0)], rf"{BASE}\Alpha": [("patch.json", FILE, 0)]})
    share.scan(smb_repo)
    share.folders[rf"{BASE}\Alpha"] = answer("SMBConnectionClosed", "gone")
    share.scan(smb_repo)
    assert smb_repo.scan_status.reason == "connection_lost"
    assert set(smb_repo.available_patches) == {"900001"}


@pytest.mark.parametrize("name", ["lost+found", "System Volume Information", "#recycle"])
def test_the_folders_of_the_disk_itself_do_not_make_a_scan_partial(repo, root, unreadable, name):
    (root / name).mkdir()
    unreadable[str(root / name)] = PermissionError(13, "x")
    repo.refresh_patches()
    assert repo.scan_status.state == "complete"
