"""Nothing holds the window up, and nothing runs while nothing happens."""

import gc
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication

from furokuya.qt import app, collector, covers, found_games
from furokuya.vndb_scanner import VNDBScanner

from tests.qt.helpers import find, press_key, resize, seek, wait_until
from tests.qt.test_library import arm


def _specs(count: int, **extra) -> list:
    return [{"id": str(903000 + number), "title": f"Sample {number:03}", **extra} for number in range(count)]


def _cover(host, app_id: str, color: str = "red"):
    path = host.cover_manager.get_cached_path(app_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 90), color).save(path)
    return path


def _turn() -> None:
    """One look at what waits for the window, without waiting for more."""
    QGuiApplication.instance().processEvents()


def _picture(card):
    """The image inside a card."""
    return next(part for part in _below(card) if part.property("sourceSize") is not None)


def _below(item):
    for child in item.childItems():
        yield child
        yield from _below(child)


# -- work from other threads


def test_what_another_thread_sends_is_done_at_the_next_turn(empty):
    """A press on the pad comes this way. It never waits for a clock."""
    host, done = empty.host, []
    time.sleep(0.02)  # longer than two looks at the queue are apart
    worker = threading.Thread(target=host.run_on_main_thread, args=(done.append, 1))
    worker.start()
    worker.join()
    _turn()
    assert done == [1]


def test_nothing_is_lost_when_a_lot_comes_at_once(empty):
    host, done = empty.host, []

    def send(name: int) -> None:
        for number in range(400):
            host.run_on_main_thread(done.append, (name, number))

    workers = [threading.Thread(target=send, args=(name,)) for name in range(4)]
    for worker in workers:
        worker.start()
    wait_until(lambda: len(done) == 1600)
    for name in range(4):
        assert [number for who, number in done if who == name] == list(range(400))


def test_work_for_a_window_that_is_gone_is_dropped(qapp):
    from tests.qt.helpers import close, opened

    window = opened()
    host, done = window.host, []
    close(window)
    worker = threading.Thread(target=host.run_on_main_thread, args=(done.append, 1))
    worker.start()
    worker.join()
    _turn()
    assert done == []


# -- at rest


@pytest.mark.parametrize("place", ["library", "game", "settings"])
def test_nothing_is_drawn_and_no_clock_runs_while_nothing_happens(empty, monkeypatch, tmp_path, place):
    """A handheld runs on its battery."""
    host, window = empty.host, empty.window
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(30))
    scan()
    if place == "game":
        host.library.press_card("903000")
    if place == "settings":
        host._open_settings()
    drawn = []
    window.afterAnimating.connect(lambda: drawn.append(1))

    def quiet() -> bool:
        before = len(drawn)
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            _turn()
            time.sleep(0.005)
        return len(drawn) == before

    wait_until(quiet)
    assert drawn or place == "library"
    clocks = [timer for timer in host.findChildren(QTimer) if timer.isActive() and not timer.isSingleShot()]
    assert not [timer.interval() for timer in clocks if timer.interval() < 2000]


def test_the_collector_slows_down_until_the_window_draws(qapp, monkeypatch):
    made = collector.Collector(qapp)
    monkeypatch.setattr(collector.gc, "get_count", lambda: (10, 0, 0))
    for _ in range(12):
        made._turn()
    assert made._timer.interval() == collector._IDLE_MS
    made.wake()
    assert made._timer.interval() == collector._EVERY_MS
    made._turn()
    monkeypatch.setattr(collector.gc, "get_count", lambda: (100_000, 0, 0))
    made._turn()
    assert made._timer.interval() == collector._EVERY_MS


def test_the_window_keeps_the_collector_awake(monkeypatch):
    """In the real start, where nothing is thrown away until the window is there."""
    seen, made, real_open = [], [], app.open_window

    class Seen(collector.Collector):
        def __init__(self, parent) -> None:
            super().__init__(parent)
            made.append(self)

    def open_window():
        seen.append(gc.isenabled())
        return real_open()

    def run_loop(_app) -> int:
        made[0]._timer.setInterval(collector._IDLE_MS)
        QGuiApplication.instance().topLevelWindows()[-1].requestUpdate()
        wait_until(lambda: made[0]._timer.interval() == collector._EVERY_MS)
        return 0

    gc.enable()
    monkeypatch.setattr(app, "Collector", Seen)
    monkeypatch.setattr(app, "open_window", open_window)
    monkeypatch.setattr(app, "_favor_the_window", lambda: None)
    monkeypatch.setattr(QGuiApplication, "exec", run_loop)
    monkeypatch.setattr("furokuya.qt.window.Host.schedule_first_scan", lambda _host: None)
    assert app.run() == 0
    assert seen == [False] and gc.isenabled()


