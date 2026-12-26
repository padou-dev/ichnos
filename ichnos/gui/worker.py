# SPDX-License-Identifier: GPL-3.0-or-later
"""Run slow jobs (exiftool calls, thumbnails) off the GUI thread.

Jobs run in a small pool of ordinary Python threads. The GUI thread checks on
them with a timer and calls the result handlers itself, so a handler can
safely touch widgets and a result can never be lost on its way back. (An
earlier version sent results back with Qt signals, and some went missing.)
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QObject, QTimer

Progress = Callable[[int, int], None]
Job = Callable[[Progress], Any]
POLL_INTERVAL_MS = 25
MAX_THREADS = 4


@dataclass
class _Task:
    future: Future
    succeeded: Callable[[Any], None] | None
    failed: Callable[[Exception], None] | None
    progressed: Callable[[int, int], None] | None
    # Written by the job's thread, read by the GUI thread. A tuple is replaced
    # whole, so the GUI thread never sees half an update.
    progress: tuple[int, int] | None = None
    reported: tuple[int, int] | None = field(default=None)


class Background(QObject):
    """Starts jobs and delivers their results on the GUI thread."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=MAX_THREADS, thread_name_prefix="ichnos")
        self._tasks: list[_Task] = []
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._poll)

    def submit(
        self,
        job: Job,
        succeeded: Callable[[Any], None] | None = None,
        failed: Callable[[Exception], None] | None = None,
        progressed: Callable[[int, int], None] | None = None,
    ) -> None:
        task = _Task(None, succeeded, failed, progressed)  # type: ignore[arg-type]

        def report(done: int, total: int) -> None:
            task.progress = (done, total)

        task.future = self._pool.submit(job, report)
        self._tasks.append(task)
        if not self._timer.isActive():
            self._timer.start()

    def busy(self) -> bool:
        """True while any job is running or its result hasn't been handled yet."""
        return bool(self._tasks)

    def _poll(self) -> None:
        for task in list(self._tasks):
            progress = task.progress
            if task.progressed is not None and progress is not None and progress != task.reported:
                task.reported = progress
                task.progressed(*progress)
            if not task.future.done():
                continue
            self._tasks.remove(task)
            error = task.future.exception()
            if error is not None:
                if task.failed is not None:
                    task.failed(error)
            elif task.succeeded is not None:
                task.succeeded(task.future.result())
        if not self._tasks:
            self._timer.stop()

    def shutdown(self) -> None:
        self._timer.stop()
        self._pool.shutdown(wait=True, cancel_futures=True)
