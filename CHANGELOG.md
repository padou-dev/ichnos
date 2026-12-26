# Changelog

All notable changes to Ichnos are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [0.2.1] - 2026-12-25

### Fixed

- The window tests opened real windows and could hang when run inside a
  desktop session that sets its own Qt platform, such as Omarchy (which sets
  `QT_QPA_PLATFORM=wayland`). This broke `makepkg`'s check step. They now
  always run off-screen.
- Results of background work (reading metadata, writing copies) could get
  lost on their way back to the window: a photo could stay on "Reading
  metadata…", or opening files or cleaning could seem to do nothing. Background
  jobs now run in a thread pool, and the window collects finished results
  itself on a timer, so nothing has to be handed across threads.
- exiftool calls give up with an error after five minutes instead of waiting
  forever.
- The window tests delete their windows when they finish, so the test suite no
  longer slows down as it goes, and print a diagnosis if a test ever hangs.

## [0.2.0] - 2026-12-25

### Added

- View mode: a single photo opens filling the window, with a badge that sums up
  what it reveals (location, the author's name, the camera's serial number, a
  hidden thumbnail) and says which of those the current preset removes.
- One-button cleaning in view mode, writing `name_clean.ext` next to the
  original and checking it afterwards. "Open the clean copy" shows the copy so
  you can see it is clean.
- Browsing the other photos in the same folder with the arrow keys or the
  on-screen arrows.
- Tab (or the Details button) shows every tag; Esc or "Photo view" goes back.
- Full screen with F or F11.
- `ichnos/traces.py`: the plain-language summary behind the badge, with tests.

### Changed

- Ichnos has its own dark and light palette, following the system's setting
  when there is no Omarchy theme, and a monospace font throughout.
- The tag table has shaded group rows, and groups with nothing removable start
  collapsed.
- Long file names in the file list are shortened in the middle.

### Fixed

- Omarchy 4 themes are found in their new location
  (`~/.local/state/omarchy/current/theme`) and their named colours are used.
- exiftool is found on Arch Linux when it isn't on the PATH
  (`/usr/bin/vendor_perl`), for example when Ichnos is started from a launcher.
- exiftool errors about a file are matched to that file on Windows.
- CI fails, rather than skipping every test, if exiftool is missing.

## [0.1.0] - 2026-10-21

### Added

- Main window: file list with thumbnails, grouped tag table, preview and a
  summary of pending changes.
- Presets: Location only, Share-safe and Strip all, plus ticking individual tags.
- Editing of artist, copyright, date and description tags.
- Cleaned copies written next to the originals and verified after writing.
- Protection for orientation, colour profiles, image structure and RAW data.
- Command line: `ichnos show`, `ichnos strip`, `ichnos presets`.
- Omarchy theme support with live theme switching.
- Desktop file, AppStream metadata, icon, man page and an Arch PKGBUILD.