def test_python_collects_again_when_the_window_cannot_open(monkeypatch):
    gc.enable()
    monkeypatch.setattr(app, "open_window", lambda: (_ for _ in ()).throw(SystemExit(1)))
    with pytest.raises(SystemExit):
        app.run()
    assert gc.isenabled()


def test_the_stage_stops_with_the_window(qapp):
    from tests.qt.helpers import close, opened

    window = opened()
    thread = window.host._stage._thread
    assert thread.is_alive()
    close(window)
    thread.join(30)
    assert not thread.is_alive()


# -- a scan


def test_the_window_looks_at_no_cover_file_when_a_scan_ends(empty, monkeypatch, tmp_path):
    """Each look lets the scan go on meanwhile. A thousand of them were half a second."""
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(40))
    looked = []
    real = covers.cover_url
    monkeypatch.setattr(covers, "cover_url", lambda host, app_id: looked.append(threading.current_thread()) or real(host, app_id))
    scan()
    assert len(empty.host.library.shown.ids()) == 40
    assert looked and threading.main_thread() not in looked
    looked.clear()
    empty.host.shell.selectSort("Z-A")
    empty.host.shell.selectFilter("missing")
    empty.host.shell.selectFilter("all")
    assert looked == []


def test_a_new_cover_is_seen_by_the_next_scan_and_at_once_when_it_is_told(empty, monkeypatch, tmp_path):
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(3))
    scan()

    def address(app_id: str) -> str:
        return next(row["coverUrl"] for row in host.library.shown._rows if row["appId"] == app_id)

    assert address("903001").startswith("image:")
    _cover(host, "903001")
    scan()
    assert address("903001").startswith("file:")
    _cover(host, "903002")
    host.library.note_cover("903002")
    assert address("903002").startswith("file:")
    host.library.apply()
    assert address("903002").startswith("file:")


def test_a_scan_waits_while_the_window_shows_its_list(empty):
    host, order = empty.host, []
    started = threading.Event()

    def show() -> None:
        order.append("shown")

    def work() -> None:
        started.set()
        host.library._now(show)
        order.append("went on")

    worker = threading.Thread(target=work)
    worker.start()
    started.wait(30)
    wait_until(lambda: not worker.is_alive())
    assert order == ["shown", "went on"]
    assert host.library.main_slices[-1][0] == "show"


def test_a_scan_does_not_wait_for_good(empty, monkeypatch):
    """The window can be closing, and then nobody answers."""
    monkeypatch.setattr("furokuya.qt.library._SHOW_S", 0.05)
    worker = threading.Thread(target=empty.host.library._now, args=(lambda: None,))
    worker.start()
    worker.join(30)
    assert not worker.is_alive()


# -- the cards


@pytest.mark.parametrize("looks", ["Posters", "List"])
def test_a_card_that_is_used_again_shows_its_own_game(empty, monkeypatch, tmp_path, looks):
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(200))
    for number in range(0, 200, 2):
        _cover(host, str(903000 + number))
    resize(empty, 1280, 800)
    scan()
    if host.shell.viewName != looks:
        host.shell.switchView()
    view, library = find(empty, "libraryContent"), host.library
    for row in (0, 3, 9, 20, 11, 2, 0):
        view.setProperty("contentY", row * library.cellHeight)
        first = str(903000 + row * library.columns)
        wait_until(lambda: seek(empty, "card" + first) is not None)
        _turn()
        names = [item.objectName() for item in _below(view) if item.objectName().startswith("card")]
        assert len(names) == len(set(names))
        for place in range(library.columns):
            app_id = str(int(first) + place)
            card = find(empty, "card" + app_id)
            assert card.isVisible() and card.y() == row * library.cellHeight
            shown = _picture(card).property("source").toString()
            assert app_id in shown if int(app_id) % 2 == 0 else shown.startswith("image://covers/")
    waiting = [item for item in _below(view) if item.property("waits")]
    assert waiting and all(_picture(item).property("source").isEmpty() for item in waiting)


def _shown(window) -> list:
    """The games on the cards as they can be seen, row by row: the name of each card, and the words it tells."""
    view = find(window, "libraryContent")
    top = view.property("contentY")
    cards = [
        item for item in _below(view)
        if item.objectName().startswith("card") and item.isVisible() and top <= item.y() < top + view.height()
    ]
    return [(card.objectName()[4:], card.property("title"), card.property("statusWord")) for card in sorted(cards, key=lambda card: (card.y(), card.x()))]


