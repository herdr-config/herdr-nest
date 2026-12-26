#!/usr/bin/env python3
"""Nest arbitrary Herdr workspaces under each other.

Herdr draws a workspace as a tree child when its saved worktree membership says
it is a linked worktree of another open workspace. The membership is only
checked when it is set, so each managed workspace gets a private "slot": a tiny
placeholder git checkout in this plugin's state directory. A parent's slot is a
repository and a child's slot is a linked worktree of it. The real workspace
folders are never read from or written to for grouping.

An open workspace is bound to its slot in place: a temporary first tab sitting
in the slot makes `worktree.open` recognise the workspace, then it is closed.
"""
import fcntl
import hashlib
import json
import os
import re
import secrets
import select
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

PLUGIN_ID = "herdr-config.nest"
TOKEN = "nest_branch"
SOCKET = os.environ.get("HERDR_SOCKET_PATH") or os.path.expanduser("~/.config/herdr/herdr.sock")
STATE = Path(
    os.environ.get("HERDR_PLUGIN_STATE_DIR")
    or os.path.expanduser(f"~/.local/state/herdr/plugins/{PLUGIN_ID}")
).resolve()
# Workspace ids are only unique within a session, and each session has its own socket.
SLOTS = STATE / hashlib.sha256(SOCKET.encode()).hexdigest()[:12]
VOID = SLOTS / ".void"
STALE_SECONDS = 24 * 3600


class NestError(Exception):
    """A problem worth showing to the user."""


# --- Herdr socket ---------------------------------------------------------

def rpc(method, **params):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(20)
        sock.connect(SOCKET)
        sock.sendall((json.dumps({"id": "nest", "method": method, "params": params}) + "\n").encode())
        with sock.makefile() as stream:
            reply = json.loads(stream.readline())
    if "error" in reply:
        raise NestError(f"{method}: {reply['error']['message']}")
    return reply["result"]


def workspaces():
    return rpc("workspace.list")["workspaces"]


# --- Tree model -----------------------------------------------------------

def slot_of(ws):
    """The workspace's slot path, or None if this plugin does not manage it."""
    path = (ws.get("worktree") or {}).get("checkout_path")
    return Path(path) if path and Path(path).parent == SLOTS else None


def is_foreign(ws):
    """True for members of a real git worktree group, which we must not touch."""
    return bool(ws.get("worktree")) and slot_of(ws) is None


def build_tree(items):
    """[(workspace, [children])] in the order Herdr's sidebar displays them."""
    groups = {}
    for ws in items:
        if ws.get("worktree"):
            groups.setdefault(ws["worktree"]["repo_key"], []).append(ws)
    tree, emitted = [], set()
    for ws in items:
        key = (ws.get("worktree") or {}).get("repo_key")
        members = groups.get(key, [])
        parents = [m for m in members if not m["worktree"]["is_linked_worktree"]]
        children = [m for m in members if m["worktree"]["is_linked_worktree"]]
        if not parents or not children:
            tree.append((ws, []))
        elif key not in emitted:
            emitted.add(key)
            tree.extend((p, []) for p in parents[:-1])
            tree.append((parents[-1], children))
    return tree


def locate(tree, ws_id):
    """(top-level index, is_child)"""
    for index, (parent, children) in enumerate(tree):
        if parent["workspace_id"] == ws_id:
            return index, False
        if any(c["workspace_id"] == ws_id for c in children):
            return index, True
    raise NestError("That workspace is no longer open.")


# --- Slots ----------------------------------------------------------------

