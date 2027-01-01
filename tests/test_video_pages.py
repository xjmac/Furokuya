"""The pages that put Microsoft's video files into the Proton folder of a game, and take them out again."""

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, pump, texts
from tests.test_game_fixes import answer, app, begin, known, open_game, shown, word  # noqa: F401
from tests.test_game_starter import steam  # noqa: F401
from tests.test_proton_change import add_build, mapping, root, user_sets  # noqa: F401
from tests.test_video_files import INSTALLS, SAVES, make_prefix, protontricks, write  # noqa: F401
from furokuya import game_fixes, video_files
from furokuya.game_fixes import FILES, GE_10, GE_11, NO, VIDEO, YES, Try
from furokuya.gui import advanced_page, fix_flow, jobs, proton_choice, undo_fixes, video_job
from furokuya.gui.dialogs import open_overlays


HELD = 'while [ ! -e "$FAKE_LOG.go" ]; do sleep 0.05; done\n' + INSTALLS  # until the test makes that file


@pytest.fixture
def compatdata(steam, protontricks):  # noqa: F811
    user_sets(steam, {APP_ID: "proton_9"})
    return make_prefix(steam)


@pytest.fixture
def tried():
    """Everything that comes before the video files."""
    for fix, name in ((GE_11, "GE-Proton 11-3"), (GE_10, "GE-Proton 10-34")):
        game_fixes.note(APP_ID, Try(VIDEO, fix, NO, shown=name))


def idle(app):  # noqa: F811
    pump(app, lambda: not jobs.busy(app))


def look(app):  # noqa: F811
    """Open "Advanced settings" and wait until it has read everything."""
    advanced_page.show(app, APP_ID, app._selected_game)
    page = open_overlays(app)[-1]
    pump(app, lambda: page.found is not None)
    return page


def press(app, page, then):  # noqa: F811
    next(item for item in page.items if item.name == video_job.NAME).press()
    pump(app, lambda: word(app).startswith(then))


def test_they_help_and_can_be_undone_with_all_fixes(app, tmp_path, steam, compatdata, protontricks, tried):  # noqa: F811
    protontricks(HELD)
    seen = []
    open_game(app, tmp_path, steam)
    moved_on = app._game_page.panel_moved_on
    app._game_page.panel_moved_on = lambda run: (moved_on(run), seen.append((run.step, texts(app._game_page._strip))))
    begin(app)
    answer(app, VIDEO, "Try video files")
    assert "Windows Media Player 9" in shown(app) and "This one changes more" in shown(app)
    app._game_page._confirm.choose("yes")
    app.update()
    assert word(app) == "Installing" and fix_flow.WHILE_INSTALLING in shown(app)
    write(tmp_path / "called.go")
    pump(app, lambda: word(app) == "Ready to try")
    assert {step for step, _texts in seen} == {1, 2, 3} and any("Step 2 of 3" in found for _step, found in seen)
    assert "Microsoft's video files are installed." in shown(app)
    idle(app)
    answer(app, "play", "Did")
    assert "You tried Microsoft's video files" in shown(app)
    answer(app, "yes", "Fixed")
    assert game_fixes.tries(APP_ID)[-1][:3] == (VIDEO, FILES, YES)
    app._game_page._confirm.choose("done")
    assert "1 fix on" in "\n".join(texts(known(app)))

    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    undo_fixes.show(app, APP_ID, app._selected_game)
    page = open_overlays(app)[-1]
    pump(app, lambda: page.found is not None)
    assert "Afterwards: Gone, newer saves kept" in texts(page.scrim)
    page.undo()
    pump(app, lambda: "before the first fix" in footer(app))
    assert not video_files.status(compatdata).there and (compatdata / "pfx" / SAVES / "save02.dat").exists()
    assert mapping(steam)[APP_ID] == "proton_9" and game_fixes.tries(APP_ID) == []


def test_when_they_do_not_help_they_go(app, tmp_path, steam, compatdata, tried):  # noqa: F811
    open_game(app, tmp_path, steam)
    begin(app)
    for value, then in ((VIDEO, "Try"), ("yes", "Installing"), ):
        answer(app, value, then)
    pump(app, lambda: word(app) == "Ready to try")
    idle(app)
    answer(app, "play", "Did")
    answer(app, "no", "No fix left")
    assert "Microsoft's video files didn't help, so they are gone again." in shown(app)
    assert not video_files.status(compatdata).there