@pytest.mark.parametrize("first", ["Posters", "List"])
def test_the_cards_are_right_after_every_change(empty, monkeypatch, tmp_path, first):
    """A card that waits to be used again hears less than one that is shown."""
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{**spec, "patch": int(spec["id"]) % 3 == 0} for spec in _specs(120)])
    resize(empty, 1280, 800)
    scan()
    library, shell = host.library, host.shell

    def right() -> None:
        def same() -> bool:
            view = find(empty, "libraryContent")
            row = round(view.property("contentY") / library.cellHeight)
            seen = _shown(empty)
            start = row * library.columns
            wanted = [(each["appId"], each["title"], each["statusWord"]) for each in library.shown._rows[start:start + len(seen)]]
            return bool(seen) and seen == wanted

        wait_until(same)

    def scroll(row: int) -> None:
        find(empty, "libraryContent").setProperty("contentY", row * library.cellHeight)

    if shell.viewName != first:
        shell.switchView()
    right()
    shell.selectSort("Z-A")
    right()
    shell.switchView()
    right()
    shell.selectSort("A-Z")
    shell.switchView()
    right()
    scroll(8)
    right()
    shell.selectSort("Z-A")  # the first rows wait at this moment
    for game in host._all_supported_games.values():
        game["status_info"]["status_word"] = "Patched"
    library.apply()
    right()
    scroll(0)
    right()
    shell.selectFilter("patched")
    right()
    for game in list(host._all_supported_games.values())[::2]:
        game["name"] += " again"
        game["status_info"]["status_word"] = "Ready"
    library.apply()
    right()
    scroll(3)
    shell.selectFilter("all")
    scroll(0)
    right()


@pytest.mark.parametrize("looks", ["Posters", "List"])
def test_both_ends_can_be_reached_after_a_new_size(empty, monkeypatch, tmp_path, looks):
    """The list keeps what is seen while the window changes, and for that its start is no longer at 0."""
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(120))
    resize(empty, 1280, 800)
    scan()
    if host.shell.viewName != looks:
        host.shell.switchView()
    wait_until(lambda: _shown(empty))
    view = find(empty, "libraryContent")
    view.setProperty("contentY", 6 * host.library.cellHeight)
    wait_until(lambda: int(_shown(empty)[0][0]) == 903000 + 6 * host.library.columns)
    for size in ((1180, 740), (1000, 610), (1120, 700), (1280, 800)):
        resize(empty, *size)
        _turn()
    assert abs(int(_shown(empty)[0][0]) - 903000 - 6 * host.library.columns) <= 2 * host.library.columns
    for distance, number in ((-100_000, 0), (100_000, 119), (-100_000, 0)):
        host.input.scrollBy.emit(distance)

        def there(number=number) -> bool:
            card = seek(empty, f"card{903000 + number}")
            if card is None:
                return False
            above = card.y() - view.property("contentY")
            return abs(above) < 1 if number == 0 else 0 < above <= view.height() - card.height() + 1

        wait_until(there)


def test_a_cover_file_is_never_read_by_the_window_itself(empty, monkeypatch, tmp_path):
    """Also when the card had no file before: it is told where to read before it is told what."""
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(3))
    scan()
    wait_until(lambda: seek(empty, "card903001") is not None)
    picture = _picture(find(empty, "card903001"))
    assert picture.property("asynchronous") is False
    how = []
    picture.sourceChanged.connect(lambda *_: how.append(picture.property("asynchronous")))
    _cover(host, "903001")
    host.library.note_cover("903001")
    wait_until(lambda: how)
    assert how == [True]


def test_a_sort_is_one_change(empty, monkeypatch, tmp_path):
    """Not a thousand moves, and a list that stays as it is tells nothing."""
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(300))
    scan()
    shown, told = empty.host.library.shown, []
    shown.dataChanged.connect(lambda first, last, _roles: told.append((first.row(), last.row())))
    for signal in (shown.rowsMoved, shown.rowsInserted, shown.rowsRemoved):
        signal.connect(lambda *_: told.append("rows"))
    empty.host.shell.selectSort("Z-A")
    assert shown.ids() == [str(903299 - number) for number in range(300)]
    assert told == [(0, 299)]
    empty.host.shell.selectSort("A-Z")
    assert shown.ids() == [str(903000 + number) for number in range(300)]
    told.clear()
    empty.host.library.apply()
    assert told == [] and shown.resets == 0


def test_a_new_size_is_laid_out_once(empty, monkeypatch):
    resize(empty, 1280, 800)
    done = []
    monkeypatch.setattr(empty.host.library, "refit", lambda: done.append(1))
    resize(empty, 1100, 700)
    assert done == [1]
    resize(empty, 1100, 720)
    assert done == [1, 1]


