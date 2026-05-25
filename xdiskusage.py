#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
#
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Copyright (C) 2021 Bill Spitzak  (original FLTK program "xdiskusage")
# Copyright (C) 2026 Patrick van Staveren  (Python/tkinter port)
#
# This file is a Python/tkinter port of xdiskusage, derived from its source.
# Changes from the original: rewritten in Python using tkinter instead of
# FLTK; PostScript printing replaced with a canvas PostScript export; box
# labels drawn as two separate single-line items (name over size) because
# multi-line canvas text does not paint on macOS Tk 9. Port begun 2026 by
# Patrick van Staveren.
# Upstream original: git://git.code.sf.net/p/xdiskusage/git
#
# This program is free software; you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the Free
# Software Foundation; either version 2 of the License, or (at your option)
# any later version. This program is distributed in the hope that it will be
# useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General
# Public License (the LICENSE file) for more details.
"""xdiskusage.py - graphical display of "du" output.

A Python/tkinter port of Bill Spitzak's FLTK program "xdiskusage"
(https://xdiskusage.sourceforge.net/), which was itself inspired by
Phillip C. Dykstra's "xdu".

It draws the output of "du" as nested boxes: each white box is a folder
sized by its total, and its sub-folders/files are stacked to its right.

The primary workflow is piping du output in:

    du -akx /path | ./xdiskusage.py

You can also pass a directory (du is run for you), a file containing
saved du output, or nothing at all (a disk browser built from "df").

This file requires nothing beyond the Python standard library; tkinter
must be available in the interpreter (it is in uv-managed CPython, the
python.org installers, and distro python3-tk packages).

Original program Copyright (C) 2021 Bill Spitzak. Python port Copyright (C)
2026 Patrick van Staveren. Licensed under the GNU GPL v2 or later; see the
LICENSE file.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass

# --------------------------------------------------------------------------
# Platform-specific du/df commands (mirrors the #ifdef block in xdiskusage.C).
# We always pass -k so sizes are in 1024-byte units, matching formatk().
# --------------------------------------------------------------------------
if sys.platform == "darwin" or "bsd" in sys.platform:
    DU_ARGS = ["du", "-k", "-x"]
    DF_ARGS = ["df", "-k", "-P"]
elif sys.platform.startswith("sunos"):
    DU_ARGS = ["du", "-k", "-d"]
    DF_ARGS = ["df", "-k"]
else:  # linux and friends
    DU_ARGS = ["du", "-k", "-x"]
    DF_ARGS = ["df", "-k", "-P"]

# Cap on path depth. The C original used MAXDEPTH=100; we allow more but still
# bound it so pathological/hostile input cannot drive the recursive tree
# walkers (sort_tree, visible_depth) past Python's recursion limit. Paths
# deeper than this have their tail attributed to the node at the cap.
MAX_DEPTH = 256


# --------------------------------------------------------------------------
# Number formatting
# --------------------------------------------------------------------------
def formatk(k: int) -> str:
    """Turn a number of kilobytes into friendly text (e.g. 1.5M, 2.34G)."""
    dk = float(k)
    index = 0
    while dk >= 1024.0:
        index += 1
        dk /= 1024.0
    if index:
        return f"{dk:.4g}{'KMGTPEZY'[index]}"
    return f"{int(k)}K"


# --------------------------------------------------------------------------
# Tree of folders/files
# --------------------------------------------------------------------------
class Node:
    """One folder or file in the tree.

    Unlike the C original (which used child/brother linked lists), children
    are kept in a plain list and every node carries a parent pointer, which
    makes navigation and sorting straightforward in Python.
    """

    __slots__ = ("name", "size", "ordinal", "hidden", "parent", "children")

    def __init__(self, name, size=0, parent=None, ordinal=0):
        self.name = name
        self.size = size
        self.ordinal = ordinal  # original read order, for "unsorted"
        self.hidden = False
        self.parent = parent
        self.children = []

    def depth(self) -> int:
        """Number of ancestors above this node (the tree root is depth 0)."""
        d = 0
        n = self.parent
        while n is not None:
            d += 1
            n = n.parent
        return d

    def hidden_child_size(self) -> int:
        return sum(c.size for c in self.children if c.hidden)

    def visible_depth(self, quit_after: int) -> int:
        """Depth of non-hidden descendants, capped at quit_after (for drawing)."""
        found = 0
        for c in self.children:
            if c.hidden:
                continue
            t = c.visible_depth(quit_after - 1)
            if t > found:
                found = t
                if found + 1 >= quit_after:
                    break
        return found + 1


@dataclass
class Disk:
    """One row from "df"."""

    mount: str
    total: int
    used: int
    avail: int


def _fix_tree(n: Node) -> None:
    """Give a directory a total from its children if du did not report one."""
    if n.size:
        return
    n.size = sum(c.size for c in n.children)


def _set_at(lst, idx, value):
    while len(lst) <= idx:
        lst.append(None)
    lst[idx] = value


class DuParseError(Exception):
    pass


def parse_du(lines, disk: Disk | None = None):
    """Parse "du" output into a tree, returning the root Node.

    This is a faithful port of the line-by-line stack algorithm in
    OutputWindow::make(): each line is "<size><whitespace><path>", paths
    appear with children before their parent, and missing totals are filled
    in. `lines` is any iterable of strings (with or without trailing
    newlines). `disk` (from df) adds the (free)/(permission denied)/(inodes)
    summary boxes.
    """
    root = Node(None, 0)
    ordinal = 0

    lastnode = [root]      # lastnode[depth] -> deepest node seen at that depth
    totals = [0]           # running total snapshot per depth
    runningtotal = 0
    currentdepth = 0
    saw_data = False

    for raw in lines:
        line = raw.rstrip("\n").rstrip("\r")
        n_chars = len(line)

        # leading whitespace, then the size digits
        j = 0
        while j < n_chars and line[j].isspace():
            j += 1
        k = j
        while k < n_chars and line[k].isdigit():
            k += 1
        if k == j:  # no number at the start
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue  # blank line or comment
            raise DuParseError(f"does not look like du output: {line!r}")
        size = int(line[j:k])

        p = k
        if p < n_chars and not line[p].isspace():
            raise DuParseError(f"does not look like du output: {line!r}")
        while p < n_chars and line[p].isspace():
            p += 1
        pathstr = line[p:]

        if pathstr.startswith("/"):
            if root.name is None:
                root.name = "/"
            pathstr = pathstr[1:]
        parts = [seg for seg in pathstr.split("/") if seg]
        if len(parts) > MAX_DEPTH:
            # truncate very deep paths (the size lands on the capped ancestor)
            parts = parts[:MAX_DEPTH]
        newdepth = len(parts)
        saw_data = True

        # how many leading path components match the previous line's path
        match = 0
        while (match < newdepth and match < currentdepth
               and parts[match] == lastnode[match + 1].name):
            match += 1

        # subdirectories we are leaving: fill in any totals du omitted
        for jj in range(currentdepth, match, -1):
            _fix_tree(lastnode[jj])

        node = lastnode[match]
        for jj in range(match, newdepth):
            ordinal += 1
            child = Node(parts[jj], 0, parent=node, ordinal=ordinal)
            node.children.append(child)
            _set_at(lastnode, jj + 1, child)
            _set_at(totals, jj + 1, runningtotal)
            node = child

        node.size = size
        _set_at(totals, newdepth, totals[newdepth] if newdepth < len(totals) else 0)
        totals[newdepth] += size
        runningtotal = totals[newdepth]
        currentdepth = newdepth

    if not saw_data:
        raise DuParseError("empty or no usable du output")

    # collapse single-child roots that du gave no size of their own, e.g.
    # turn  / -> usr -> ...  into a single "/usr" root.
    while len(root.children) == 1 and not root.size:
        child = root.children[0]
        if root.name:
            name = root.name
            if not name.endswith("/"):
                name += "/"
            root.name = name + (child.name or "")
        else:
            root.name = child.name
        root.size = child.size
        root.children = child.children
        for c in root.children:
            c.parent = root
        for jj in range(1, currentdepth):
            lastnode[jj] = lastnode[jj + 1]
        if currentdepth:
            currentdepth -= 1

    # any directories still missing a total at end of input
    for jj in range(currentdepth, 0, -1):
        if jj < len(lastnode) and lastnode[jj] is not None:
            _fix_tree(lastnode[jj])

    # extra boxes describing what df knows that du could not see
    if disk is not None:
        if disk.used > runningtotal:
            ordinal += 1
            root.children.append(
                Node("(permission denied)", disk.used - runningtotal, root, ordinal))
            runningtotal = disk.used
        if disk.avail:
            ordinal += 1
            root.children.append(Node("(free)", disk.avail, root, ordinal))
            runningtotal += disk.avail
        if disk.total > runningtotal:
            ordinal += 1
            root.children.append(
                Node("(inodes)", disk.total - runningtotal, root, ordinal))
            runningtotal = disk.total

    root.size = runningtotal
    return root


# --------------------------------------------------------------------------
# Sorting
# --------------------------------------------------------------------------
def sort_tree(node: Node, key, reverse=False) -> None:
    node.children.sort(key=key, reverse=reverse)
    for c in node.children:
        sort_tree(c, key, reverse)


_SORTS = {
    "s": (lambda c: c.size, True),    # largest first
    "r": (lambda c: c.size, False),   # smallest first
    "a": (lambda c: c.name or "", False),   # alphabetical
    "z": (lambda c: c.name or "", True),    # reverse alphabetical
    "u": (lambda c: c.ordinal, False),      # original (unsorted) order
}


def path_of(node: Node) -> str:
    """Full slash-joined path from the tree root down to `node`."""
    chain = []
    n = node
    while n is not None:
        chain.append(n)
        n = n.parent
    chain.reverse()
    buf = ""
    for a in chain[:-1]:
        if a.name:
            buf += a.name
            if not buf.endswith("/"):
                buf += "/"
    buf += node.name or ""
    return buf


# --------------------------------------------------------------------------
# Subprocess helpers
# --------------------------------------------------------------------------
def run_du(path: str, all_files: bool):
    """Yield lines of "du" output for a directory."""
    args = list(DU_ARGS)
    if all_files:
        args.append("-a")
    args.append(path)
    try:
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors="replace")
    except OSError as e:
        raise DuParseError(f"could not run {' '.join(args)}: {e}") from e
    assert proc.stdout is not None
    try:
        yield from proc.stdout
    finally:
        proc.stdout.close()
        proc.wait()


# A "df -P" row is: Filesystem  1024-blocks  Used  Available  Capacity  Mount
# Both the device and the mount point may contain spaces (e.g. an SMB share or
# "/Volumes/Macintosh HD"), so we don't split on whitespace and count columns.
# Instead we anchor on the three integer columns, the capacity token, and a
# mount path beginning with "/" that runs to the end of the line.
_DF_RE = re.compile(r"^.+?\s+(\d+)\s+(\d+)\s+(\d+)\s+\S+\s+(/.*?)\s*$")


def get_disks():
    """Run df and return a list of Disk records (mirrors reload_cb)."""
    try:
        out = subprocess.run(
            DF_ARGS, capture_output=True, text=True, errors="replace").stdout
    except OSError as e:
        raise DuParseError(f"could not run {' '.join(DF_ARGS)}: {e}") from e
    disks = []
    for line in out.splitlines():
        m = _DF_RE.match(line)
        if not m:
            continue  # header row, blank line, or non-"/" mount
        total, used, avail, mount = m.groups()
        disks.append(Disk(mount, int(total), int(used), int(avail)))
    return disks


COPYRIGHT = """xdiskusage.py - Python/tkinter port
Original xdiskusage v1.60, Copyright (C) 2021 Bill Spitzak
Python port, Copyright (C) 2026 Patrick van Staveren
Based on xdu by Phillip C. Dykstra

