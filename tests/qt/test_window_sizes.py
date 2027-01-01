"""Deck, compact and normal widths, and the minimum size."""

from furokuya.qt.app import geometry_for

from tests.qt.helpers import find, resize, wait_until


def test_the_window_opens_at_the_old_size(empty):
    geometry = geometry_for(empty.app)
    assert empty.window.width() == geometry.width
    assert empty.window.height() == geometry.height
    assert empty.window.minimumWidth() == geometry.min_width
    assert empty.window.minimumHeight() == geometry.min_height


def test_a_wide_window_names_search_scan_and_add(empty):
    resize(empty, 1280, 800)
    wait_until(lambda: empty.host.shell.words)
    assert empty.host.shell.compact is False
    assert empty.host.shell.margin == 32
    assert empty.host.shell.sortWidth == 128
    assert find(empty, "btnSearch").property("text") == "Search"
    assert find(empty, "btnScan").property("text") == "Scan"
    assert find(empty, "btnAdd").property("text") == "Add"
    assert find(empty, "btnSettings").property("text") == ""


def test_a_compact_window_keeps_those_three_as_icons(empty):
    resize(empty, 1000, 610)
    wait_until(lambda: empty.host.shell.compact)
    assert empty.host.shell.words is False
    assert empty.host.shell.margin == 24
    assert empty.host.shell.countsFit is True
    assert find(empty, "btnSearch").property("text") == ""
    assert find(empty, "btnScan").property("text") == ""
    assert find(empty, "btnAdd").property("text") == ""
    assert find(empty, "btnSearch").width() == 44
    assert find(empty, "btnSettings").width() >= 44


def test_filter_counts_follow_the_same_widths(empty):
    empty.host.shell.set_count("all", 4)
    empty.host.shell.set_count("ready", 1)
    resize(empty, 1000, 610)
    wait_until(lambda: find(empty, "chipAll").property("text") == "All 4")
    assert find(empty, "chipReady").property("text") == "Ready 1"
    resize(empty, 860, 520)
    wait_until(lambda: empty.host.shell.countsFit is False)
    assert find(empty, "chipAll").property("text") == "All"
    assert empty.host.shell.sortWidth == 112
    assert find(empty, "btnSort").width() == 112


def test_hidden_needs_a_wider_window_before_the_counts_return(empty):
    empty.host.shell.set_count("all", 2)
    empty.host.shell.set_hidden(True)
    resize(empty, 900, 560)
    wait_until(lambda: find(empty, "chipHidden").isVisible() and empty.host.shell.countsFit is False)
    assert find(empty, "chipAll").property("text") == "All"
    resize(empty, 1000, 610)
    wait_until(lambda: empty.host.shell.countsFit)
    assert find(empty, "chipAll").property("text") == "All 2"
