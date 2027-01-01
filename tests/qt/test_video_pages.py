"""The pages that put Microsoft's video files into the Proton folder of a game, and take them out again."""

import threading

import pytest

from furokuya import game_fixes, steam_compat, video_files
from furokuya.game_fixes import FILES, GE_10, GE_11, NO, PARTLY, VIDEO, YES, Try
from furokuya.qt import closing, fix_flow, fix_words, jobs, proton_choice, undo_fixes, video_job
from furokuya.qt.dialogs import open_dialogs, open_overlays
from furokuya.qt.steam_gate import CANCELLED, FAILED
from tests.qt.helpers import click, find, resize, wait_until
from tests.qt.started_games import APP_ID, add_build, footer, host, idle, known, look, mapping, open_again, open_game, press, says, steam, top, user_sets  # noqa: F401
from tests.qt.test_game_fixes import answer, apart, begin, go, shown, word
from tests.test_video_files import INSTALLS, SAVES, make_prefix, protontricks, write  # noqa: F401

HELD = 'while [ ! -e "$FAKE_LOG.go" ]; do sleep 0.05; done\n' + INSTALLS  # until the test makes that file


@pytest.fixture(autouse=True)
def compatdata(steam, protontricks):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    return make_prefix(steam)


@pytest.fixture
def tried(compatdata):
    """Everything that comes before the video files."""
    for fix, name in ((GE_11, "GE-Proton 11-3"), (GE_10, "GE-Proton 10-34")):
        game_fixes.note(APP_ID, Try(VIDEO, fix, NO, shown=name))


def from_advanced(host, then):  # noqa: F811
    press(look(host), fix_words.VIDEO_FILES)
    wait_until(lambda: word(host).startswith(then))


def test_they_help_and_can_be_undone_with_all_fixes(host, tmp_path, steam, compatdata, protontricks, tried):  # noqa: F811
    protontricks(HELD)
    seen = []
    page = open_game(host, tmp_path, steam)
    moved_on = page.panel_moved_on
    page.panel_moved_on = lambda run: (moved_on(run), seen.append((run.step, page.view.value("step"))))
    begin(host)
    answer(host, VIDEO, "Try video files")
    assert "Windows Media Player 9" in shown(host) and "This one changes more" in shown(host)
    page._question.choose("yes")
    assert word(host) == "Installing" and fix_words.WHILE_INSTALLING in shown(host) and page.view.value("running")
    assert page.hints() == [("B", "Library")]
    write(tmp_path / "called.go")
    wait_until(lambda: word(host) == "Ready to try")
    assert {step for step, _text in seen} == {1, 2, 3} and (2, "Step 2 of 3") in seen
    assert "Microsoft's video files are installed." in shown(host) and not page.view.value("running")
    idle(host)
    answer(host, "play", "Did")
    assert "You tried Microsoft's video files" in shown(host)
    answer(host, "yes", "Fixed")
    assert game_fixes.tries(APP_ID)[-1][:3] == (VIDEO, FILES, YES)
    page._question.choose("done")
    known(host)
    assert "1 fix on" in shown(host)

    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    undo_fixes.show(host, APP_ID, page.game_data)
    undo = top(host)
    wait_until(lambda: undo.found is not None)
    assert "Afterwards: Gone, newer saves kept" in says(undo)
    undo.undo()
    wait_until(lambda: "before the first fix" in footer(host))
    assert not video_files.status(compatdata).there and (compatdata / "pfx" / SAVES / "save02.dat").exists()
    assert mapping(steam)[APP_ID] == "proton_9" and game_fixes.tries(APP_ID) == []


def test_when_they_do_not_help_they_go(host, tmp_path, steam, compatdata, tried):  # noqa: F811
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Installing"))
    wait_until(lambda: word(host) == "Ready to try")
    idle(host)
    go(host, ("play", "Did"), ("no", "No fix left"))
    assert "Microsoft's video files didn't help, so they are gone again." in shown(host)
    assert not video_files.status(compatdata).there


def test_a_failure_leads_back_and_says_why(host, tmp_path, steam, compatdata, protontricks, tried):  # noqa: F811
    protontricks("echo 'no internet' >&2; exit 1")
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Try")
    host.game_page._question.choose("yes")
    wait_until(lambda: open_dialogs(host) and not jobs.busy(host) and word(host) == "Try video files")
    assert "no internet" in open_dialogs(host)[-1].body and game_fixes.on_trial(game_fixes.tries(APP_ID)) is None
    assert not video_files.status(compatdata).there