This program is free software; you can redistribute it and/or modify it
under the terms of the GNU General Public License as published by the
Free Software Foundation; either version 2 of the License, or (at your
option) any later version.

This program is distributed in the hope that it will be useful, but
WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE."""


# ==========================================================================
# Everything below needs tkinter. It is imported here so the parsing code
# above can be imported and tested in a Python without a display.
# ==========================================================================
def _build_gui():
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import messagebox, filedialog

    BACKGROUND = "#d9d9d9"
    LINE_COLOR = "#808080"
    MAXDEPTH_DEFAULT_COLS = 5

    # window defaults that drift as the user resizes/recolumns, like the
    # window_w/window_h/ncols globals in the original.
    state = {"w": 600, "h": 480, "ncols": MAXDEPTH_DEFAULT_COLS}

    app_root = tk.Tk()
    app_root.withdraw()  # we only ever show Toplevels
    open_windows = set()

    def register(win):
        open_windows.add(win)

    def unregister(win):
        open_windows.discard(win)
        if not open_windows:
            app_root.quit()

    def quit_all():
        app_root.quit()

    # ---- the disk-usage display window ----------------------------------
    class DisplayWindow(tk.Toplevel):
        def __init__(self, title, root_node):
            super().__init__(app_root)
            register(self)
            self.root = root_node
            self.current_root = root_node
            self.current_node = root_node
            self.ncols = state["ncols"]
            self.cw = state["w"]
            self.ch = state["h"]
            self.font = tkfont.Font(family="Helvetica", size=10)
            self._lineh = self.font.metrics("linespace")

            self.geometry(f"{state['w']}x{state['h']}")
            self.canvas = tk.Canvas(self, bg=BACKGROUND, highlightthickness=0)
            self.canvas.pack(fill="both", expand=True)

            # default sort: largest first
            key, rev = _SORTS["s"]
            sort_tree(self.root, key, rev)

            self._make_menu()
            self._bind_events()
            self._update_title()
            self.after(0, lambda: (self.focus_set(), self.redraw()))

        # -- menu --
        def _make_menu(self):
            m = tk.Menu(self, tearoff=0)
            m.add_command(label="Set root  (Enter)", command=self.set_root_to_current)
            m.add_command(label="In  (→)", command=self.nav_in)
            m.add_command(label="Next  (↓)", command=self.nav_next)
            m.add_command(label="Previous  (↑)", command=self.nav_previous)
            m.add_command(label="Out  (←)", command=self.nav_out)
            m.add_command(label="Root out  (/)", command=self.root_out)
            m.add_separator()
            m.add_command(label="Hide  (h)", command=self.hide_current)
            m.add_command(label="Unhide  (H)", command=self.unhide_current)
            sortm = tk.Menu(m, tearoff=0)
            sortm.add_command(label="Largest first  (s)", command=lambda: self.do_sort("s"))
            sortm.add_command(label="Smallest first  (r)", command=lambda: self.do_sort("r"))
            sortm.add_command(label="Alphabetical  (a)", command=lambda: self.do_sort("a"))
            sortm.add_command(label="Reverse alphabetical  (z)", command=lambda: self.do_sort("z"))
            sortm.add_command(label="Unsorted  (u)", command=lambda: self.do_sort("u"))
            m.add_cascade(label="Sort", menu=sortm)
            colm = tk.Menu(m, tearoff=0)
            for cols in range(2, 12):
                colm.add_command(label=str(cols),
                                 command=lambda c=cols: self.set_columns(c))
            m.add_cascade(label="Columns", menu=colm)
            m.add_separator()
            m.add_command(label="Copy path to clipboard  (c)", command=self.copy_path)
            m.add_command(label="Export PostScript…  (p)", command=self.export_ps)
            m.add_command(label="About", command=self.show_about)
            m.add_separator()
            m.add_command(label="Close window  (Esc)", command=self.close)
            m.add_command(label="Quit  (q)", command=quit_all)
            self.menu = m

        def _popup_menu(self, event):
            self.hit_test(event.x, event.y)  # select node under cursor first
            try:
                self.menu.tk_popup(event.x_root, event.y_root)
            finally:
                self.menu.grab_release()

        # -- events --
        def _bind_events(self):
            c = self.canvas
            c.bind("<Configure>", self._on_configure)
            c.bind("<Button-1>", self._on_click)
            c.bind("<Double-Button-1>", self._on_double)
            for b in ("<Button-3>", "<Button-2>"):
                c.bind(b, self._popup_menu)
            self.bind("<Right>", lambda e: self.nav_in())
            self.bind("<Down>", lambda e: self.nav_next())
            self.bind("<Up>", lambda e: self.nav_previous())
            self.bind("<Left>", lambda e: self.nav_out())
            self.bind("<Return>", lambda e: self.set_root_to_current())
            self.bind("<slash>", lambda e: self.root_out())
            self.bind("h", lambda e: self.hide_current())
            self.bind("H", lambda e: self.unhide_current())
            for ch in "srazu":
                self.bind(ch, lambda e, ch=ch: self.do_sort(ch))
            # 2..9 -> 2..9 columns, 0 -> 10, 1 -> 11 (matches the original)
            for digit, cols in {"2": 2, "3": 3, "4": 4, "5": 5, "6": 6,
                                 "7": 7, "8": 8, "9": 9, "0": 10, "1": 11}.items():
                self.bind(digit, lambda e, c=cols: self.set_columns(c))
            self.bind("c", lambda e: self.copy_path())
            self.bind("p", lambda e: self.export_ps())
            self.bind("q", lambda e: quit_all())
            self.bind("<Escape>", lambda e: self.close())
            self.protocol("WM_DELETE_WINDOW", self.close)

        def _on_configure(self, event):
            self.cw, self.ch = event.width, event.height
            state["w"], state["h"] = event.width, event.height
            self.redraw()

        def close(self):
            unregister(self)
            self.destroy()

        # -- title / labels --
        def _update_title(self):
            self.title(path_of(self.current_root) or "xdiskusage")

        # -- selection state changes (no redraw; callers redraw once) --
        def _set_current(self, n):
            self.current_node = n
            n.hidden = False
            if n.depth() <= self.current_root.depth():
                self._set_root(n)
            m = n.depth() - self.current_root.depth() + 1
            if m > self.ncols:
                self.ncols = m
                state["ncols"] = m

        def _set_root(self, n):
            self.current_root = n
            self._update_title()
            m = self.current_node.depth() - n.depth() + 1
            if m > self.ncols:
                self.ncols = m
                state["ncols"] = m

        # -- navigation handlers (each redraws) --
        def set_current(self, n):
            self._set_current(n)
            self.redraw()

        def set_root(self, n):
            self._set_root(n)
            self.redraw()

        def nav_in(self):
            for c in self.current_node.children:
                if not c.hidden:
                    self.set_current(c)
                    return

        def nav_next(self):
            sibs = self._siblings(self.current_node)
            seen = False
            for c in sibs:
                if seen and not c.hidden:
                    self.set_current(c)
                    return
                if c is self.current_node:
                    seen = True

        def nav_previous(self):
            prev = None
            for c in self._siblings(self.current_node):
                if c is self.current_node:
                    if prev is not None:
                        self.set_current(prev)
                    return
                if not c.hidden:
                    prev = c

        def nav_out(self):
            if self.current_node.parent is not None:
                self.set_current(self.current_node.parent)

        def root_out(self):
            if self.current_root.parent is not None:
                self.set_root(self.current_root.parent)

        def set_root_to_current(self):
            self.set_root(self.current_node)

        def _siblings(self, n):
            return n.parent.children if n.parent is not None else [n]

        def hide_current(self):
            n = self.current_node
            n.hidden = True
            # move selection off the now-hidden node
            for c in self._siblings(n):
                if c is not n and not c.hidden:
                    self.set_current(c)
                    return
            if n.parent is not None:
                self.set_current(n.parent)
            else:
                self.redraw()

        def unhide_current(self):
            def unhide(n):
                n.hidden = False
                for c in n.children:
                    unhide(c)
            unhide(self.current_node)
            self.redraw()

        def do_sort(self, which):
            key, rev = _SORTS[which]
            sort_tree(self.root, key, rev)
            self.redraw()

        def set_columns(self, n):
            # state["ncols"] is the process-wide preference new windows inherit,
            # so record the user's choice even if this window already shows n.
            state["ncols"] = n
            if n == self.ncols:
                return
            # clamp current node so it stays within the visible columns
            limit = self.current_root.depth() + n - 1
            while self.current_node.depth() > limit and self.current_node.parent:
                self.current_node = self.current_node.parent
            self.ncols = n
            self.redraw()

        def copy_path(self):
            p = path_of(self.current_node)
            self.clipboard_clear()
            self.clipboard_append(p)

        def show_about(self):
            messagebox.showinfo("About xdiskusage.py", COPYRIGHT, parent=self)

        def export_ps(self):
            fn = filedialog.asksaveasfilename(
                parent=self, title="Export PostScript",
                defaultextension=".ps",
                initialfile="xdiskusage.ps",
                filetypes=[("PostScript", "*.ps"), ("All files", "*")])
            if not fn:
                return
            try:
                self.canvas.postscript(file=fn, colormode="color",
                                       width=self.cw, height=self.ch)
            except Exception as e:  # noqa: BLE001 - report any Tk error
                messagebox.showerror("Export failed", str(e), parent=self)

        # -- hit testing (port of OutputWindow::handle) --
        def hit_test(self, X, Y):
            if X < 0 or X >= self.cw or Y < 0 or Y >= self.ch:
                return
            if self.current_root.size <= 0:
                return
            column = X * self.ncols // self.cw
            if column <= 0:
                self.set_current(self.current_root)
                return
            scale = (self.ch - 1) / self.current_root.size
            offset = 0.0
            n = self.current_root
            row = 0
            d = 0
            while n is not None and d < column:
                hidden = n.hidden_child_size()
                if hidden >= n.size:
                    n = None
                    break
                s2 = scale * n.size / (n.size - hidden)
                offset += row * (scale - s2)
                scale = s2
                found = None
                for c in n.children:
                    if c.hidden:
                        continue
                    y1 = int((row + c.size) * scale + offset + 0.5)
                    if Y < y1:
                        found = c
                        break
                    row += c.size
                n = found
                d += 1
            if n is not None:
                self.set_current(n)

        def _on_click(self, event):
            self.focus_set()
            self.hit_test(event.x, event.y)

        def _on_double(self, event):
            if (self.current_node is self.current_root
                    and self.current_root.parent is not None):
                self.set_current(self.current_root.parent)
            else:
                self.set_root(self.current_node)

        # -- drawing (port of OutputWindow::draw / draw_tree) --
        def redraw(self):
            c = self.canvas
            c.delete("all")
            if self.current_root.size <= 0:
                return
            scale = (self.ch - 1) / self.current_root.size
            self._draw([self.current_root], 0, 0, scale, 0.0)

        def _fit(self, text, maxw):
            """Truncate `text` with an ellipsis so it fits within maxw pixels."""
            if maxw <= 4 or not text:
                return ""
            if self.font.measure(text) <= maxw:
                return text
            ell = "…"
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.font.measure(text[:mid] + ell) <= maxw:
                    lo = mid
                else:
                    hi = mid - 1
            return text[:lo] + ell if lo else ""

        def _draw_label(self, n, X, Y, W, H):
            """Label a box like the original: name above its size, vertically
            centered. Drawn as two separate single-line items (not one
            multi-line item) because multi-line canvas text does not paint on
            macOS Tk 9."""
            maxw = W - 8
            if maxw <= 4:
                return
            c = self.canvas
            cy = Y + H / 2
            lh = self._lineh
            if H >= 2 * lh:
                name = self._fit(n.name, maxw)
                if not name:
                    return
                c.create_text(X + 4, cy - lh / 2, anchor="w", text=name,
                              fill="black", font=self.font)
                size = self._fit(formatk(n.size), maxw)
                if size:
                    c.create_text(X + 4, cy + lh / 2, anchor="w", text=size,
                                  fill="black", font=self.font)
            elif H > lh:
                # too short for two lines: one centered "name  size" line
                label = self._fit(f"{n.name}  {formatk(n.size)}", maxw) \
                    or self._fit(n.name, maxw)
                if label:
                    c.create_text(X + 4, cy, anchor="w", text=label,
                                  fill="black", font=self.font)

        def _draw(self, nodes, column, row, scale, offset):
            if column >= self.ncols:
                return
            c = self.canvas
            W_px = self.cw
            X = (W_px - 1) * column // self.ncols
            Xr = (W_px - 1) * (column + 1) // self.ncols
            W = Xr - X
            for n in nodes:
                if n is self.current_root:
                    nexty = self.ch - 1
                elif n.hidden:
                    continue
                else:
                    nexty = int((row + n.size) * scale + offset + 0.5)
                Y = int(row * scale + offset + 0.5)
                H = nexty - Y
                if H > 1:
                    c.create_rectangle(X, Y, X + W, Y + H,
                                       fill="white", outline="black")
                    if n.name and H > self._lineh:
                        self._draw_label(n, X, Y, W, H)
                    if column + 1 < self.ncols and n.children:
                        hidden = n.hidden_child_size()
                        if hidden > 0:
                            yy = int((row + hidden) * scale + offset + 0.5)
                            c.create_line(X, yy, X + 10, yy, fill="black")
                            c.create_line(X + 10, yy, X + W, Y, fill="black")
                        if hidden < n.size:
                            s2 = scale * n.size / (n.size - hidden)
                            self._draw(n.children, column + 1, row, s2,
                                       offset + row * (scale - s2))
                    if n is self.current_node:
                        c.create_rectangle(X + 1, Y + 1, X + W - 1, Y + H - 1,
                                           outline="red")
                else:
                    # too short for a box: draw a thin line whose length hints
                    # at how deeply nested the (mostly invisible) content is.
                    depth = n.visible_depth(self.ncols - column)
                    r_px = (W_px - 1) * (column + depth) // self.ncols
                    if r_px > X:
                        c.create_line(X, Y, r_px, Y, fill=LINE_COLOR)
                    if n is self.current_node:
                        c.create_rectangle(X, Y, X + W, Y + max(H, 1),
                                           outline="red")
                if n is self.current_root:
                    break
                row += n.size

    # ---- the df disk browser --------------------------------------------
    class DiskChooser(tk.Toplevel):
        def __init__(self):
            super().__init__(app_root)
            register(self)
            self.title("Disk Usage Display")
            self.geometry("440x300")
            self.disks = []

            top = tk.Frame(self)
            top.pack(fill="x", padx=8, pady=6)
            tk.Label(top, text="Select a file system:").pack(side="left")
            tk.Button(top, text="Reload", command=self.reload).pack(side="right")
            tk.Button(top, text="About", command=self.show_about).pack(side="right", padx=4)

            self.listbox = tk.Listbox(self, activestyle="none")
            self.listbox.pack(fill="both", expand=True, padx=8)
            self.listbox.bind("<Double-Button-1>", lambda e: self.scan_selected())
            self.listbox.bind("<Return>", lambda e: self.scan_selected())

            self.all_files = tk.BooleanVar(value=True)
            opts = tk.Frame(self)
            opts.pack(fill="x", padx=8, pady=4)
            tk.Checkbutton(opts, text="Measure every file (du -a)",
                           variable=self.all_files).pack(side="left")

            entry = tk.Frame(self)
            entry.pack(fill="x", padx=8, pady=6)
            tk.Label(entry, text="or enter a path:").pack(side="left")
            self.path_var = tk.StringVar(value="/")
            e = tk.Entry(entry, textvariable=self.path_var)
            e.pack(side="left", fill="x", expand=True, padx=4)
            e.bind("<Return>", lambda ev: self.scan_path(self.path_var.get()))
            tk.Button(entry, text="Scan",
                      command=lambda: self.scan_path(self.path_var.get())).pack(side="left")

            self.protocol("WM_DELETE_WINDOW", self.close)
            self.bind("<Escape>", lambda e: self.close())
            self.reload()

        def close(self):
            unregister(self)
            self.destroy()

        def show_about(self):
            messagebox.showinfo("About xdiskusage.py", COPYRIGHT, parent=self)

        def reload(self):
            try:
                self.disks = get_disks()
            except DuParseError as e:
                messagebox.showerror("df failed", str(e), parent=self)
                return
            self.listbox.delete(0, "end")
            for d in self.disks:
                sum_ = d.used + d.avail
                pct = 100 if not sum_ else int(d.used * 100.0 / sum_ + 0.5)
                if not pct and d.used:
                    pct = 1
                self.listbox.insert(
                    "end", f"{formatk(d.total):>8}  {pct:3d}%  {d.mount}")

        def scan_selected(self):
            sel = self.listbox.curselection()
            if not sel:
                return
            d = self.disks[sel[0]]
            self.scan_path(d.mount, disk=d)

        def scan_path(self, path, disk=None):
            path = os.path.expanduser(path.strip())
            if not path:
                return
            try:
                open_display(path, self.all_files.get(), disk=disk)
            except DuParseError as e:
                messagebox.showerror("Error", str(e), parent=self)

    # ---- glue -----------------------------------------------------------
    def open_display(path, all_files, disk=None):
        """Open a display window for a directory/file/stdin path."""
        if path == "-" or path is None:
            lines = sys.stdin.read().splitlines()
            title = "stdin"
        elif os.path.isdir(path):
            if disk is None:
                disk = _disk_for_mount(path)
            lines = list(run_du(path, all_files))
            title = path
        elif os.path.isfile(path):
            with open(path, "r", errors="replace") as f:
                lines = f.read().splitlines()
            title = path
        else:
            raise DuParseError(f"{path}: no such file or directory")
        root_node = parse_du(lines, disk=disk)
        DisplayWindow(title, root_node)

    def _disk_for_mount(path):
        """If `path` is exactly a mountpoint, return its Disk so we can show
        free space and overhead (mirrors the lookup in OutputWindow::make)."""
        try:
            for d in get_disks():
                if d.mount == path:
                    return d
        except DuParseError:
            pass
        return None

    return {
        "app_root": app_root,
        "DisplayWindow": DisplayWindow,
        "DiskChooser": DiskChooser,
        "open_display": open_display,
        "open_windows": open_windows,
    }


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
USAGE = """\
xdiskusage.py - graphical display of "du" output

