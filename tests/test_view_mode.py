# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for view mode, run without a screen (Qt's "offscreen" platform).

They open photos the way a user would and wait for the background work
(reading metadata, writing copies) to finish. Skipped without PySide6.
"""

import os
import time
from pathlib import Path

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # see conftest.py
QtCore = pytest.importorskip("PySide6.QtCore")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from qt_helpers import dispose  # noqa: E402
from ichnos.gui.main_window import MainWindow  # noqa: E402
from ichnos.gui.theme import ThemeManager  # noqa: E402
from ichnos.presets import Preset  # noqa: E402

CHIP_WORDS = {"removes", "keeps", "removed", "kept"}


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ICHNOS_THEME_DIR", str(tmp_path / "no-theme"))
    QtCore.QSettings.setDefaultFormat(QtCore.QSettings.Format.IniFormat)
    QtCore.QSettings.setPath(
        QtCore.QSettings.Format.IniFormat,
        QtCore.QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )
    QtWidgets.QApplication.setOrganizationName("IchnosTests")
    QtWidgets.QApplication.setApplicationName("IchnosTests")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    theme = ThemeManager(app)
    theme.apply()
    win = MainWindow(theme)
    win.preset = Preset.SHARE_SAFE
    win.show()
    yield win
    wait_until(lambda: not win.background.busy())
    dispose(win, theme)


def wait_until(condition, timeout: float = 30.0) -> None:
    """Let Qt run (the window collects background results on a timer) until condition() holds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for the window")


def current(win: MainWindow) -> Path:
    return win.view_paths[win.view_index]


def open_and_wait(win: MainWindow, path: Path) -> None:
    win.open_paths([path])
    wait_until(lambda: win._view_meta(path.absolute()) is not None)


def chips(win: MainWindow) -> list[str]:
    grid = win.view.trace_grid
    labels = [grid.itemAt(i).widget() for i in range(grid.count())]
    return [w.text() for w in labels if isinstance(w, QtWidgets.QLabel) and w.text() in CHIP_WORDS]


def test_single_photo_opens_in_view_mode(window: MainWindow, tagged_jpeg: Path) -> None:
    open_and_wait(window, tagged_jpeg)
    assert window.mode == "view"
    assert window.stack.currentWidget() is window.view
    assert not window.menuBar().isVisible()
    assert "TRACES IN THIS PHOTO" in window.view.badge_title.text()
    assert window.view.file_label.text() == "sample.jpg"
    assert chips(window) == ["removes", "removes", "removes"]


def test_folder_neighbours_can_be_browsed(
    window: MainWindow, tagged_jpeg: Path, plain_jpeg: Path
) -> None:
    open_and_wait(window, tagged_jpeg)
    # plain.jpg sorts before sample.jpg, so the tagged photo is second of two
    assert window.view.position_label.text().startswith("2 / 2")
    assert window.view.next_button.isEnabled() is False
    window._view_navigate(-1)
    assert current(window) == plain_jpeg.absolute()
    assert window.view.position_label.text().startswith("1 / 2")
    window._view_navigate(-1)  # already at the first photo: stays put
    assert current(window) == plain_jpeg.absolute()


def test_presets_change_what_the_badge_says(window: MainWindow, tagged_jpeg: Path) -> None:
    open_and_wait(window, tagged_jpeg)
    window.set_preset(Preset.LOCATION)
    assert chips(window) == ["removes", "keeps", "keeps"]
    assert window.view.preset_buttons[Preset.LOCATION].isChecked()


def test_clean_writes_a_verified_copy(window: MainWindow, tagged_jpeg: Path) -> None:
    before = tagged_jpeg.read_bytes()
    open_and_wait(window, tagged_jpeg)
    window._view_clean()
    wait_until(lambda: tagged_jpeg.absolute() in window.view_results)

    result, _plan = window.view_results[tagged_jpeg.absolute()]
    assert result.verified
    assert result.destination.name == "sample_clean.jpg"
    assert tagged_jpeg.read_bytes() == before
    assert "CLEAN COPY SAVED" in window.view.badge_title.text()
    assert chips(window) == ["removed", "removed", "removed"]
    assert window.view.copy_button.isVisibleTo(window.view)
    assert not window.view.clean_button.isVisibleTo(window.view)


def test_the_clean_copy_has_no_traces(window: MainWindow, tagged_jpeg: Path) -> None:
    open_and_wait(window, tagged_jpeg)
    window._view_clean()
    wait_until(lambda: tagged_jpeg.absolute() in window.view_results)
    window.view.copy_button.click()
    copy = tagged_jpeg.with_name("sample_clean.jpg").absolute()
    assert current(window) == copy
    wait_until(lambda: window._view_meta(copy) is not None)
    assert "NO PERSONAL TRACES FOUND" in window.view.badge_title.text()


def test_nothing_to_clean(window: MainWindow, plain_jpeg: Path) -> None:
    open_and_wait(window, plain_jpeg)
    assert "NO PERSONAL TRACES FOUND" in window.view.badge_title.text()
    assert not window.view.clean_button.isEnabled()
    assert window.view.clean_button.text() == "Nothing to clean"


def test_details_and_back(window: MainWindow, tagged_jpeg: Path) -> None:
    open_and_wait(window, tagged_jpeg)
    window._view_details()
    assert window.mode == "details"
    assert window.menuBar().isVisible()
    assert window.focused == tagged_jpeg.absolute()
    assert window.file_list.count() == 1
    window.show_photo_view()
    assert window.mode == "view"
    assert current(window) == tagged_jpeg.absolute()


def test_several_files_open_in_the_folder_view(
    window: MainWindow, tagged_jpeg: Path, plain_jpeg: Path
) -> None:
    window.open_paths([tagged_jpeg, plain_jpeg])
    wait_until(lambda: len(window.files) == 2)
    assert window.mode == "details"


def test_unreadable_image_shows_a_placeholder(window: MainWindow, tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"this is not a picture")
    window.open_paths([broken])
    assert window.mode == "view"
    assert window.view.placeholder_label.text().startswith("No preview")


def test_quick_background_jobs_are_never_lost(window: MainWindow) -> None:
    # A job that finishes instantly used to beat the code connecting to its
    # result, so the result was lost. Run many to make that race visible.
    results: list[int] = []
    for number in range(30):
        window._start(lambda _progress, n=number: n, succeeded=results.append)
    wait_until(lambda: len(results) == 30)
    assert sorted(results) == list(range(30))
