"""The library's stage, its columns, and that only the covers on screen are built."""

import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtTest import QTest

from furokuya.qt import library
from furokuya.qt import stage as stage_code
from furokuya.qt.constants import APPLY, GET_PATCH, PLAY
from furokuya.qt.furoko import LOOKS, backdrop
from furokuya.qt.library_layout import layout_for, stage_height
from furokuya.qt.look import stage_ground
from furokuya.qt.theme import COLOR_CANVAS
from tests.qt.helpers import click, find, move_to, resize, wait_until
from tests.qt.test_library import _backup, arm


def _live(window) -> list:
    """Cover delegates that exist now. A grid builds only the ones in view."""
    return [name for name, _y in _placed(window)]


def _placed(window) -> list:
    found = []

    def walk(item) -> None:
        if item is None:
            return
        name = item.objectName()
        if len(name) > 4 and name.startswith("card") and name[4:].isdigit():
            found.append((name, item.y()))
        for child in item.childItems():
            walk(child)

    walk(window.window.contentItem())
    return found


def _channels(color: str) -> tuple:
    name = QColor(color).name()
    return tuple(int(name[index:index + 2], 16) for index in (1, 3, 5))


def _between(color: str, start: str, end: str, slack: int = 2) -> bool:
    got, left, right = _channels(color), _channels(start), _channels(end)
    return all(min(one, two) - slack <= value <= max(one, two) + slack for value, one, two in zip(got, left, right))


def _look(app_id: str) -> str:
    return LOOKS[zlib.crc32(str(app_id).encode()) % len(LOOKS)]


def _visible_id(window, flick) -> str:
    """A cover whose whole cell is inside the grid, so a click lands on the cover."""
    library = window.host.library
    columns = max(1, library.columns)
    cell = library.cellHeight
    top = float(flick.property("contentY"))
    bottom = top + float(flick.height())
    for index, app_id in enumerate(library.shown.ids()):
        row = index // columns
        cell_top = row * cell
        if cell_top >= top - 0.5 and cell_top + cell <= bottom + 0.5:
            return app_id
    raise AssertionError(f"no cover is fully in view at {top}")