def git(*args, cwd=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(
        ["git", "-c", "user.name=nest", "-c", "user.email=nest@localhost",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
    )
    if result.returncode:
        raise NestError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def new_slot(ws):
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", ws["label"]).strip("-.") or "workspace"
    return SLOTS / f"{name[:40]}-{secrets.token_hex(3)}"


def wipe(slot):
    if slot.parent != SLOTS:
        raise NestError(f"refusing to delete {slot}")
    shutil.rmtree(slot, ignore_errors=True)


def make_repo(slot):
    if (slot / ".git" / "HEAD").is_file():
        return
    wipe(slot)
    slot.mkdir(parents=True)
    git("init", "-q", "--template=", cwd=slot)
    git("commit", "-q", "--allow-empty", "-m", "nest placeholder", cwd=slot)


def make_linked(slot, repo):
    make_repo(repo)
    wipe(slot)
    git("worktree", "add", "-f", "-q", "--detach", str(slot), cwd=repo)


def fade(slot):
    """Leave a top-level workspace's slot mismatched with its membership, so
    Herdr drops the leftover membership at its next restart."""
    make_linked(slot, VOID)


def collect_garbage(items):
    used = {slot_of(ws) for ws in items}
    if not SLOTS.is_dir():
        return
    for slot in SLOTS.iterdir():
        if slot.is_dir() and slot != VOID and slot not in used:
            if time.time() - slot.stat().st_mtime > STALE_SECONDS:
                wipe(slot)


@contextmanager
def lock():
    SLOTS.mkdir(parents=True, exist_ok=True)
    with open(SLOTS / ".lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


# --- Membership changes (call with the lock held) -------------------------

def bind(ws, slot, repo):
    """Give `ws` the membership described by its slot."""
    before = {w["workspace_id"] for w in workspaces()}
    temp_tab = None
    try:
        if slot_of(ws) is None:
            temp_tab = rpc("tab.create", workspace_id=ws["workspace_id"], cwd=str(slot),
                           focus=False)["tab"]["tab_id"]
            rpc("tab.move", tab_id=temp_tab, insert_index=0)
        opened = rpc("worktree.open", cwd=str(repo), path=str(slot), focus=False)["workspace"]
    finally:
        if temp_tab:
            rpc("tab.close", tab_id=temp_tab)
    if opened["workspace_id"] != ws["workspace_id"]:
        # Herdr did not recognise the workspace and opened the placeholder itself.
        for extra in reversed(workspaces()):
            if extra["workspace_id"] not in before and slot_of(extra):
                rpc("workspace.close", workspace_id=extra["workspace_id"], close_group=True)
        raise NestError(f"Herdr could not attach '{ws['label']}'. Nothing was grouped.")
    ws["worktree"] = opened["worktree"]


def as_parent(ws):
    slot = slot_of(ws) or new_slot(ws)
    make_repo(slot)
    key = str(slot / ".git")
    current = ws.get("worktree") or {}
    if current.get("repo_key") != key or current.get("is_linked_worktree"):
        bind(ws, slot, slot)
    return slot


def attach(ws, parent):
    repo = as_parent(parent)
    slot = slot_of(ws) or new_slot(ws)
    make_linked(slot, repo)
    bind(ws, slot, repo)
    # Unnamed children are shown by branch name; pin the name they have now.
    rpc("workspace.rename", workspace_id=ws["workspace_id"], label=ws["label"])


def detach(ws):
    slot = slot_of(ws)
    wipe(slot)
    make_repo(slot)
    bind(ws, slot, slot)
    fade(slot)


def set_order(tree):
    wanted = [w["workspace_id"] for parent, children in tree for w in (parent, *children)]
    if wanted != [w["workspace_id"] for w in workspaces()]:
        rpc("workspace.move_block", workspace_ids=wanted)


def nest_under(ws_id, target_id):
    """Put a workspace, and any children it has, into the target's group."""
    with lock():
        tree = build_tree(workspaces())
        source, is_child = locate(tree, ws_id)
        target, _ = locate(tree, target_id)
        if source == target:
            raise NestError("It is already in that group.")
        old_parent, old_children = tree[source]
        parent, children = tree[target]
        if is_child:
            moving = [w for w in old_children if w["workspace_id"] == ws_id]
        else:
            moving = [old_parent, *old_children]
        for ws in (parent, *moving):
            if is_foreign(ws):
                raise NestError(f"'{ws['label']}' belongs to a real git worktree group.")
        # Children leave first so the old parent's repository can be replaced last.
        for ws in reversed(moving):
            attach(ws, parent)
        children.extend(moving)
        if is_child:
            old_children.remove(moving[0])
            if not old_children:
                fade(slot_of(old_parent))
        else:
            del tree[source]
        set_order(tree)
        collect_garbage(workspaces())
    refresh()


def unnest(ws_id):
    with lock():
        tree = build_tree(workspaces())
        index, is_child = locate(tree, ws_id)
        if not is_child:
            raise NestError("It is not nested.")
        parent, children = tree[index]
        ws = next(c for c in children if c["workspace_id"] == ws_id)
        if is_foreign(ws):
            raise NestError(f"'{ws['label']}' is a real git worktree.")
        detach(ws)
        children.remove(ws)
        if not children:
            fade(slot_of(parent))
        tree.insert(index + 1, (ws, []))
        set_order(tree)
    refresh()


def dissolve(ws_id):
    with lock():
        tree = build_tree(workspaces())
        index, _ = locate(tree, ws_id)
        parent, children = tree[index]
        if not children:
            raise NestError("It is not in a group.")
        if is_foreign(parent):
            raise NestError("That is a real git worktree group.")
        for ws in children:
            detach(ws)
        fade(slot_of(parent))
        tree[index:index + 1] = [(parent, []), *((c, []) for c in children)]
        set_order(tree)
    refresh()


def shift(ws_id, step):
    """Move a group among groups, or a child among its siblings."""
    with lock():
        tree = build_tree(workspaces())
        index, is_child = locate(tree, ws_id)
        row = tree[index][1] if is_child else tree
        at = next(i for i, w in enumerate(row)
                  if (w if is_child else w[0])["workspace_id"] == ws_id)
        if 0 <= at + step < len(row):
            row[at], row[at + step] = row[at + step], row[at]
            set_order(tree)


def toggle(ws_id):
    tree = build_tree(workspaces())
    index, is_child = locate(tree, ws_id)
    if is_child:
        unnest(ws_id)
    elif index == 0:
        raise NestError("There is no workspace above to nest under.")
    else:
        nest_under(ws_id, tree[index - 1][0]["workspace_id"])


# --- Branch line ----------------------------------------------------------

def folders():
    """workspace id -> folder of its first pane, ignoring placeholder tabs."""
    result = {}
    for pane in rpc("pane.list")["panes"]:
        cwd = pane.get("foreground_cwd") or pane.get("cwd")
        if cwd and not Path(cwd).is_relative_to(STATE):
            result.setdefault(pane["workspace_id"], cwd)
    return result


def branch_of(folder):
    try:
        return git("symbolic-ref", "--short", "-q", "HEAD", cwd=folder).strip()
    except (NestError, OSError, subprocess.TimeoutExpired):
        pass
    try:
        return "@" + git("rev-parse", "--short", "HEAD", cwd=folder).strip()
    except (NestError, OSError, subprocess.TimeoutExpired):
        return None


def refresh():
    items = workspaces()
    nested = {c["workspace_id"] for _, children in build_tree(items) for c in children if slot_of(c)}
    where = folders() if nested else {}
    for ws in items:
        ws_id = ws["workspace_id"]
        if ws_id in nested and ws_id not in where:
            continue
        branch = branch_of(where[ws_id]) if ws_id in nested else None
        if branch != ws.get("tokens", {}).get(TOKEN):
            rpc("workspace.report_metadata", workspace_id=ws_id, source=PLUGIN_ID,
                tokens={TOKEN: branch})


# --- Entry points ---------------------------------------------------------

def open_pane(entrypoint, env=None):
    rpc("plugin.pane.open", plugin_id=PLUGIN_ID, entrypoint=entrypoint, env=env or {})


def notify(message):
    """Small self-closing popup. Herdr toasts report success even when the
    client has them turned off, so they cannot be relied on here."""
    open_pane("notice", {"NEST_NOTICE": message})


def show_notice():
    print(f"\n  {os.environ.get('NEST_NOTICE', '')}", end="", flush=True)
    import termios
    import tty
    saved = termios.tcgetattr(0)
    try:
        tty.setcbreak(0)
        select.select([0], [], [], 3)
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, saved)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "refresh":
        refresh()
    elif command == "notice":
        show_notice()
    elif command == "open-manager":
        open_pane("manager")
    elif command == "toggle":
        try:
            focused = next((w["workspace_id"] for w in workspaces() if w["focused"]), None)
            toggle(os.environ.get("HERDR_WORKSPACE_ID") or focused)
        except (NestError, OSError, subprocess.TimeoutExpired) as error:
            notify(str(error))
            raise SystemExit(str(error))
    else:
        raise SystemExit("usage: nest.py toggle|open-manager|refresh|notice")


if __name__ == "__main__":
    main()
