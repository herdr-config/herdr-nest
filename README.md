# herdr-nest

Shows any workspace as a child of another in Herdr's sidebar, using the same
tree view as git worktrees. The folders do not need to be related or be git repos.

## Requirements

- Herdr 0.9.5 or newer. The plugin relies on how Herdr stores worktree
  membership, so a future Herdr release could break it.
- Python 3.9 or newer as `python3` (standard library only).
- git, even if none of your folders are git repos.
- Linux or macOS. Only tested on Linux so far.

## Install

```bash
herdr plugin install herdr-config/herdr-nest
```

Add key bindings to `~/.config/herdr/config.toml` (any free keys work):

```toml
[[keys.command]]
key = "prefix+#"
type = "plugin_action"
command = "herdr-config.nest.toggle"
description = "nest / un-nest workspace"

[[keys.command]]
key = "prefix+m"
type = "plugin_action"
command = "herdr-config.nest.manage"
description = "manage nested workspaces"
```

To show the git branch of nested workspaces, add `"$nest_branch"` to your
sidebar rows. With Herdr's default layout that is:

```toml
[ui.sidebar.spaces]
rows = [["state_icon", "workspace"], ["branch", "git_status", "$nest_branch"]]
```

Then apply it:

```bash
herdr config check && herdr server reload-config
```

## Usage

```
 · api               ▾
   main
   ├─ · web
   │    feature/login
   └─ · notes
```

- `prefix+#`: nest the current workspace under the one above it, or un-nest it.
  On a parent, it and its children join the group above.
- `prefix+m`: manager popup (`#` nest, `n` pick a parent, `r` rename,
  `d` dissolve, `J`/`K` move, enter to open).

Nested rows show their git branch through the `$nest_branch` sidebar token.

## How it works

Herdr nests workspaces by saved worktree membership. The plugin gives each
workspace a tiny placeholder git checkout under
`~/.local/state/herdr/plugins/herdr-config.nest/` and has Herdr record that. Your own
folders are never modified.

## Limits

- Nesting pins the workspace's current name as a custom name.
- One nesting level (Herdr's sidebar limit).
- Closing a parent closes its whole group, as with worktrees.
- "New worktree" on a nested workspace or its parent acts on the placeholder,
  not your repo. After un-nesting, it works again once Herdr's server restarts.
- "Delete worktree checkout" on a nested child closes the workspace and deletes
  only the placeholder.
- Members of real git worktree groups cannot be nested.
- The branch line updates on focus or agent status changes, not instantly.
