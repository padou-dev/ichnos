# SPDX-License-Identifier: GPL-3.0-or-later
"""Helpers for the window tests."""


def dispose(*objects) -> None:
    """Really delete Qt windows and theme managers at the end of a test.

    Closing a window only hides it. Left alive, every earlier test's windows
    are restyled again by each later test, and the suite slows to a crawl.
    """
    from PySide6.QtCore import QCoreApplication, QEvent

    for obj in objects:
        if hasattr(obj, "close"):
            obj.close()
        obj.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
