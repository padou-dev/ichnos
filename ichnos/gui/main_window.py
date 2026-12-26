# SPDX-License-Identifier: GPL-3.0-or-later
"""The main window: view mode for one photo, and the folder view for many.

View mode shows a single photo filling the window with a summary of its
traces. The folder view (the file list, tag table and pending changes) is
also the "Details" view of any photo.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QSettings, QSize, Qt, QUrl
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ichnos.exiftool import ExifToolNotFoundError
from ichnos.gui.dialogs import ResultsDialog, ReviewDialog, show_about
from ichnos.gui.file_list import THUMB_SIZE, FileList
from ichnos.gui.side_panel import SidePanel, load_image
from ichnos.gui.tag_tree import TagTree
from ichnos.gui.theme import ThemeManager
from ichnos.gui.view_mode import ViewMode, ViewState
from ichnos.gui.worker import Worker
from ichnos.metadata import (
    SUPPORTED_EXTENSIONS,
    FileMetadata,
    Tag,
    expand_paths,
    read_metadata,
    validate_edit,
)
from ichnos.presets import Preset
from ichnos.writer import (
    DEFAULT_SUFFIX,
    FilePlan,
    WriteResult,
    plan_for_file,
    unique_output_path,
    write_copy,
)

MULTILINE_TAGS = {"ImageDescription", "Description", "Caption-Abstract", "Comment"}
IMAGE_CACHE_SIZE = 6  # full-size photos kept in memory for quick back-and-forth
MAX_IMAGE_SIDE = 3840
IMAGE_FILTER = "Images ({});;All files (*)".format(
    " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
)


class MainWindow(QMainWindow):
    def __init__(self, theme: ThemeManager) -> None:
        super().__init__()
        self.theme = theme
        self.settings = QSettings()
        self.setWindowTitle("Ichnos")
        self.setAcceptDrops(True)
        self.resize(1360, 820)

        self.files: dict[Path, FileMetadata] = {}
        self.preset = Preset.SHARE_SAFE
        self.overrides: dict[tuple[str, str], bool] = {}
        self.edits: dict[Path, dict[tuple[str, str], str]] = {}
        self.focused: Path | None = None
        self._workers: list[Worker] = []
        self._exiftool_warned = False

        # View mode: the photos being browsed and what is known about each.
        self.mode = "details"
        self.view_paths: list[Path] = []
        self.view_index = 0
        self.view_cache: dict[Path, FileMetadata] = {}
        self.view_errors: dict[Path, str] = {}
        self.view_results: dict[Path, tuple[WriteResult, FilePlan]] = {}
        self._view_reading: set[Path] = set()
        self._view_cleaning: set[Path] = set()
        self._view_images: dict[Path, QImage] = {}

        saved = self.settings.value("preset", Preset.SHARE_SAFE.value)
        if saved in {p.value for p in Preset}:
            self.preset = Preset(saved)

        self._build_actions()
        self._build_toolbar()
        self._build_body()
        self._build_status_bar()

        theme.changed.connect(self._apply_theme)
        self._apply_theme()
        self._restore_layout()
        self._refresh()

    # Layout ------------------------------------------------------------------

    def _action(self, text: str, slot, shortcut=None, tip: str = "") -> QAction:
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        if tip:
            action.setStatusTip(tip)
        action.triggered.connect(slot)
        self.addAction(action)
        return action

    def _build_actions(self) -> None:
        self.open_files_action = self._action(
            "&Open Files…", self.choose_files, QKeySequence.StandardKey.Open
        )
        self.open_folder_action = self._action("Open &Folder…", self.choose_folder, "Ctrl+Shift+O")
        self.remove_action = self._action(
            "&Remove from List",
            lambda: self.remove_files(self.file_list.selected_paths()),
            "Delete",
        )
        self.remove_action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        self.clear_action = self._action("&Clear List", lambda: self.remove_files(list(self.files)))
        self.quit_action = self._action("&Quit", self.close, QKeySequence.StandardKey.Quit)

        self.select_all_action = self._action(
            "Tick &All Files",
            lambda: self.file_list.set_all_checked(True),
            QKeySequence.StandardKey.SelectAll,
        )
        self.select_none_action = self._action(
            "Untick All Files", lambda: self.file_list.set_all_checked(False), "Ctrl+Shift+A"
        )
        self.edit_tag_action = self._action("&Edit Tag Value…", self._edit_current_tag, "F2")
        self.focus_filter_action = self._action(
            "&Filter Tags", lambda: self.filter_edit.setFocus(), QKeySequence.StandardKey.Find
        )

        self.preset_actions = QActionGroup(self)
        self.preset_actions.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        for number, preset in enumerate(Preset, start=1):
            action = self._action(
                preset.label,
                lambda _checked=False, p=preset: self.set_preset(p),
                f"Ctrl+{number}",
                preset.description,
            )
            action.setCheckable(True)
            self.preset_actions.addAction(action)

        # Esc is only "back to the photo" in the folder view; in view mode the
        # view itself uses Esc to leave full screen.
        self.photo_view_action = QAction("&Photo View", self)
        self.photo_view_action.setShortcut(QKeySequence(Qt.Key.Key_Escape))
        self.photo_view_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.photo_view_action.setStatusTip("Show the selected photo filling the window")
        self.photo_view_action.triggered.connect(self.show_photo_view)
        self.fullscreen_action = self._action("&Full Screen", self.toggle_fullscreen, "F11")

        self.review_action = self._action("&Review Changes…", self.review, "Ctrl+R")
        self.write_action = self._action("&Write Copies", self.write_copies, "Ctrl+Return")
        self.about_action = self._action("&About Ichnos", lambda: show_about(self))

        menu = self.menuBar()
        file_menu = menu.addMenu("&File")
        for action in (self.open_files_action, self.open_folder_action):
            file_menu.addAction(action)
        file_menu.addSeparator()
        file_menu.addAction(self.remove_action)
        file_menu.addAction(self.clear_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)

        edit_menu = menu.addMenu("&Edit")
        for action in (self.select_all_action, self.select_none_action):
            edit_menu.addAction(action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.edit_tag_action)
        edit_menu.addAction(self.focus_filter_action)

        view_menu = menu.addMenu("&View")
        view_menu.addAction(self.photo_view_action)
        view_menu.addAction(self.fullscreen_action)

        preset_menu = menu.addMenu("&Preset")
        for action in self.preset_actions.actions():
            preset_menu.addAction(action)

        actions_menu = menu.addMenu("&Actions")
        actions_menu.addAction(self.review_action)
        actions_menu.addAction(self.write_action)

        help_menu = menu.addMenu("&Help")
        help_menu.addAction(self.about_action)

    def _build_toolbar(self) -> None:
        bar = QToolBar("Main")
        self.toolbar = bar
        bar.setMovable(False)
        bar.setObjectName("mainToolbar")
        self.addToolBar(bar)

        name = QLabel("ichnos")
        name.setObjectName("appName")
        name.setContentsMargins(6, 0, 12, 0)
        bar.addWidget(name)
        self.location_label = QLabel()
        self.location_label.setObjectName("dim")
        bar.addWidget(self.location_label)
        self.count_label = QLabel()
        self.count_label.setContentsMargins(12, 0, 0, 0)
        bar.addWidget(self.count_label)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(spacer)

        bar.addWidget(QLabel("Preset "))
        self.preset_buttons: list[QToolButton] = []  # "Custom" means none is checked
        for number, preset in enumerate(Preset, start=1):
            button = QToolButton()
            button.setObjectName("preset")
            button.setText(preset.label)
            button.setCheckable(True)
            button.setToolTip(f"{preset.description}\nShortcut: Ctrl+{number}")
            button.clicked.connect(lambda _checked=False, p=preset: self.set_preset(p))
            self.preset_buttons.append(button)
            bar.addWidget(button)
        self.custom_button = QToolButton()
        self.custom_button.setObjectName("preset")
        self.custom_button.setText("Custom")
        self.custom_button.setCheckable(True)
        self.custom_button.setEnabled(False)
        self.custom_button.setToolTip(
            "Shown when you tick or untick tags by hand. Pick a preset to start over."
        )
        bar.addWidget(self.custom_button)

        bar.addSeparator()
        self.photo_view_button = QPushButton("Photo view")
        self.photo_view_button.setToolTip("Show the selected photo filling the window (Esc)")
        self.photo_view_button.clicked.connect(self.show_photo_view)
        bar.addWidget(self.photo_view_button)
        self.review_button = QPushButton("Review changes")
        self.review_button.clicked.connect(self.review)
        bar.addWidget(self.review_button)
        self.write_button = QPushButton("Write copies")
        self.write_button.setObjectName("primary")
        self.write_button.clicked.connect(self.write_copies)
        bar.addWidget(self.write_button)

    def _build_body(self) -> None:
        self.file_list = FileList()
        self.file_list.focused.connect(self._on_focus)
        self.file_list.selection_changed.connect(self._refresh)
        self.file_list.remove_requested.connect(self.remove_files)
        self.remove_action.setParent(self.file_list)
        self.file_list.addAction(self.remove_action)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 10, 4, 8)
        files_heading = QLabel("FILES")
        files_heading.setObjectName("heading")
        left_layout.addWidget(files_heading)
        left_layout.addWidget(self.file_list)

        # Centre: an empty state until files are opened, then the tag table.
        self.center = QStackedWidget()
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch(1)
        message = QLabel(
            "<h2>Open photos to see what they reveal</h2>"
            "<p>Drop files or folders here, or use the buttons below.</p>"
        )
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(message)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        open_files = QPushButton("Open files…")
        open_files.setObjectName("primary")
        open_files.clicked.connect(self.choose_files)
        open_folder = QPushButton("Open folder…")
        open_folder.clicked.connect(self.choose_folder)
        buttons.addWidget(open_files)
        buttons.addWidget(open_folder)
        buttons.addStretch(1)
        empty_layout.addLayout(buttons)
        empty_layout.addStretch(2)
        self.center.addWidget(empty)

        tags_page = QWidget()
        tags_layout = QVBoxLayout(tags_page)
        tags_layout.setContentsMargins(4, 10, 4, 8)
        header = QHBoxLayout()
        self.file_title = QLabel()
        title_font = self.file_title.font()
        title_font.setBold(True)
        self.file_title.setFont(title_font)
        self.file_subtitle = QLabel()
        self.file_subtitle.setObjectName("dim")
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter tags or values")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(260)
        self.filter_edit.textChanged.connect(lambda text: self.tag_tree.set_filter(text))
        header.addWidget(self.file_title)
        header.addWidget(self.file_subtitle)
        header.addStretch(1)
        header.addWidget(self.filter_edit)
        tags_layout.addLayout(header)

        self.tag_tree = TagTree()
        self.tag_tree.removal_toggled.connect(self._on_removal_toggled)
        self.tag_tree.group_toggled.connect(self._on_group_toggled)
        self.tag_tree.edit_requested.connect(self.edit_tag)
        tags_layout.addWidget(self.tag_tree)
        hint = QLabel("Ticked tags are removed from the copies. Protected tags are always kept.")
        hint.setObjectName("dim")
        tags_layout.addWidget(hint)
        self.center.addWidget(tags_page)

        self.side_panel = SidePanel()

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(left)
        self.splitter.addWidget(self.center)
        self.splitter.addWidget(self.side_panel)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([270, 760, 320])
        self.splitter.addAction(self.photo_view_action)

        self.view = ViewMode()
        self.view.navigate.connect(self._view_navigate)
        self.view.clean_requested.connect(self._view_clean)
        self.view.details_requested.connect(self._view_details)
        self.view.preset_chosen.connect(self.set_preset)
        self.view.open_copy_requested.connect(self._view_open_copy)
        self.view.show_folder_requested.connect(
            lambda folder: QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        )
        self.view.fullscreen_requested.connect(self.toggle_fullscreen)
        self.view.leave_fullscreen_requested.connect(self._leave_fullscreen)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)  # 0: view mode
        self.stack.addWidget(self.splitter)  # 1: folder view / details
        self.stack.setCurrentIndex(1)
        self.setCentralWidget(self.stack)

    def _build_status_bar(self) -> None:
        status = self.statusBar()
        hints = QLabel(
            "Space: tick tag · F2: edit · Ctrl+1/2/3: preset · Esc: photo view · "
            "Ctrl+Enter: write"
        )
        hints.setObjectName("dim")
        status.addPermanentWidget(hints)

    def _apply_theme(self) -> None:
        colors = self.theme.colors
        self.tag_tree.set_colors(colors)
        self.side_panel.set_colors(colors)
        self.view.set_colors(colors)
        self._refresh()

    def _restore_layout(self) -> None:
        geometry = self.settings.value("geometry")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        splitter = self.settings.value("splitter")
        if isinstance(splitter, QByteArray):
            self.splitter.restoreState(splitter)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        if any(worker.isRunning() for worker in self._workers):
            QMessageBox.information(
                self, "Still working", "Please wait until Ichnos finishes writing."
            )
            event.ignore()
            return
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("splitter", self.splitter.saveState())
        self.settings.setValue("preset", self.preset.value)
        super().closeEvent(event)

    # Opening files -------------------------------------------------------------

    def choose_files(self) -> None:
        start = str(self.settings.value("last_dir", str(Path.home())))
        names, _ = QFileDialog.getOpenFileNames(self, "Open photos", start, IMAGE_FILTER)
        if names:
            self.settings.setValue("last_dir", str(Path(names[0]).parent))
            self.open_paths([Path(name) for name in names])

    def open_paths(self, paths: list[Path]) -> None:
        """Open what the user picked: one photo in view mode, anything more in the folder view.

        A single photo only opens in view mode while nothing else is open, so
        adding a photo to a list you're working on keeps you in that list.
        """
        if len(paths) == 1 and paths[0].is_file() and not self.files:
            self.open_single(paths[0])
        else:
            files = expand_paths(paths)
            if files:
                self.add_files(files)

    def choose_folder(self) -> None:
        start = str(self.settings.value("last_dir", str(Path.home())))
        folder = QFileDialog.getExistingDirectory(self, "Open folder", start)
        if folder:
            self.settings.setValue("last_dir", folder)
            paths = expand_paths([folder])
            if not paths:
                QMessageBox.information(
                    self, "No photos found", f"There are no supported images in\n{folder}"
                )
                return
            self.add_files(paths)

    def add_files(self, paths: list[Path]) -> None:
        new = [p for p in paths if p.absolute() not in self.files]
        if not new:
            if paths:
                self.file_list.focus_path(paths[0].absolute())
            return

        def job(progress):
            result = read_metadata(new, progress=progress)
            thumbnails = {meta.path: load_image(meta.path, THUMB_SIZE * 2) for meta in result.files}
            return result, thumbnails

        self.statusBar().showMessage(f"Reading {len(new)} file{'s' if len(new) != 1 else ''}…")
        worker = self._start(job)
        worker.progressed.connect(
            lambda done, total: self.statusBar().showMessage(f"Reading files… {done} of {total}")
        )
        worker.succeeded.connect(self._files_loaded)

    def _files_loaded(self, payload) -> None:
        result, thumbnails = payload
        if self.mode == "view":
            self._set_mode("details")
        first = None
        for meta in result.files:
            self.files[meta.path] = meta
            self.file_list.add(meta, thumbnails.get(meta.path))
            first = first or meta.path
        self.statusBar().showMessage(f"Opened {len(result.files)} files", 4000)
        if result.failures:
            lines = "\n".join(f"{p.name}: {msg}" for p, msg in list(result.failures.items())[:15])
            more = len(result.failures) - 15
            if more > 0:
                lines += f"\n…and {more} more"
            QMessageBox.warning(self, "Some files could not be read", lines)
        if self.focused is None and first is not None:
            self.file_list.focus_path(first)
        self._refresh()

    def remove_files(self, paths: list[Path]) -> None:
        self.file_list.remove(paths)
        for path in paths:
            self.files.pop(path, None)
            self.edits.pop(path, None)
            self.side_panel.forget(path)
        if self.focused in paths:
            self.focused = None
            remaining = self.file_list.paths()
            if remaining:
                self.file_list.focus_path(remaining[0])
            else:
                self._on_focus(None)
        self._refresh()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 - Qt API
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 - Qt API
        local = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if local:
            self.open_paths(local)
            event.acceptProposedAction()

    # Background work ---------------------------------------------------------

    def _start(self, job) -> Worker:
        worker = Worker(job, self)
        worker.failed.connect(self._worker_failed)
        worker.finished.connect(
            lambda: self._workers.remove(worker) if worker in self._workers else None
        )
        worker.finished.connect(worker.deleteLater)
        self._workers.append(worker)
        worker.start()
        return worker

    def _worker_failed(self, error: Exception) -> None:
        self.statusBar().clearMessage()
        if isinstance(error, ExifToolNotFoundError):
            QMessageBox.critical(self, "exiftool not found", str(error))
        else:
            QMessageBox.critical(self, "Something went wrong", str(error))

    # Plans ---------------------------------------------------------------------

    def plan_for(self, path: Path) -> FilePlan:
        return plan_for_file(self.files[path], self.preset, self.overrides, self.edits.get(path))

    def set_preset(self, preset: Preset) -> None:
        self.preset = preset
        self.overrides.clear()
        self._refresh()

    def _on_removal_toggled(self, target, remove: bool) -> None:
        self.overrides[target] = remove
        self._refresh()

    def _on_group_toggled(self, targets, remove: bool) -> None:
        for target in targets:
            self.overrides[target] = remove
        self._refresh()

    def _edit_current_tag(self) -> None:
        tag = self.tag_tree.current_tag()
        if tag is not None and tag.editable:
            self.edit_tag(tag)
        elif self.focused is not None:
            self.statusBar().showMessage(
                "Select an editable tag first (Artist, Copyright, dates, descriptions)", 4000
            )

    def edit_tag(self, tag: Tag) -> None:
        if self.focused is None:
            return
        file_edits = self.edits.setdefault(self.focused, {})
        current = file_edits.get((tag.group, tag.name), tag.display_value)
        label = f"New value for {tag.key}\nApplies to {self.focused.name} only."
        if tag.name in MULTILINE_TAGS:
            value, ok = QInputDialog.getMultiLineText(self, f"Edit {tag.name}", label, current)
        else:
            value, ok = QInputDialog.getText(
                self, f"Edit {tag.name}", label, QLineEdit.EchoMode.Normal, current
            )
        if not ok:
            return
        problem = validate_edit(tag.group, tag.name, value.strip())
        if problem is not None:
            QMessageBox.warning(self, "Can't use that value", problem)
            return
        if value.strip() == tag.display_value:
            file_edits.pop((tag.group, tag.name), None)
        else:
            file_edits[(tag.group, tag.name)] = value.strip()
            self.overrides[tag.removal_target] = False  # editing a tag means keeping it
        self._refresh()

    # Refreshing the view -------------------------------------------------------

    def _on_focus(self, path: Path | None) -> None:
        self.focused = path
        meta = self.files.get(path) if path is not None else None
        plan = self.plan_for(path) if meta is not None else FilePlan()
        self.tag_tree.show_file(meta, plan)
        self._refresh()

    def _refresh(self) -> None:
        """Bring every part of the window up to date with the current state."""
        has_files = bool(self.files)
        self.center.setCurrentIndex(1 if has_files else 0)

        checked = [p for p in self.file_list.checked_paths() if p in self.files]
        changing = [p for p in checked if not self.plan_for(p).is_empty]

        custom = bool(self.overrides)
        for button, preset in zip(self.preset_buttons, Preset):
            button.setChecked(not custom and preset is self.preset)
        for action, preset in zip(self.preset_actions.actions(), Preset):
            action.setChecked(not custom and preset is self.preset)
        self.custom_button.setChecked(custom)

        n = len(changing)
        self.write_button.setText(
            f"Write {n} cop{'y' if n == 1 else 'ies'}" if n else "Write copies"
        )
        for widget in (self.write_button, self.write_action):
            widget.setEnabled(bool(changing))
        self.review_button.setEnabled(bool(checked))
        self.review_action.setEnabled(bool(checked))
        self.count_label.setText(f"{len(checked)} of {len(self.files)} ticked" if has_files else "")

        folders = {p.parent for p in self.files}
        if len(folders) == 1:
            folder = next(iter(folders))
            self.location_label.setText(str(folder).replace(str(Path.home()), "~", 1))
            self.setWindowTitle(f"{folder.name} — Ichnos")
        else:
            self.location_label.setText(f"{len(folders)} folders" if folders else "")
            self.setWindowTitle("Ichnos")

        meta = self.files.get(self.focused) if self.focused is not None else None
        plan = self.plan_for(self.focused) if meta is not None else FilePlan()
        if meta is not None:
            removable = len(meta.removable)
            self.file_title.setText(meta.path.name)
            self.file_subtitle.setText(
                f"{meta.file_type} · {meta.file_size} · {len(meta.embedded)} embedded tags, {removable} removable"
            )
        else:
            self.file_title.setText("")
            self.file_subtitle.setText("")
        self.tag_tree.apply_plan(plan)
        self.side_panel.show_summary(meta, plan, len(checked), len(changing))
        self.photo_view_button.setEnabled(meta is not None)
        self.photo_view_action.setEnabled(meta is not None)
        if self.mode == "view":
            self._render_view()

    # Writing ---------------------------------------------------------------------

    def _checked_plans(self) -> list[tuple[FileMetadata, FilePlan]]:
        return [
            (self.files[p], self.plan_for(p))
            for p in self.file_list.checked_paths()
            if p in self.files
        ]

    def review(self) -> None:
        items = self._checked_plans()
        if not items:
            return
        if ReviewDialog(items, self).exec():
            self.write_copies()

    def write_copies(self) -> None:
        jobs = [(meta, plan) for meta, plan in self._checked_plans() if not plan.is_empty]
        if not jobs:
            QMessageBox.information(
                self, "Nothing to write", "None of the ticked files has anything to remove or edit."
            )
            return

        def job(progress):
            results, failures, taken = [], {}, set()
            for index, (meta, plan) in enumerate(jobs, start=1):
                destination = unique_output_path(meta.path, None, DEFAULT_SUFFIX, taken)
                taken.add(destination)
                try:
                    results.append(write_copy(meta, plan, destination))
                except Exception as error:  # noqa: BLE001 - reported per file
                    failures[meta.path] = str(error)
                progress(index, len(jobs))
            return results, failures

        dialog = QProgressDialog(self)
        dialog.setWindowTitle("Ichnos")
        dialog.setLabelText("Writing cleaned copies…")
        dialog.setRange(0, len(jobs))
        dialog.setCancelButton(None)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setValue(0)

        worker = self._start(job)
        worker.progressed.connect(lambda done, _total: dialog.setValue(done))
        worker.succeeded.connect(lambda payload: self._written(payload, dialog))
        worker.failed.connect(lambda _error: dialog.close())

    def _written(self, payload, dialog: QProgressDialog) -> None:
        dialog.close()
        results, failures = payload
        self.statusBar().showMessage(f"Wrote {len(results)} copies", 6000)
        results_dialog = ResultsDialog(results, failures, self)
        results_dialog.exec()
        if results_dialog.inspect_requested:
            self.add_files([r.destination for r in results])

    # View mode ---------------------------------------------------------------

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        viewing = mode == "view"
        self.stack.setCurrentIndex(0 if viewing else 1)
        # The photo gets the whole window; shortcuts keep working without the bars.
        self.menuBar().setVisible(not viewing)
        self.toolbar.setVisible(not viewing)
        self.statusBar().setVisible(not viewing)
        if viewing:
            self.view.setFocus()

    def open_single(self, path: Path) -> None:
        """Open one photo in view mode, able to browse the rest of its folder."""
        path = path.absolute()
        siblings = expand_paths([path.parent])
        if path not in siblings:  # e.g. an unusual extension the folder scan skips
            siblings = sorted([*siblings, path], key=lambda p: p.name.lower())
        self.enter_view(siblings, siblings.index(path))

    def enter_view(self, paths: list[Path], index: int) -> None:
        self.view_paths = list(paths)
        self.view_index = max(0, min(index, len(paths) - 1))
        self._set_mode("view")
        self._show_view_current()

    def show_photo_view(self) -> None:
        """From the folder view: show the selected photo, browsing the open list."""
        if self.focused is None:
            return
        paths = self.file_list.paths()
        self.enter_view(paths, paths.index(self.focused) if self.focused in paths else 0)

    def _view_meta(self, path: Path) -> FileMetadata | None:
        return self.files.get(path) or self.view_cache.get(path)

    def _view_box(self) -> QSize:
        screen = self.screen()
        if screen is None:
            return QSize(2560, 1600)
        size = screen.size() * screen.devicePixelRatio()
        return QSize(min(size.width(), MAX_IMAGE_SIDE), min(size.height(), MAX_IMAGE_SIDE))

    def _show_view_current(self) -> None:
        if not self.view_paths:
            return
        path = self.view_paths[self.view_index]
        image = self._view_images.get(path)
        if image is None:
            image = load_image(path, self._view_box())
            self._view_images[path] = image
            while len(self._view_images) > IMAGE_CACHE_SIZE:
                self._view_images.pop(next(iter(self._view_images)))
        kind = path.suffix.lstrip(".").upper() or "these"
        self.view.set_image(image, f"No preview for {kind} files.\nMetadata works as normal.")

        # Read this photo's metadata, and its neighbours' while exiftool is running anyway.
        nearby = [
            self.view_paths[i]
            for i in (self.view_index, self.view_index + 1, self.view_index - 1)
            if 0 <= i < len(self.view_paths)
        ]
        self._read_for_view(nearby)
        self._render_view()

    def _read_for_view(self, paths: list[Path]) -> None:
        needed = [
            p
            for p in paths
            if self._view_meta(p) is None
            and p not in self.view_errors
            and p not in self._view_reading
        ]
        if not needed:
            return
        self._view_reading.update(needed)

        def done(result) -> None:
            for meta in result.files:
                self.view_cache[meta.path] = meta
            self.view_errors.update(result.failures)
            self._view_reading.difference_update(needed)
            self._render_view()

        worker = self._start(lambda _progress: read_metadata(needed))
        worker.succeeded.connect(done)
        worker.failed.connect(lambda _error: self._view_reading.difference_update(needed))

    def _view_plan(self, meta: FileMetadata) -> FilePlan:
        # Manual ticks from the folder view count only for photos that are in it.
        overrides = self.overrides if meta.path in self.files else None
        return plan_for_file(meta, self.preset, overrides, self.edits.get(meta.path))

    def _render_view(self) -> None:
        if self.mode != "view" or not self.view_paths:
            return
        path = self.view_paths[self.view_index]
        meta = self._view_meta(path)
        saved = self.view_results.get(path)
        if saved is not None:
            result, plan = saved
        else:
            result, plan = None, self._view_plan(meta) if meta is not None else None
        folder = str(path.parent).replace(str(Path.home()), "~", 1)
        self.view.show_state(
            ViewState(
                path=path,
                position=self.view_index + 1,
                total=len(self.view_paths),
                folder_label=folder,
                preset=self.preset,
                meta=meta,
                plan=plan,
                result=result,
                reading=path in self._view_reading,
                cleaning=path in self._view_cleaning,
                error=self.view_errors.get(path, ""),
            )
        )
        self.setWindowTitle(f"{path.name} — Ichnos")

    def _view_navigate(self, step: int) -> None:
        index = self.view_index + step
        if 0 <= index < len(self.view_paths):
            self.view_index = index
            self._show_view_current()

    def _view_clean(self) -> None:
        if not self.view_paths:
            return
        path = self.view_paths[self.view_index]
        meta = self._view_meta(path)
        if meta is None or path in self._view_cleaning:
            return
        plan = self._view_plan(meta)
        if plan.is_empty:
            return
        self._view_cleaning.add(path)
        self._render_view()

        def job(_progress) -> WriteResult:
            return write_copy(meta, plan, unique_output_path(meta.path))

        def done(result: WriteResult) -> None:
            self._view_cleaning.discard(path)
            self.view_results[path] = (result, plan)
            self._render_view()

        def failed(_error) -> None:  # the message itself comes from _worker_failed
            self._view_cleaning.discard(path)
            self._render_view()

        worker = self._start(job)
        worker.succeeded.connect(done)
        worker.failed.connect(failed)

    def _view_open_copy(self, destination: Path) -> None:
        if destination not in self.view_paths:
            self.view_paths.insert(self.view_index + 1, destination)
        self.view_index = self.view_paths.index(destination)
        self._show_view_current()

    def _view_details(self) -> None:
        """Tab: the full tag table for the photo being viewed."""
        if not self.view_paths:
            return
        path = self.view_paths[self.view_index]
        meta = self._view_meta(path)
        if meta is None:
            return  # still reading; Tab again in a moment
        if path not in self.files:
            self.files[path] = meta
            self.file_list.add(meta, load_image(path, THUMB_SIZE * 2))
        self._set_mode("details")
        self.file_list.focus_path(path)
        self._refresh()

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _leave_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