def _ringed(window) -> list:
    """The names of the cards with a ring that can be seen. Only the ring is a frame with nothing in it."""
    cards = [item for item in _below(find(window, "libraryContent")) if item.objectName().startswith("card")]
    return [
        card.objectName() for card in cards
        if any(part.property("color") is not None and part.property("color").alpha() == 0 and part.isVisible() for part in _below(card))
    ]


@pytest.mark.parametrize("looks", ["Posters", "List"])
def test_only_what_a_card_needs_is_made(empty, monkeypatch, tmp_path, looks):
    """The badge of a game that has a patch, and the ring of the one the pad is on. The words belong to a low window."""
    host, half = empty.host, {"903000", "903002"}
    specs = [{**spec, "patch": spec["id"] in half, "path": str(tmp_path)} for spec in _specs(5)]
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    resize(empty, 1280, 800)
    scan()
    if host.shell.viewName != looks:
        host.shell.switchView()
    host._input.took(True)
    wait_until(lambda: seek(empty, "card903004") is not None)
    press_key(empty, Qt.Key.Key_Right if looks == "Posters" else Qt.Key.Key_Down)
    wait_until(lambda: _ringed(empty) == ["card" + host.library._focused_app_id])

    def icons(app_id: str) -> int:
        return sum(1 for part in _below(find(empty, "card" + app_id)) if part.property("icon") and part.isVisible())

    assert [icons(spec["id"]) for spec in specs] == [1, 0, 1, 0, 0]
    titles = [part for part in _below(find(empty, "card903001")) if part.property("text") == "Sample 001"]
    assert len(titles) == (1 if looks == "List" else 0)


# -- pages


def _opening(item) -> float:
    return item.property("opacity")


def test_a_page_comes_in_softly_and_goes_at_once(empty, monkeypatch, tmp_path):
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(3))
    scan()
    page = find(empty, "gamePage")
    for app_id in ("903000", "903001"):  # again and again, in the middle of it
        host.library.press_card(app_id)
        assert page.isVisible() and _opening(page) < 1
        host.pages.closeGame()
        assert not page.isVisible()
    began = time.monotonic()
    host.library.press_card("903002")
    wait_until(lambda: _opening(page) == 1)
    assert time.monotonic() - began > 0.05
    host.pages.closeGame()


def test_settings_come_in_softly_too(empty):
    empty.host._open_settings()
    page = next(item for item in _below(find(empty, "settingsPage")) if item.property("says") is not None)
    assert _opening(page) < 1
    wait_until(lambda: _opening(page) == 1)


def test_a_page_takes_a_press_while_it_comes_in(empty, monkeypatch, tmp_path):
    host = empty.host
    _owned, scan = arm(empty, monkeypatch, tmp_path, _specs(3))
    scan()
    host.library.press_card("903000")
    assert _opening(find(empty, "gamePage")) < 1
    press_key(empty, Qt.Key.Key_Escape)
    assert host._game_page is None


# -- asking VNDB


def test_known_covers_load_while_other_names_are_asked_for():
    """With many unknown names the questions take a while."""
    record = {"vn_id": "v900001"}
    loaded = threading.Event()
    asked = []

    def small_cover(_image):
        loaded.set()
        return None

    def search(name: str):
        asked.append((name, loaded.wait(30)))
        return []

    scanner = SimpleNamespace(novels_with=lambda _ids: [SimpleNamespace(record=record, image={})], search_novels=search)
    manager = SimpleNamespace(clean_folder_name=lambda name: name)
    game = SimpleNamespace(game=SimpleNamespace(folder=SimpleNamespace(name="Sample VN")))
    found_games._ask_vndb(
        manager, scanner, SimpleNamespace(small_vndb_cover=small_cover), [(game, "v900001"), (game, "")], found_games.Work(),
    )
    assert asked == [("Sample VN", True)]


def test_the_age_of_the_list_is_only_read_when_an_update_failed(empty, monkeypatch):
    """It is the newest of 12,000 dates."""
    host = empty.host
    monkeypatch.setattr(VNDBScanner, "list_date", lambda self: pytest.fail("read for nothing"))
    host.vndb_scanner.cache.pop("_sync_failing_since", None)
    host.vndb_list.scanned()
    assert not host.vndb_list.stuck and host.vndb_list.warning() == ""


def test_a_low_window_has_words_and_no_badge(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{**_specs(1)[0], "patch": True, "path": str(tmp_path)}])
    empty.window.setMinimumHeight(300)
    resize(empty, 1280, 460)
    scan()
    assert not empty.host.library.staged
    wait_until(lambda: seek(empty, "card903000") is not None)
    parts = list(_below(find(empty, "card903000")))
    assert [part.property("text") for part in parts if part.property("text")] == ["Ready to patch", "Sample 000"]
    assert not any(part.property("icon") for part in parts)