def test_a_failure_keeps_the_window_open(host, tmp_path, steam, monkeypatch, tried):  # noqa: F811
    """The user wanted to close it, but now there is something to read."""
    kept = []
    monkeypatch.setattr(video_files, "install", lambda *_a: 1 / 0)
    monkeypatch.setattr(closing, "keep_open", lambda app: kept.append((app, len(open_dialogs(app)))))
    open_game(host, tmp_path, steam)
    how = []
    video_job.VideoJob(host, steam_compat.Place(steam, APP_ID, steam, steam), "Sample VN", how.append).install(print)
    wait_until(lambda: open_dialogs(host))
    assert kept == [(host, 0)] and how == [FAILED]


def test_it_does_not_speak_of_every_file(host, steam, monkeypatch):  # noqa: F811
    def install(_app_id, _compatdata, _library, tell):
        for done in range(5000):
            tell(1, done, 5000)
        tell(2, 0, 0)

    monkeypatch.setattr(video_files, "install", install)
    steps, how = [], []
    job = video_job.VideoJob(host, steam_compat.Place(steam, APP_ID, steam, steam), "Sample VN", how.append)
    run = job.install(lambda one: steps.append((one.step, one.percent)))
    assert job.install(steps.append) is None and how == [CANCELLED]  # one at a time
    wait_until(lambda: len(how) == 2 and not jobs.busy(host))
    assert len(steps) == 101 and steps[-1][0] == 2 and run.count == "This can take a few minutes"


def test_the_footer_says_how_far_it_is_once_the_page_is_left(host, tmp_path, steam, monkeypatch, tried):  # noqa: F811
    go_on, said = [threading.Event() for _ in range(3)], []

    def install(_app_id, _compatdata, _library, tell):
        for step, event in enumerate(go_on, 1):
            event.wait(20)
            tell(step, 0, 0)
            host.run_on_main_thread(lambda: said.append(footer(host)))

    monkeypatch.setattr(video_files, "install", install)
    page = open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Try")
    page._question.choose("yes")
    page._question.choose(None)
    go_on[1].set()
    go_on[0].set()
    wait_until(lambda: len(said) == 2)
    monkeypatch.setattr(fix_flow.jobs, "closing", lambda _app: True)
    go_on[2].set()
    wait_until(lambda: len(said) == 3)
    line = "Installing Microsoft's video files for Sample VN: step 2 of 3."
    assert said[1:] == [line, line]  # once the window is to close, the footer says that
    idle(host)


def test_files_the_user_has_undone_since_are_not_undone_again(host, tmp_path, steam, compatdata, tried):  # noqa: F811
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Try"), ("yes", "Installing"))
    wait_until(lambda: word(host) == "Ready to try")
    idle(host)
    answer(host, "play", "Did")
    video_files.undo(compatdata)
    answer(host, "no", "No fix left")
    assert not open_dialogs(host) and not video_files.status(compatdata).there


def test_the_library_is_open_meanwhile(host, tmp_path, steam, protontricks, tried):  # noqa: F811
    protontricks(HELD)
    page = open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Try")
    page._question.choose("yes")
    wait_until(lambda: page.view.value("step") == "Step 2 of 3")
    page._question.choose(None)
    assert not page.is_open and host.pages.zone == "LIBRARY"
    write(tmp_path / "called.go")
    wait_until(lambda: "are installed for" in footer(host) and not jobs.busy(host))
    open_again(host)
    assert "You tried Microsoft's video files because of the videos. Did it help?" in shown(host)


def test_the_page_of_the_game_that_is_open_again_hears_of_the_end(host, tmp_path, steam, protontricks, tried):  # noqa: F811
    protontricks(HELD)
    page = open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Try")
    page._question.choose("yes")
    page._question.choose(None)
    open_again(host)
    assert page._question is None and not page.view.value("advising")
    write(tmp_path / "called.go")
    wait_until(lambda: "Did it help?" in shown(host))
    assert page._question is None