def test_a_failure_leads_back_and_says_why(app, tmp_path, steam, compatdata, protontricks, tried):  # noqa: F811
    protontricks("echo 'no internet' >&2; exit 1")
    open_game(app, tmp_path, steam)
    begin(app)
    answer(app, VIDEO, "Try")
    app._game_page._confirm.choose("yes")
    pump(app, lambda: not jobs.busy(app) and word(app) == "Try video files")
    assert "no internet" in body(only_dialog(app)) and game_fixes.on_trial(game_fixes.tries(APP_ID)) is None
    assert not video_files.status(compatdata).there


def test_the_library_is_open_meanwhile(app, tmp_path, steam, compatdata, protontricks, tried):  # noqa: F811
    protontricks(HELD)
    open_game(app, tmp_path, steam)
    page = app._open_game_page(APP_ID, app._selected_game, app._selected_status)
    pump(app, page.running_looked_up.is_set)
    begin(app)
    answer(app, VIDEO, "Try")
    page._confirm.choose("yes")
    pump(app, lambda: "Step 2 of 3" in texts(page._strip))
    page._confirm.choose(None)
    pump(app, lambda: app._game_page is None)
    write(tmp_path / "called.go")
    pump(app, lambda: "are installed for" in footer(app) and not jobs.busy(app))
    page = app._open_game_page(APP_ID, app._selected_game, app._selected_status)
    pump(app, page.running_looked_up.is_set)
    pump(app, lambda: "You tried Microsoft's video files because of the videos. Did it help?" in shown(app))