def _drag(window, item, dy: int) -> None:
    """Move the pointer this far while the button is down. A positive dy goes down the screen."""
    window.window.requestActivate()
    QGuiApplication.processEvents()
    start = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    window_ = window.window
    QTest.mousePress(window_, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start, 0)
    for step in range(1, 5):
        QTest.mouseMove(window_, QPoint(start.x(), start.y() + dy * step // 4), 0)
        QGuiApplication.processEvents()
    QTest.mouseRelease(window_, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(start.x(), start.y() + dy), 0)


def _select(window, app_id: str) -> None:
    window.host._input._load()
    assert window.host._input.screen.focus_on(app_id)
    window.host._input.publish(scroll=False, mark=False)


def test_columns_follow_the_window_and_a_short_one_has_no_stage(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{"id": "900001", "title": "Sample VN", "patch": True}])
    resize(empty, 1280, 800)
    scan()
    library = empty.host.library
    for width, height in ((1000, 610), (1280, 800), (1920, 1080), (3840, 2160)):
        resize(empty, width, height)
        want = layout_for(width, height)
        assert library.columns == want.columns
        assert library.coverWidth == want.cover[0]
        assert library.coverHeight == want.cover[1]
        assert library.staged is True
        assert empty.host.stage.shown is True
    resize(empty, 1280, 520)
    short = layout_for(1280, 520)
    assert short.staged is False
    assert short.columns == 6
    assert short.cover == (186, round(186 * 1.345))
    assert library.columns == 6
    assert library.coverWidth == 186
    assert library.staged is False
    assert empty.host.stage.shown is False


def test_the_stage_names_the_step_and_takes_its_colour_off_the_window_thread(empty, monkeypatch, tmp_path):
    ready = tmp_path / "ready"
    played = tmp_path / "played"
    backed = tmp_path / "backed"
    ready.mkdir()
    played.mkdir()
    backed.mkdir()
    _backup(backed)
    specs = [
        {"id": "900001", "title": "Sample Alpha", "patch": True, "path": str(ready)},
        {"id": "900002", "title": "Sample Beta", "plus": True},
        {"id": "900004", "title": "Sample Delta", "path": str(played)},
        {"id": "900011", "title": "Sample Part One", "vn_id": "v9001", "lang": "ja"},
        {"id": "900012", "title": "Sample Part Two", "vn_id": "v9001", "lang": "ja"},
    ]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    resize(empty, 1280, 800)
    scan()
    stage = empty.host.stage
    wait_until(lambda: stage.shown and stage.button == APPLY and stage.ground != COLOR_CANVAS)
    assert stage.worker_ident not in (0, threading.get_ident())
    size = (1280, stage_height(1280, 800))
    assert stage.ground == stage_ground(backdrop("900001", size, with_her=True))
    assert find(empty, "stageButton") is not None
    assert find(empty, "stageTitle").property("text") == "Sample Alpha"

    _select(empty, "900002")
    wait_until(lambda: stage.button == GET_PATCH)
    _select(empty, "900004")
    wait_until(lambda: stage.button == PLAY)
    _select(empty, "900011")
    wait_until(lambda: "One of 2 games." in stage.facts)

    empty.host._patch_run = type("Run", (), {"app_id": "900001"})()
    _select(empty, "900001")
    wait_until(lambda: stage.word == "Patching" and stage.button == "Open")
    assert stage.line == "The page of the game shows how far it is."
    empty.host._patch_run = None

    empty.host.repo.questions.append({"answer": None, "candidates": [{"app_id": "900004"}]})
    _select(empty, "900002")
    _select(empty, "900004")
    wait_until(lambda: stage.word == "Is this your patch?")
    assert stage.line == "A patch may be for this game."
    assert stage.button == "Open"


def test_a_fast_move_fades_from_one_game_to_the_next(empty, monkeypatch, tmp_path):
    ids = []
    seen = set()
    number = 900300
    while len(ids) < 3 and number < 900400:
        look = _look(str(number))
        if look not in seen:
            seen.add(look)
            ids.append(str(number))
        number += 1
    specs = [{"id": app_id, "title": f"Sample Fade {app_id}"} for app_id in ids]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    resize(empty, 1280, 800)
    scan()
    stage = empty.host.stage
    size = (1280, stage_height(1280, 800))
    grounds = {app_id: stage_ground(backdrop(app_id, size, with_her=True)) for app_id in ids}
    assert len(set(grounds.values())) == 3
    first, _middle, last = ids
    _select(empty, first)
    wait_until(lambda: stage.ground == grounds[first] and not stage._fading)
    sampled = []
    stage.groundChanged.connect(lambda: sampled.append(stage.ground))
    _select(empty, _middle)
    _select(empty, last)
    wait_until(lambda: stage.ground == grounds[last] and not stage._fading and stage.last_fade > 0)
    assert sampled
    steps = [(first, _middle), (_middle, last), (first, last)]
    for color in sampled:
        assert any(_between(color, grounds[one], grounds[two]) for one, two in steps), color


def _covers(empty, monkeypatch, tmp_path, count=30):
    specs = [{"id": str(900700 + index), "title": f"Sample Row {index:02d}"} for index in range(count)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    resize(empty, 1280, 800)
    scan()
    find(empty, "libraryContent").forceLayout()
    stage = empty.host.stage
    wait_until(lambda: stage.shown and stage._showing is not None and not stage._fading)
    return stage, empty.host.library


def test_a_sweep_along_a_row_shows_every_game(empty, monkeypatch, tmp_path):
    """A tenth of a second for each cover. Waiting for the pointer to rest used to skip them all."""
    stage, library = _covers(empty, monkeypatch, tmp_path)
    row = library._order[:library.columns]
    seen = set()
    stage.changed.connect(lambda: seen.add(stage._fading_to[0]) if stage._fading_to else None)
    move_to(find(empty, "card" + row[-1]))
    wait_until(lambda: library._focused_app_id == row[-1] and stage._showing[0] == row[-1] and not stage._fading)
    wait_until(lambda: {key[0] for key in stage._cache} >= set(row))  # its neighbours are prepared
    seen.clear()
    for app_id in reversed(row):
        move_to(find(empty, "card" + app_id))
        assert library._focused_app_id == app_id
        end = time.monotonic() + 0.1
        wait_until(lambda: time.monotonic() >= end)  # noqa: B023
    wait_until(lambda: not stage._fading and stage._showing[0] == row[0])
    assert seen >= set(row[:-1])


def test_the_way_up_to_the_button_selects_nothing(empty, monkeypatch, tmp_path):
    stage, library = _covers(empty, monkeypatch, tmp_path)
    low = library._order[library.columns]
    empty.host._input._point_timer.setInterval(60_000)
    card = find(empty, "card" + low)
    start = card.mapToScene(QPointF(card.width() / 2, 6))
    move_to(card, start.x() - 20, start.y())
    move_to(card, start.x(), start.y())
    assert library._focused_app_id == low
    for step in range(1, 10):
        move_to(card, start.x(), start.y() - step * 12)
    assert library._focused_app_id == low


def test_pictures_beside_the_selected_game_are_prepared_and_kept_in_bounds(empty, monkeypatch, tmp_path):
    stage, library = _covers(empty, monkeypatch, tmp_path)
    at = library.columns + 1
    near = library.beside(library._order[at])
    assert set(near[:2]) == {library._order[at - 1], library._order[at + 1]}
    assert library.beside("1") == []
    wait_until(lambda: len(stage._cache) >= library.columns)
    for app_id in library._order[::3]:
        _select(empty, app_id)
        wait_until(lambda: stage._showing and stage._showing[0] == app_id)  # noqa: B023
        assert len(stage._cache) <= stage._most_kept() <= 24


def test_a_picture_from_before_new_art_came_is_not_shown(empty, monkeypatch, tmp_path):
    stage, library = _covers(empty, monkeypatch, tmp_path)
    key = stage._showing
    old = stage._cache[key]
    stage.note_art(key[0])
    stage._on_ready((0, key), old[0], old[1])
    assert key not in stage._cache
    wait_until(lambda: key in stage._cache)


def test_only_the_covers_on_screen_are_built(empty, monkeypatch, tmp_path):
    specs = [{"id": str(901000 + index), "title": f"Sample VN {index:04d}"} for index in range(1000)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    assert empty.host.library.shown.rowCount() == 1000
    live = _live(empty)
    assert 0 < len(live) < 80
    assert "card901000" in live
    flick = find(empty, "libraryContent")
    wait_until(lambda: flick.property("contentHeight") > flick.height() + 50)
    most = max(0, flick.property("contentHeight") - flick.height())
    flick.setProperty("contentY", most)
    placed = []
    try:
        def scrolled() -> bool:
            nonlocal placed
            placed = _placed(empty)
            names = [name for name, _y in placed]
            return "card901000" not in names and "card901999" in names

        wait_until(scrolled)
    except AssertionError:
        raise AssertionError(
            f"y={flick.property('contentY')} most={most} current={flick.property('currentIndex')} "
            f"n={len(placed)} places={sorted(placed)[:8]} .. {sorted(placed)[-8:]}"
        ) from None
    assert len(_live(empty)) < 80


def test_opening_a_game_comes_back_to_the_same_place(empty, monkeypatch, tmp_path):
    specs = [{"id": str(900500 + index), "title": f"Sample Page {index:02d}"} for index in range(40)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    library = empty.host.library
    flick = find(empty, "libraryContent")
    wait_until(lambda: flick.property("contentHeight") > flick.height() + 50)
    flick.setProperty("contentY", 120)
    wait_until(lambda: abs(flick.property("contentY") - 120) < 1)
    app_id = _visible_id(empty, flick)
    card = find(empty, "card" + app_id)
    # A drag moves the list and does not open the game. The finger going down shows what is above.
    _drag(empty, card, 80)
    QGuiApplication.processEvents()
    assert not empty.host.pages.gameOpen
    assert flick.property("contentY") < 100
    flick.setProperty("contentY", 120)
    wait_until(lambda: abs(flick.property("contentY") - 120) < 1)
    card = find(empty, "card" + app_id)
    click(card)
    wait_until(lambda: empty.host.pages.gameOpen and empty.host.pages.gameAppId == app_id)
    empty.host.pages.closeGame()
    wait_until(lambda: not empty.host.pages.gameOpen and abs(flick.property("contentY") - 120) < 1)
    assert library._focused_app_id == app_id
    assert empty.host.input.focusName == app_id


def test_the_list_keeps_the_selected_game_and_is_not_saved(empty, monkeypatch, tmp_path):
    specs = [
        {"id": "900001", "title": "Sample Alpha", "patch": True},
        {"id": "900002", "title": "Sample Beta"},
    ]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    _select(empty, "900002")
    wait_until(lambda: empty.host.library._focused_app_id == "900002")
    empty.host.shell.switchView()
    wait_until(lambda: empty.host.shell.viewName == "List" and empty.host.library.columns == 1)
    assert empty.host.library._focused_app_id == "900002"
    assert empty.host.library.cellHeight >= 44
    assert find(empty, "card900002").property("title") == "Sample Beta"
    assert "view" not in empty.host.config_manager.config
    empty.host.shell.switchView()
    wait_until(lambda: empty.host.shell.viewName == "Posters")
    assert empty.host.library._focused_app_id == "900002"
    QGuiApplication.processEvents()


def test_only_a_file_is_read_in_the_loader_thread(empty):
    """That thread holds a lock while it asks Python, and the window can wait for the lock while it runs Python."""
    qml = Path(library.__file__).parent / "qml"
    loads = {path.name for path in qml.rglob("*.qml") if "asynchronous: true" in path.read_text(encoding="utf-8")}
    assert loads == {"ColumnPage.qml", "Main.qml"}  # the lake behind a page
    assert empty.host.lake.startswith("file:")
    assert 'picture.asynchronous = address.startsWith("file:")' in (qml / "controls" / "Cover.qml").read_text(encoding="utf-8")


def test_the_pointer_selects_each_cover_it_rests_on(empty, monkeypatch, tmp_path):
    """Also when it comes straight from another cover, or a key moved the focus away in between."""
    ids = [str(902000 + number) for number in range(12)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{"id": app_id, "title": f"Sample {app_id}"} for app_id in ids])
    resize(empty, 1280, 800)
    scan()
    library, window = empty.host.library, empty.window
    wait_until(lambda: find(empty, "card" + ids[0]).height() > 0)

    def move(app_id: str, by: int = 0) -> None:
        card = find(empty, "card" + app_id)
        QTest.mouseMove(window, card.mapToScene(QPointF(card.width() / 2 + by, card.height() / 3)).toPoint())

    move(ids[5])  # where the pointer lay when the window came
    for app_id in (ids[1], ids[2], ids[3], ids[2], ids[1], ids[4], ids[1]):
        move(app_id)
        wait_until(lambda app_id=app_id: library._focused_app_id == app_id)
    empty.host.handleAction("RIGHT")
    assert library._focused_app_id == ids[2]
    move(ids[1], 5)
    wait_until(lambda: library._focused_app_id == ids[1])
    move(ids[3])
    move(ids[4])  # only on the way
    wait_until(lambda: library._focused_app_id == ids[4])
    empty.host.shell.switchView()
    wait_until(lambda: find(empty, "card" + ids[1]).y() == library.cellHeight < 100)
    for app_id in ids[1:4]:
        move(app_id)
        wait_until(lambda app_id=app_id: library._focused_app_id == app_id)


def test_the_stage_asks_once_what_vndb_said(empty, monkeypatch, tmp_path):
    """The scanner goes through every novel it knows, which is too slow for each move and each step of a resize."""
    from furokuya.qt import vndb_details

    asked = []
    monkeypatch.setattr(empty.host.vndb_scanner, "stored_details", lambda vn_id: asked.append(vn_id) or {"developer": "Sample"})
    vndb_details.forget(empty.host)
    for _move in range(3):
        assert vndb_details.stored(empty.host, "v900001") == {"developer": "Sample"}
    assert asked == ["v900001"]
    vndb_details.note(empty.host, "v900001", {"developer": "Newer"})
    assert vndb_details.stored(empty.host, "v900001") == {"developer": "Newer"}
    empty.host.library.populate({})
    assert vndb_details.stored(empty.host, "v900001") == {"developer": "Sample"}


def test_a_resize_does_not_draw_the_covers_again(empty, monkeypatch, tmp_path):
    from furokuya.qt import covers

    specs = [{"id": str(904000 + number), "title": f"Sample {number}"} for number in range(12)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    resize(empty, 1280, 800)
    scan()
    wait_until(lambda: covers._stand_in.cache_info().currsize > 0)
    before = covers._stand_in.cache_info().misses
    for width in (1240, 1200, 1140, 1080):
        resize(empty, width, 760)
    assert covers._stand_in.cache_info().misses == before


def test_quick_steps_change_the_stage_once(empty, monkeypatch, tmp_path):
    ids = [str(905000 + number) for number in range(6)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{"id": app_id, "title": f"Sample {app_id}"} for app_id in ids])
    resize(empty, 1280, 800)
    scan()
    stage = empty.host.stage
    wait_until(lambda: stage.title == f"Sample {ids[0]}")
    titles = []
    stage.changed.connect(lambda: titles.append(stage.title))
    with monkeypatch.context() as soon:
        soon.setattr(stage_code, "time", SimpleNamespace(monotonic=lambda: stage._changed_at))  # no time goes by
        for _press in range(4):
            empty.host.handleAction("RIGHT")
    wait_until(lambda: stage.title == f"Sample {ids[4]}")
    assert set(titles) <= {f"Sample {ids[0]}", f"Sample {ids[4]}"}


def test_a_drag_over_the_covers_scrolls_and_opens_nothing(empty, monkeypatch, tmp_path):
    specs = [{"id": str(906000 + number), "title": f"Sample {number}"} for number in range(60)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    resize(empty, 1280, 800)
    scan()
    card, flick = find(empty, "card906001"), find(empty, "libraryContent")
    wait_until(lambda: flick.property("contentHeight") > flick.height() + 200)
    start = card.mapToScene(QPointF(80, 200)).toPoint()
    QTest.mousePress(empty.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    for step in range(1, 9):
        QTest.mouseMove(empty.window, start - QPoint(0, 15 * step), 5)
    wait_until(lambda: flick.property("contentY") > 40)
    QTest.mouseRelease(empty.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start - QPoint(0, 120))
    assert empty.host.pages.gameOpen is False


def test_a_pointer_that_lies_still_selects_nothing(empty, monkeypatch, tmp_path):
    """Covers come to lie below it at the start, and when a page over the library closes. Then the pad has the focus."""
    ids = [str(905000 + number) for number in range(12)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{"id": app_id, "title": f"Sample {app_id}"} for app_id in ids])
    resize(empty, 1280, 800)
    scan()
    host, window = empty.host, empty.window
    wait_until(lambda: find(empty, "card" + ids[3]).height() > 0)
    card = find(empty, "card" + ids[3])
    there = card.mapToScene(QPointF(card.width() / 2, card.height() / 2)).toPoint()
    chosen = []
    monkeypatch.setattr(host.input._point_timer, "start", lambda: chosen.append(host.input._pointed))

    def lies(*, moved: int = 0) -> None:
        QTest.mouseMove(window, there + QPoint(moved, 0))
        QGuiApplication.processEvents()

    lies()
    for leave in (host.library.press_card, lambda _id: host._open_settings()):
        leave(ids[0])
        wait_until(lambda: not host.pages.libraryBar)
        lies()
        host.handleAction("BACK")
        wait_until(lambda: host.pages.libraryBar)
        lies()
    assert not chosen and host.library._focused_app_id == ids[0]
    lies(moved=2)
    wait_until(lambda: chosen == ["card" + ids[3]])