def test_without_protontricks_the_page_says_where_to_get_it(host, tmp_path, steam, tried, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(fix_flow, "open_link", lambda _app, address: opened.append(address))
    monkeypatch.setattr(video_files, "command", lambda _library: None)
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Protontricks is missing"), ("get", "Protontricks is missing"))
    assert opened == [fix_flow.PROTONTRICKS]
    answer(host, "skip", "No fix left")
    host.game_page._question.choose("done")
    from_advanced(host, "Protontricks is missing")
    assert [button.text for button in host.game_page._question.buttons] == ["Get Protontricks", "Cancel"]


def test_a_kirikiri_game_with_ge_proton_11_gets_another_version_and_then_the_files(host, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "GE-Proton11-3"})
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "Not with GE-Proton 11")
    assert fix_words.IN_THE_WAY in shown(host) and "Microsoft's video files are next," in shown(host)
    host.game_page._question.choose("proton")
    choice = top(host)
    assert choice.title == proton_choice.TITLE
    wait_until(lambda: choice.choice is not None)
    choice.go_back()
    known(host)  # the page of the game
    user_sets(steam, {APP_ID: "proton_9"})
    begin(host)
    answer(host, VIDEO, "Try video files")  # and not GE-Proton 11 again
    assert "more than 40 such games" in shown(host)


def test_who_skips_the_files_is_not_sent_to_another_version(host, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "GE-Proton11-3"})
    open_game(host, tmp_path, steam)
    begin(host)
    go(host, (VIDEO, "Not with"), ("skip", "No fix left"))
    assert fix_words.IN_THE_WAY not in shown(host) and "Microsoft's video files" in shown(host)


def test_ge_proton_11_stays_when_it_helped(host, tmp_path, steam):  # noqa: F811
    user_sets(steam, {APP_ID: "GE-Proton11-3"})
    game_fixes.note(APP_ID, Try(VIDEO, GE_11, PARTLY, "GE-Proton11-3", "proton_9", "GE-Proton 11-3"))
    open_game(host, tmp_path, steam)
    begin(host)
    answer(host, VIDEO, "No fix left")
    assert fix_words.IN_THE_WAY in shown(host)


@pytest.fixture
def latest(steam, compatdata):  # noqa: F811
    """No version is set for the game, and the one it ran with has a name that says no number."""
    add_build(steam, "Proton-GE Latest", "Proton-GE Latest")
    folder = steam / "compatibilitytools.d" / "Proton-GE Latest"
    (folder / "version").write_text("1788000000 GE-Proton11-17\n")
    (compatdata / "config_info").write_text(f"11.0-100\n{folder}/files/share/fonts/\n")
    user_sets(steam, {})


def test_a_version_with_another_name_is_known_as_ge_proton_11(host, tmp_path, steam, latest):  # noqa: F811
    open_game(host, tmp_path, steam, "Unity")
    from_advanced(host, "Not with GE-Proton 11")
    assert "This game runs with Proton-GE Latest, which is GE-Proton 11." in shown(host) and fix_words.IN_THE_WAY in shown(host)
    host.game_page._question.choose("proton")
    choice = top(host)
    assert choice.title == proton_choice.TITLE
    choice.go_back()  # to where the way to this page began
    assert top(host).title == "Advanced settings"
    top(host).close()
    begin(host)
    answer(host, VIDEO, "Try GE-Proton 10")  # and not the version it has


def test_files_that_no_longer_fit_the_version_are_pointed_out(host, tmp_path, steam, latest, compatdata):  # noqa: F811
    video_files.install(APP_ID, compatdata, steam)
    open_game(host, tmp_path, steam)
    assert "not together with GE-Proton 11" in says(look(host))


def test_the_kept_files_come_with_a_warning_for_ge_proton_11(host, tmp_path, steam, latest, compatdata):  # noqa: F811
    video_files.install(APP_ID, compatdata, steam)
    video_files.undo(compatdata)
    resize(host.box, 1000, 610)
    page = open_game(host, tmp_path, steam)
    from_advanced(host, "Video files undone")
    assert "Choose another version before you bring them back." in shown(host) and page.hints()[0] == ("A", "Done")
    panel = find(host.box, "gamePanel")
    wait_until(lambda: panel.height() > 1)
    assert page.view.value("panelHeight") <= panel.height()