def test_without_protontricks_the_page_says_where_to_get_it(app, tmp_path, steam, compatdata, tried, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(fix_flow, "open_link", lambda _app, address: opened.append(address))
    monkeypatch.setattr(video_files, "command", lambda _library: None)
    open_game(app, tmp_path, steam)
    begin(app)
    answer(app, VIDEO, "Protontricks is missing")
    answer(app, "get", "Protontricks is missing")
    assert opened == [fix_flow.PROTONTRICKS]
    answer(app, "skip", "No fix left")


def test_ge_proton_11_is_named_as_the_reason(app, tmp_path, steam, compatdata, tried):  # noqa: F811
    user_sets(steam, {APP_ID: "GE-Proton11-3"})
    open_game(app, tmp_path, steam)
    begin(app)
    answer(app, VIDEO, "No fix left")
    assert fix_flow.IN_THE_WAY in shown(app)


@pytest.fixture
def latest(steam, compatdata):  # noqa: F811
    """No version is set for the game, and the one it ran with has a name that says no number."""
    add_build(steam, "Proton-GE Latest", "Proton-GE Latest")
    folder = steam / "compatibilitytools.d" / "Proton-GE Latest"
    (folder / "version").write_text("1788000000 GE-Proton11-17\n")
    (compatdata / "config_info").write_text(f"11.0-100\n{folder}/files/share/fonts/\n")
    user_sets(steam, {})


def test_a_version_with_another_name_is_known_as_ge_proton_11(app, tmp_path, steam, latest, protontricks):  # noqa: F811
    open_game(app, tmp_path, steam, "Unity")
    press(app, look(app), "Not with GE-Proton 11")
    assert "This game runs with Proton-GE Latest, which is GE-Proton 11." in shown(app) and fix_flow.IN_THE_WAY in shown(app)
    app._game_page._confirm.choose("proton")
    assert open_overlays(app)[-1].title == proton_choice.TITLE
    open_overlays(app)[-1].close()
    begin(app)
    answer(app, VIDEO, "Try GE-Proton 10")  # and not the version it has


def test_files_that_no_longer_fit_the_version_are_pointed_out(app, tmp_path, steam, latest, compatdata, protontricks):  # noqa: F811
    video_files.install(APP_ID, compatdata, steam)
    open_game(app, tmp_path, steam)
    assert any("not together with GE-Proton 11" in text for text in texts(look(app).scrim))


def test_the_kept_files_come_with_a_warning_for_ge_proton_11(app, tmp_path, steam, latest, compatdata, protontricks):  # noqa: F811
    video_files.install(APP_ID, compatdata, steam)
    video_files.undo(compatdata)
    app.geometry("1000x610")
    game = {**make_game(tmp_path, vn_info={"engine": "KiriKiri"}), "library_path": str(steam)}
    pump(app, app._open_game_page(APP_ID, game, game["status_info"]).running_looked_up.is_set)
    press(app, look(app), "Video files undone")
    assert "Choose another version before you bring them back." in shown(app)
    question = app._game_page._confirm
    assert question.hints()[0] == ("A", "Done")
    pump(app, lambda: question.frame._parent_canvas.winfo_height() > 1)
    app.update()
    assert question.frame.winfo_reqheight() <= question.frame._parent_canvas.winfo_height()


@pytest.mark.parametrize("when", ["asked", "installing", "undoing"])
def test_library_works_on_every_step(app, tmp_path, steam, compatdata, protontricks, when):  # noqa: F811
    """What runs goes on, and its result is in the footer."""
    if when == "installing":
        protontricks(HELD)
    elif when == "undoing":
        video_files.install(APP_ID, compatdata, steam)
    open_game(app, tmp_path, steam)
    press(app, look(app), "Undo the video" if when == "undoing" else "Install video files?")
    if when != "asked":
        app._game_page._confirm.choose("yes")
    app._game_page._back.invoke()
    assert app._game_page is None and app._modal_controller_stack == [] and app._focused_zone == "LIBRARY"
    write(tmp_path / "called.go")
    pump(app, lambda: not jobs.busy(app))
    assert video_files.status(compatdata).ours == (when == "installing")
    assert app._game_page is None and {"asked": "", "installing": "are installed for", "undoing": "are out of"}[when] in footer(app)


def test_advanced_settings_install_undo_bring_back_and_delete(app, tmp_path, steam, compatdata):  # noqa: F811
    open_game(app, tmp_path, steam)
    press(app, look(app), "Install video files?")
    answer(app, "yes", "Installing")
    pump(app, lambda: not jobs.busy(app) and not app._game_page.confirming)
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    page = look(app)
    assert "Installed by Furokuya" in texts(page.scrim) and page.found.fixes == 1
    press(app, page, "Undo the video files?")
    assert "Carry over 1 newer file" in shown(app) and "Such as save02.dat" in shown(app)
    app._game_page._confirm.choose("yes")
    pump(app, lambda: "1 newer file came along" in footer(app) and not jobs.busy(app))
    press(app, look(app), "Video files undone")
    app._game_page._confirm.choose("back")
    pump(app, lambda: "again" in footer(app) and not jobs.busy(app))
    assert video_files.status(compatdata).ours
    press(app, look(app), "Undo the video files?")
    app._game_page._confirm.choose("yes")
    pump(app, lambda: "are out of" in footer(app) and not jobs.busy(app))
    press(app, look(app), "Video files undone")
    app._game_page._confirm.choose("delete")
    pump(app, lambda: "is deleted" in footer(app) and not jobs.busy(app))
    assert not (compatdata / video_files.FOLDER).exists()


@pytest.mark.parametrize("case, says", [("own", "Not from Furokuya"), ("never ran", "Start the game once first"), ("64", "Only for 32-bit")])
def test_advanced_settings_say_why_there_is_nothing_to_do(app, tmp_path, steam, compatdata, monkeypatch, case, says):  # noqa: F811
    if case == "own":
        video_files.install(APP_ID, compatdata, steam)
        (compatdata / video_files.FOLDER).rename(tmp_path / "gone")
    elif case == "never ran":
        (compatdata / "pfx" / "user.reg").unlink()
    else:
        monkeypatch.setattr(video_files, "is_64_bit", lambda _path: True)
    open_game(app, tmp_path, steam)
    page = look(app)
    assert says in "\n".join(texts(page.scrim)) and video_job.NAME not in [item.name for item in page.items]


@pytest.mark.parametrize("size", ["1280x800", "1000x610"])
def test_every_panel_fits(app, tmp_path, steam, compatdata, protontricks, tried, size):  # noqa: F811
    protontricks(HELD)
    app.geometry(size)
    game = {**make_game(tmp_path, vn_info={"engine": "KiriKiri"}), "library_path": str(steam)}
    page = app._open_game_page(APP_ID, game, game["status_info"])
    pump(app, page.running_looked_up.is_set)

    def fits():
        view = app._game_page._confirm.frame._parent_canvas
        pump(app, lambda: view.winfo_height() > 1)
        app.update()
        return app._game_page._confirm.frame.winfo_reqheight() <= view.winfo_height()

    begin(app)
    answer(app, VIDEO, "Try")
    assert fits()
    answer(app, "yes", "Installing")
    assert fits()
    write(tmp_path / "called.go")
    pump(app, lambda: word(app) == "Ready to try" and not jobs.busy(app))
    assert fits()
    app._game_page._confirm.choose("play")
    app._game_page._close_confirm()
    write(compatdata / "pfx" / SAVES / "save02.dat", b"two")
    app._game_page.video_files()
    pump(app, lambda: word(app).startswith("Undo the"))
    assert fits()
