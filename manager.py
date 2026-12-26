#!/usr/bin/env python3
"""Popup for arranging nested workspaces."""
import curses
import os
import subprocess

import nest

HELP = "⏎ open  # nest  n under…  r rename  d dissolve  J/K move  q quit"
HELP_PICK = "j/k choose the parent  ⏎ confirm  esc cancel"
DOTS = {"working": 3, "blocked": 1, "done": 4, "idle": 2}


def rows():
    """[(workspace, tree prefix, folder)]"""
    where = nest.folders()
    result = []
    for parent, children in nest.build_tree(nest.workspaces()):
        result.append((parent, ""))
        for i, child in enumerate(children):
            result.append((child, "  └─ " if i == len(children) - 1 else "  ├─ "))
    home = os.path.expanduser("~")
    out = []
    for ws, prefix in result:
        folder = where.get(ws["workspace_id"], "")
        if folder == home or folder.startswith(home + "/"):
            folder = "~" + folder[len(home):]
        out.append((ws, prefix, folder))
    return out


def put(win, y, x, text, attr=0):
    height, width = win.getmaxyx()
    if 0 <= y < height and x < width - 1:
        win.addnstr(y, x, text, width - 1 - x, attr)


def prompt(win, label, value):
    """One-line editor; returns None on escape."""
    curses.curs_set(1)
    try:
        while True:
            y = win.getmaxyx()[0] - 1
            win.move(y, 0)
            win.clrtoeol()
            put(win, y, 1, f"{label}{value}")
            key = win.get_wch()
            if key in ("\n", "\r", curses.KEY_ENTER):
                return value.strip()
            if key == "\x1b":
                return None
            if key in ("\x7f", "\b", curses.KEY_BACKSPACE):
                value = value[:-1]
            elif key == "\x15":
                value = ""
            elif isinstance(key, str) and key.isprintable():
                value += key
    finally:
        curses.curs_set(0)


def run(win):
    curses.curs_set(0)
    curses.use_default_colors()
    for number, color in enumerate(
            (curses.COLOR_RED, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_CYAN), 1):
        curses.init_pair(number, color, -1)
    win.timeout(2000)
    selected = next((w["workspace_id"] for w in nest.workspaces() if w["focused"]), None)
    moving, message, top = None, "", 0

    while True:
        items = rows()
        if not items:
            return
        ids = [ws["workspace_id"] for ws, _, _ in items]
        at = ids.index(selected) if selected in ids else 0
        selected = ids[at]
        if moving not in ids:
            moving = None

        win.erase()
        height, width = win.getmaxyx()
        visible = max(1, height - 3)
        top = min(max(top, at - visible + 1), at)
        name_width = min(max(len(p + ws["label"]) for ws, p, _ in items) + 4, max(12, width // 2))
        for y, (ws, prefix, folder) in enumerate(items[top:top + visible]):
            mark = curses.A_REVERSE if ws["workspace_id"] == selected else 0
            if ws["workspace_id"] == moving:
                mark |= curses.A_BOLD | curses.A_UNDERLINE
            put(win, y, 1, prefix, curses.A_DIM)
            dot = DOTS.get(ws["agent_status"])
            put(win, y, 1 + len(prefix), "●" if dot else "·",
                curses.color_pair(dot) if dot else curses.A_DIM)
            put(win, y, 3 + len(prefix), ws["label"][:max(1, name_width - len(prefix) - 3)], mark)
            branch = ws.get("tokens", {}).get(nest.TOKEN)
            put(win, y, 2 + name_width, (f"{branch}  " if branch else "") + folder, curses.A_DIM)
        put(win, height - 2, 1, message, curses.color_pair(3))
        put(win, height - 1, 1, HELP_PICK if moving else HELP, curses.A_DIM)
        win.refresh()

        try:
            key = win.get_wch()
        except curses.error:
            continue  # periodic refresh
        message = ""
        if key in ("j", curses.KEY_DOWN):
            selected = ids[min(at + 1, len(ids) - 1)]
        elif key in ("k", curses.KEY_UP):
            selected = ids[max(at - 1, 0)]
        elif key == "\x1b" and moving:
            selected, moving = moving, None
        elif key in ("q", "\x1b"):
            return
        else:
            try:
                if key in ("\n", "\r", curses.KEY_ENTER):
                    if not moving:
                        nest.rpc("workspace.focus", workspace_id=selected)
                        return
                    source, moving = moving, None
                    target, selected = selected, source
                    nest.nest_under(source, target)
                elif moving:
                    pass
                elif key == "#":
                    nest.toggle(selected)
                elif key == "n":
                    moving = selected
                elif key == "d":
                    nest.dissolve(selected)
                elif key in ("J", "K"):
                    nest.shift(selected, 1 if key == "J" else -1)
                elif key == "r":
                    win.timeout(-1)
                    name = prompt(win, "Name: ", items[at][0]["label"])
                    win.timeout(2000)
                    if name:
                        nest.rpc("workspace.rename", workspace_id=selected, label=name)
            except (nest.NestError, OSError, subprocess.TimeoutExpired) as error:
                message = str(error)


if __name__ == "__main__":
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(run)
