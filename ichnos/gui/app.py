# SPDX-License-Identifier: GPL-3.0-or-later
"""Start the graphical app."""

from __future__ import annotations

import sys
from importlib import resources
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from ichnos import APP_ID, __version__
from ichnos.gui.main_window import MainWindow
from ichnos.gui.theme import ThemeManager


def app_icon() -> QIcon:
    icon_file = resources.files("ichnos") / "resources" / f"{APP_ID}.svg"
    return QIcon(str(icon_file))


def run(files: list[str]) -> int:
    QApplication.setApplicationName("Ichnos")
    QApplication.setOrganizationName("Ichnos")
    QApplication.setApplicationVersion(__version__)
    # Matches the .desktop file, so Wayland compositors (and Hyprland window
    # rules) see the app as io.github.padou_dev.Ichnos.
    QApplication.setDesktopFileName(APP_ID)

    app = QApplication(sys.argv[:1])
    app.setWindowIcon(app_icon())

    theme = ThemeManager(app)
    theme.apply()

    window = MainWindow(theme)
    window.show()
    # One photo opens in view mode; several, or a folder, open in the folder view.
    if files:
        window.open_paths([Path(name) for name in files])
    return app.exec()