Usage:
  du -akx /path | xdiskusage.py        pipe du output in (recommended)
  xdiskusage.py DIR ...                run du on each directory and display
  xdiskusage.py FILE ...               treat each file as saved du output
  xdiskusage.py -                      read du output from stdin
  xdiskusage.py                        browse disks found by df

Options:
  -a        pass -a to du (measure every file, not just folders)
  -h        show this help
"""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    all_files = False
    targets = []
    for arg in argv:
        if arg in ("-h", "--help"):
            print(USAGE)
            return 0
        if arg == "-a":
            all_files = True
        elif arg == "-":
            targets.append("-")
        elif arg.startswith("-") and len(arg) > 1:
            sys.stderr.write(f"unknown option: {arg}\n\n{USAGE}")
            return 1
        else:
            targets.append(arg)

    try:
        gui = _build_gui()
    except Exception as e:  # noqa: BLE001 - most likely tkinter missing
        sys.stderr.write(
            f"Could not start the GUI ({e}).\n"
            "This program needs tkinter. With uv it is built in; otherwise "
            "install your platform's python3-tk package.\n")
        return 1

    open_display = gui["open_display"]
    DiskChooser = gui["DiskChooser"]
    app_root = gui["app_root"]
    from tkinter import messagebox

    if not targets:
        if not sys.stdin.isatty():
            # piped du output: the priority use case
            try:
                open_display("-", all_files)
            except DuParseError as e:
                sys.stderr.write(f"{e}\n")
                return 1
        else:
            DiskChooser()
    else:
        opened = 0
        for t in targets:
            try:
                open_display(t, all_files)
                opened += 1
            except DuParseError as e:
                sys.stderr.write(f"{t}: {e}\n")
        if not opened:
            return 1

    if gui["open_windows"]:
        app_root.mainloop()
    app_root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())
