# python-xdiskusage

A Python + tkinter port of Bill Spitzak's [xdiskusage](https://xdiskusage.sourceforge.net/),
which graphically displays the output of `du`. Each white box is a folder
sized by its total; its sub-folders and files are stacked to its right,
column by column — so you can see at a glance what is eating your disk.

It is a single self-contained script (`xdiskusage.py`) that needs **nothing
beyond the Python standard library**. The only requirement is that the Python
interpreter has `tkinter` (Tk) available — which it does in uv-managed
CPython, the python.org installers, and distro `python3-tk` packages.

Runs on macOS and Linux.

> I love xdiskusage so much (I've been using it for ages), but wanted to try a
> port of it to Python using Claude Code. Side effect: it's faster!

## The main use case: pipe `du` into it

```sh
du -akx /path | ./xdiskusage.py
```

- `-a` measure every file (not just directories)
- `-k` sizes in 1024-byte units **(required — the display assumes kilobytes)**
- `-x` stay on one filesystem

That's the recommended workflow: run `du` however you like and pipe it in.

## Quick start with uv (no virtualenv, no pip installs)

The script carries [PEP 723](https://peps.python.org/pep-0723/) inline
metadata, so [uv](https://docs.astral.sh/uv/) runs it directly and supplies a
Python that already bundles Tk — no Homebrew, no `pip install`, no system Tcl/Tk:

```sh
# run it directly (the shebang is `#!/usr/bin/env -S uv run --script`)
./xdiskusage.py

# or explicitly
uv run xdiskusage.py

# the main workflow
du -akx ~ | uv run xdiskusage.py
```

The first run downloads a standalone CPython into uv's cache; after that it's
instant. The script declares `dependencies = []`, so nothing is installed.

## Other ways to invoke it

```sh
./xdiskusage.py /some/dir        # run du on a directory for you and display it
./xdiskusage.py saved-du.txt     # treat a file as previously-saved du output
./xdiskusage.py -                # read du output from stdin
./xdiskusage.py                  # no args: browse filesystems found by df
./xdiskusage.py -a /some/dir     # pass -a to the du it runs
```

You can pass several directories/files to open several windows.

## Running with a virtualenv instead of uv

The script has **zero pip dependencies**, so a venv only needs a base Python
that includes `tkinter`. Pick whichever base you have:

### Easiest: a uv-managed venv (Tk is bundled)

```sh
uv venv                  # creates .venv from a uv-managed Python (has Tk)
uv run --active xdiskusage.py
# or activate and use plain python:
source .venv/bin/activate
python xdiskusage.py
```

### Classic `python3 -m venv`

A venv inherits Tk from the Python that created it, so the base interpreter
must have `tkinter`:

```sh
python3 -m venv .venv
source .venv/bin/activate     # Windows: .venv\Scripts\activate
python xdiskusage.py
```

If you get `ModuleNotFoundError: No module named '_tkinter'`, the base Python
lacks Tk. Fix it by creating the venv from a Tk-capable Python:

- **macOS (Homebrew Python):** `brew install python-tk@3.13` (match your
  version), or just use the uv-managed venv above, or the python.org installer
  (it bundles Tk).
- **Debian/Ubuntu:** `sudo apt install python3-tk`, then recreate the venv.
- **Fedora:** `sudo dnf install python3-tkinter`.
- **Arch:** `sudo pacman -S tk`.

Verify with:

```sh
python -c "import tkinter; print(tkinter.TkVersion)"
```

## Controls

Click a box to select it (it gets a red outline). The left-most box is the
current root; press Enter on a box to blow it up to fill the window.

| Key | Action |
|-----|--------|
| → / click deeper | Into first child |
| ↓ | Next sibling |
| ↑ | Previous sibling |
| ← | Out to parent |
| Enter / double-click | Make current box the root |
| `/` | Move the root up one level |
| `h` | Hide the current box (rescale the rest) |
| `H` | Unhide everything under the current box |
| `s` / `r` | Sort largest / smallest first |
| `a` / `z` | Sort alphabetical / reverse |
| `u` | Restore original (du) order |
| `2`–`9`, `0`, `1` | Show 2–11 columns |
| `c` | Copy the current path to the clipboard |
| `p` | Export the current view to PostScript |
| Esc | Close this window |
| `q` | Quit |

Right-click (or two-finger click) opens a menu with all of the above.

When you select a filesystem from the `df` browser, three extra boxes report
what `df` knows that `du` could not see:

- **(free)** — free space reported by `df`.
- **(permission denied)** — space `df` counts as used but `du` could not
  reach (permission errors, or deleted-but-still-open files).
- **(inodes)** — filesystem overhead (the gap between the disk total and
  used + available).

## Notes / differences from the original

- The original is FLTK/C++; this is a from-scratch tkinter reimplementation —
  no FLTK is involved or required.
- Each box is labelled with a single line (`name  size`) anchored at its
  top-left corner, truncated with `…` to fit. (The original centred a
  two-line label; multi-line canvas text does not paint reliably on macOS
  Tk 9, and a top-left label is easier to find in a tall box anyway.)
- Printing in the original shells out to `lpr`/PostScript. Here, `p` exports
  the current canvas to a `.ps` file via Tk's built-in PostScript writer.
- Sizes are assumed to be kilobytes, so always run `du` with `-k` (the
  built-in directory scan and disk browser already do).

## Provenance

This is a Python/tkinter port derived from the source of Bill Spitzak's
`xdiskusage` (version 1.60), which was inspired by Phillip C. Dykstra's `xdu`.

- Upstream original: <https://xdiskusage.sourceforge.net/>
  (git: `git://git.code.sf.net/p/xdiskusage/git`)
- Original Copyright (C) 2021 Bill Spitzak
- Python port Copyright (C) 2026 Patrick van Staveren

Because this port is a derivative work of the GPL-licensed original (its
algorithms and UI were ported from the source, not clean-room reimplemented),
it is distributed under the **same license**.

## License

`SPDX-License-Identifier: GPL-2.0-or-later`

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 2 of the License, or (at your option) any later
version. It is distributed WITHOUT ANY WARRANTY. The full license text is in
the [`LICENSE`](LICENSE) file.