@pytest.mark.parametrize("when", ["asked", "installing", "undoing"])
def test_library_works_on_every_step(host, tmp_path, steam, compatdata, protontricks, when):  # noqa: F811
    """What runs goes on, and its result is in the footer."""
    if when == "installing":
        protontricks(HELD)
    elif when == "undoing":
        video_files.install(APP_ID, compatdata, steam)
    page = open_game(host, tmp_path, steam)
    from_advanced(host, "Undo the video" if when == "undoing" else "Install video files?")
    if when != "asked":
        page._question.choose("yes")
    click(find(host.box, "gameBack"))
    wait_until(lambda: not page.is_open)
    assert host.pages.zone == "LIBRARY"
    write(tmp_path / "called.go")
    idle(host)
    assert video_files.status(compatdata).ours == (when == "installing")
    assert not page.is_open and {"asked": "", "installing": "are installed for", "undoing": "are out of"}[when] in footer(host)


def test_advanced_settings_install_undo_bring_back_and_delete(host, tmp_path, steam, compatdata):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    from_advanced(host, "Install video files?")
    answer(host, "yes", "Installing")
    wait_until(lambda: not jobs.busy(host) and not page.confirming)
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    settings = look(host)
    assert "Installed by Furokuya" in says(settings) and settings.found.fixes == 1
    press(settings, fix_words.VIDEO_FILES)
    wait_until(lambda: word(host) == "Undo the video files?")
    assert "Carry over 1 newer file" in shown(host) and "Such as save02.dat" in shown(host)
    assert page.hints()[0] == ("A", "Cancel")  # a press too many undoes nothing
    page._question.choose("yes")
    wait_until(lambda: "1 newer file came along" in footer(host) and not jobs.busy(host))
    assert "Undone. The Proton folder with them is still kept" in says(look(host))
    top(host).close()
    from_advanced(host, "Video files undone")
    page._question.choose("back")
    wait_until(lambda: "again" in footer(host) and not jobs.busy(host))
    assert video_files.status(compatdata).ours
    from_advanced(host, "Undo the video files?")
    page._question.choose("yes")
    wait_until(lambda: "are out of" in footer(host) and not jobs.busy(host))
    from_advanced(host, "Video files undone")
    page._question.choose("delete")
    wait_until(lambda: "is deleted" in footer(host) and not jobs.busy(host))
    assert not (compatdata / video_files.FOLDER).exists()


@pytest.mark.parametrize("case, text", [("own", "Not from Furokuya"), ("never ran", "Start the game once first"), ("64", "Only for 32-bit")])
def test_advanced_settings_say_why_there_is_nothing_to_do(host, tmp_path, steam, compatdata, monkeypatch, case, text):  # noqa: F811
    if case == "own":
        video_files.install(APP_ID, compatdata, steam)
        (compatdata / video_files.FOLDER).rename(tmp_path / "gone")
    elif case == "never ran":
        (compatdata / "pfx" / "user.reg").unlink()
    else:
        monkeypatch.setattr(video_files, "is_64_bit", lambda _path: True)
    open_game(host, tmp_path, steam)
    page = look(host)
    assert text in says(page) and fix_words.VIDEO_FILES not in [item.name for item in page.items]


def test_a_folder_that_cannot_be_read_is_said(host, tmp_path, steam, monkeypatch):  # noqa: F811
    page = open_game(host, tmp_path, steam)
    monkeypatch.setattr(video_files, "command", lambda _library: 1 / 0)
    press(look(host), fix_words.VIDEO_FILES)
    wait_until(lambda: "could not read" in footer(host))
    assert page._question is None and not open_overlays(host)


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_every_panel_fits(host, tmp_path, steam, compatdata, protontricks, tried, width, height):  # noqa: F811
    protontricks(HELD)
    resize(host.box, width, height)
    page = open_game(host, tmp_path, steam)

    def fits():
        panel = find(host.box, "gamePanel")
        wait_until(lambda: panel.property("visible") and panel.height() > 1)
        assert page.view.value("panelHeight") <= panel.height() and apart(page), word(host)

    user_sets(steam, {APP_ID: "GE-Proton11-3"})
    begin(host)
    answer(host, VIDEO, "Not with")
    fits()
    page._question.choose(None)
    user_sets(steam, {APP_ID: "proton_9"})
    answer(host, VIDEO, "Try")
    fits()
    answer(host, "yes", "Installing")
    fits()
    write(tmp_path / "called.go")
    wait_until(lambda: word(host) == "Ready to try" and not jobs.busy(host))
    fits()
    page._question.choose(None)
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    from_advanced(host, "Undo the")
    fits()
