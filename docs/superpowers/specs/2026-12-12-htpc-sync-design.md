# htpc-sync — manual presence-based folder sync over SSH

- Date: 2026-12-12
- Status: design and spec approved
- Target use: keeping a media/HTPC folder in sync, where files are effectively immutable and only presence matters

## 1. Purpose

A small CLI utility for manually mirroring one local directory to a remote machine over SSH. It lists presence differences in both directions, then lets the user delete selected remote-only items and copy selected local-only items with transfer progress. Nothing changes without an explicit selection.

## 2. Goals

- Connect over SSH using a key or ssh-agent, with a password prompt fallback; credentials are supplied on the command line (user, host, port, key).
- Compare one local directory and one remote directory by relative-path presence.
- Display two numbered lists: **remote-only** and **local-only**, including both files and directories.
- Delete selected remote-only files/folders, recursively for folders, from the remote.
- Copy selected local-only files/folders, recursively for folders, to the remote, showing rsync's transfer progress.
- Support a shared list of excluded folders, relative to each root; excluded folders are never scanned, compared, copied, or deleted.
- Keep every operation explicit, validated, and confined to the two roots.

## 3. Non-goals

- Content, size, mtime, or hash comparison. A same-named path is considered synced even if its content differs.
- Type-conflict resolution. A path that is a file on one side and a directory on the other counts as present on both sides and is skipped (see §7.3).
- Glob/pattern excludes, exclude files, or separate per-side exclude lists. Only a shared list of literal relative folder paths is supported.
- Bi-directional merge, automatic sync, or conflict resolution.
- Resumable/partial transfers, bandwidth limits, or compression tuning.
- Windows remotes, sudo/root operations, or concurrent runs of the tool.
- Non-interactive/scripting mode. Only `--dry-run` and `--yes` exist.

## 4. Resolved decisions

- Language/runtime: Python 3.9+, standard library only.
- Transport: the local OpenSSH client plus `rsync` on both ends. No paramiko, no sshpass.
- Authentication: ssh key or ssh-agent; ssh itself prompts for a password when needed. No password is ever passed on the command line.
- SSH connection multiplexing via `ControlMaster=auto`, so a password is requested at most once per run.
- Comparison: presence-only, by relative path.
- Directories are first-class entries and are operated on recursively.
- Excluded folders: one shared list of literal relative folder paths, applied to both sides and anchored to each root.
- Interaction: scan → delete prompt → copy prompt → rescan.
- Deletion requires typing `yes` unless `-y` is given.
- `-n/--dry-run` prints planned operations without executing them.

## 5. CLI

```
htpc-sync [options] USER@HOST:/REMOTE/PATH LOCAL_PATH
```

`USER@` is optional; without it, ssh uses its own default. The remote path must be absolute or start with `~/` (or be exactly `~`); `~` is resolved to the remote `$HOME` at startup. Other relative remote paths are rejected to avoid ambiguity with the remote working directory. The local path must be a directory; it may be relative and is resolved to an absolute path.

Options:

| Option | Meaning |
| --- | --- |
| `-p, --port N` | remote SSH port |
| `-i, --identity PATH` | SSH identity file |
| `-n, --dry-run` | show selections and planned commands, execute nothing |
| `-y, --yes` | skip the delete confirmation |
| `--rsync-path PATH` | remote rsync binary |
| `--no-multiplex` | do not use the SSH control socket |
| `--exclude PATH` | exclude a folder (repeatable; relative to each root) |
| `-h, --help` | usage |
| `--version` | version |

Examples:

```
htpc-sync vadim@htpc:/srv/media /mnt/media
htpc-sync -p 2222 -i ~/.ssh/htpc vadim@htpc:~/media /mnt/media
htpc-sync -n vadim@htpc:/srv/media /mnt/media
htpc-sync --exclude .git --exclude private/tmp vadim@htpc:/srv/media /mnt/media
```

Host-spec parsing: after an optional `user@`, if the host starts with `[`, the host/path separator is `]:`; otherwise it is the first `:`. The host must be non-empty and the path non-empty. This supports `[::1]:/path` and `user@[::1]:/path`. An IPv6 host is emitted with brackets in rsync's `HOST:PATH` destination (`[::1]:/path`) while ssh receives the bare address.

`--exclude` may be repeated. Each value is a literal folder path relative to each root; a leading `./` and a trailing `/` are ignored, and absolute paths, `..`, empty values, NUL, and newline are rejected. Matching is anchored: `--exclude cache` hides `<root>/cache` but not `<root>/sub/cache`; use `--exclude sub/cache` for the latter. The same list applies to the local and remote sides. Glob characters in a path are matched literally.

## 6. Session flow

1. Parse and validate arguments, including `--exclude` values; resolve the local root; verify `ssh` and `rsync` are on `PATH`.
2. Establish the multiplexed SSH connection (the first command may prompt for a password).
3. Resolve the remote spec. For `~` / `~/...`, query the remote `$HOME` once and substitute it; require the result to be absolute. Canonicalize the root with `posixpath.normpath` and refuse any root that normalizes to `/`.
4. Verify the remote root exists (`ssh … test -d`, without a `--`; `test` does not accept one). If it is missing, offer to create it with `mkdir -p`, requiring confirmation; abort if declined. In dry-run, print the `mkdir -p` command and exit 0 without creating anything.
5. Scan both trees (§7).
6. Print the active exclusions (if any), the two numbered lists, and any type-conflict warnings (§7.3). Empty lists are shown as such.
7. If both lists are empty: print `In sync.` and exit 0.
8. If the remote-only list is non-empty, delete phase: prompt for remote-only numbers; validate; refuse a selection whose folder contains an excluded path (§8.2); show the resolved paths; require `yes`; delete. In dry-run, print the planned command instead.
9. If the local-only list is non-empty, reprint it (unchanged by remote deletions) and prompt for copy numbers; validate; show the resolved paths; copy with progress and the same exclusions. In dry-run, print the planned command instead.
10. If an operation was attempted: rescan and go to step 6. If both prompts were skipped: exit 0.
11. `q`/`quit` at a prompt exits 0. `Ctrl-C` exits 130 without a traceback; the control socket is closed.
12. In dry-run, after printing the planned commands, exit 0 instead of rescanning.

A scan failure is fatal (exit 1). A failed delete or copy is reported, and the round continues to the rescan so the next screen shows the actual state.

## 7. Enumeration

### 7.1 Scan command

```
rsync -an --delete --out-format='%i %n' --protect-args --8-bit-output \
  --exclude=<rule> … -e "ssh <options>" -- LOCAL/ HOST:REMOTE/
```

- `-a` archive mode, `-n` dry run.
- `--delete` makes rsync report remote items that are absent locally. It is present only so the dry-run emits `*deleting` lines; the scan is always run with `-n` (`-an` includes it) and never modifies either tree. Real deletion happens only in §8.2, after selection and confirmation.
- `--out-format='%i %n'` yields the itemized change code and the path.
- `--protect-args` avoids remote-shell interpretation of paths. It requires rsync 3.0+.
- `--8-bit-output` keeps non-ASCII filename bytes raw. With `LC_ALL=C`, rsync otherwise escapes high-bit bytes (`café` becomes `caf\#303\#251`), which would make copy and delete target nonexistent paths.
- Each normalized exclude becomes one anchored rule `/<path>`; the same rules are passed to rsync, which applies them to both the sending and receiving sides. Because `--delete` does not delete excluded items by default, excluded folders are absent from both lists and are protected from deletion.
- Glob metacharacters (`\`, `*`, `?`, `[`) in an exclude path are backslash-escaped, so the path is matched literally. The leading `/` anchors it to each root.
- Deletion lines are matched by their `*deleting` prefix; their paths are taken verbatim and the parser is validated against real rsync output, including names with spaces.
- The same ssh options (port, identity, control socket) are used for every ssh/rsync command.
- Subprocess output is captured as bytes, split on newlines, and decoded as UTF-8 with `surrogateescape` so unusual filenames round-trip. `LC_ALL=C` is set for the subprocess together with `--8-bit-output`; sorting uses `os.fsencode` for deterministic order.

### 7.2 Classification

- A line starting with `*deleting` is a **remote-only** entry.
- Otherwise the first field is the itemize code. An entry is **local-only** when the code is 11 characters and its last nine characters are all `+` (e.g. `>f+++++++++`, `cd+++++++++`, `cL+++++++++`).
- All other itemized lines (modified content, attribute changes) are ignored. Known rsync summary lines (`sent …`, `total size is …`, `Number of …`) are ignored too. Any other unrecognized line aborts the round with an error that names the offending lines; the parser never guesses.
- A path ending in `/` denotes a directory; the slash is stripped for storage and display appends it back.
- As a fallback, a path is also treated as a directory if another entry in the same list starts with `path + "/"` (it is an ancestor). This covers deletion lines whose type marker is unavailable.
- The root entries `.` and the empty path are never listed.

### 7.3 Type-conflict handling

A file-vs-directory conflict is a path that is a file on one side and a directory on the other. Rsync does not reliably list such a path in both lists: converting a remote file into a local directory reports only the local directory and its children, and converting a remote directory into a local file reports only the deletions. Detection therefore uses two signals:

1. A path that appears in both lists (after ancestor fallback) with different kinds.
2. For every local-only entry whose parent is not itself local-only (a creation root), one batched, read-only `ssh` probe reports whether the remote counterpart exists and whether it is a directory or a file. A different kind is a conflict. Limiting the probe to creation roots keeps it small and is sufficient: descendants of a path that is missing remotely cannot exist, and descendants of a conflicting path are dropped with it.

A conflicting path, and every path beneath it, is removed from both lists and reported once:

```
Warning: skipping type conflict at 'x' (file vs directory); resolve it manually.
```

This keeps the two lists disjoint and guarantees that no operation depends on a conflicting parent. The remaining entries are sorted and numbered.

## 8. Operations

### 8.1 Selection input

Prompts accept decimal indices separated by commas and/or spaces. Also accepted: `all` (every entry), blank (skip), and `q`/`quit` (exit). An invalid token or an out-of-range index re-prompts without executing anything. Duplicates collapse.

Selections are mapped to entries from the current lists, then pruned: an entry is dropped when another selected entry is its ancestor directory. This applies separately to the delete and copy selections, so selecting a folder supersedes its listed children.

### 8.2 Deleting remote-only items

- Validation per path: non-empty, not `.`, not absolute, no `..` component, no NUL or newline; the path joined to the remote root must stay under that root and must not equal it. The remote root `/` is refused at startup.
- The absolute remote path is `normalize(remote_root) + '/' + rel`. The remote root is canonicalized with `posixpath.normpath` after `~` expansion; any root that normalizes to `/` (including `//`, `/.`, and `/..`) is refused, so the root never degenerates to an empty string or the filesystem root.
- Reject the whole selection, without deleting anything, when a selected folder is an ancestor of an excluded path (`excluded.startswith(selected + "/")`). Show which exclusion blocks it and re-prompt; the user can select that folder's individual listed children instead. Excluded items themselves never appear in the list, so they cannot be selected directly.
- Display the resolved paths and count; folders are marked `(recursive)`. Require typing `yes` unless `-y`.
- Execute with:
  `ssh <options> -- HOST rm -rf -- <shell-quoted absolute path>…`
  Each path is quoted with `shlex.quote`; `--` prevents option injection. Paths are chunked into batches of at most 200 per ssh invocation.
- On non-zero exit, print stderr and note that a partial deletion may have occurred; the copy phase and the rescan still proceed.
- Dry-run prints the ssh command(s) and executes nothing.

### 8.3 Copying local-only items

- The same validation and pruning apply to the local-side relative paths.
- Display the resolved paths and count, then run with the local root as the working directory:
  `rsync -a --progress --human-readable --relative --protect-args --exclude=<rule> … -e "ssh <options>" -- ./p1 ./p2 HOST:REMOTE/`
- `./` anchors `--relative`, so `./dir/file` lands at `REMOTE/dir/file`. Directories recurse, including empty ones. Selecting only a file creates its implied parent directories.
- The same `--exclude` rules are passed to every copy batch, so copying a local-only folder never copies an excluded subfolder inside it.
- Paths are chunked into batches (argv limits); each batch shows its own progress.
- No `--partial`: an interrupted transfer leaves no truncated destination file that the next scan could mistake for synced.
- On failure, print rsync's error; the item remains absent remotely and reappears on the next scan.
- Dry-run prints the rsync command(s) and executes nothing.

## 9. Architecture

Small package installed as a console script (`pipx install .` or `python -m htpc_sync`).

```
htpc_sync/
  __init__.py
  __main__.py      # python -m htpc_sync
  cli.py           # argparse, session loop, prompts
  model.py         # HostSpec, Entry, Differences
  remote.py        # ssh/rsync argv building, ControlMaster, remote root
  scan.py          # scan execution + pure parse_itemized()
  excludes.py      # normalize exclusions, build rsync rules, ancestry check
  selection.py     # selection parsing, mapping, nested pruning
  operations.py    # delete/copy command construction and execution
  validation.py    # relative-path safety, host-spec parsing
tests/
pyproject.toml
README.md
```

Key types:

- `HostSpec(host, user, remote_path)` — port and identity are CLI-level options.
- `Entry(path: str, kind: Literal["file", "dir"])`.
- `Differences(remote_only: list[Entry], local_only: list[Entry], conflicts: list[str])`.

`excludes.py` normalizes the shared list into anchored rsync rules, escapes pattern metacharacters, and answers whether a path contains an excluded descendant (used by delete validation).

`remote.py` exposes a `CommandRunner` protocol (`run(argv, cwd=None, capture=True, env=None)`), so command construction, quoting, and chunking are unit-testable without a network. `capture=False` streams the child's output to the console for rsync progress. The real implementation uses `subprocess` with argument lists and no shell. `scan.parse_itemized(lines)` is a pure function; `scan.scan(...)` handles the subprocess and decoding around it, and `scan.detect_type_conflicts(...)` applies the remote type probe of §7.3. `cli.py` stays thin and owns only the user interaction.

SSH options are assembled once:

```
ssh -p <port> -i <identity>
    -o ControlMaster=auto
    -o ControlPath=<private temp dir>/control
    -o ControlPersist=300
```

The control socket lives in a `0700` temp directory created per run. `--no-multiplex` omits the three `-o` options. On exit, `ssh -O exit` closes the master (errors ignored), and the temp directory is removed. The rsync `-e` value is built with shell-style quoting (`shlex.join`) because rsync splits it into words with quote support.

## 10. Error handling

| Situation | Behavior |
| --- | --- |
| Missing or non-directory local root, `ssh`/`rsync` absent | clear message, exit 1 |
| SSH/auth/connection failure | ssh's own error, exit 1 |
| Remote root missing | offer `mkdir -p` with confirmation; abort if declined |
| Remote root `/` | refuse, exit 1 |
| Invalid `--exclude` (absolute, `..`, empty) | usage error, exit 2 |
| Delete selection contains an excluded descendant | refuse the selection, show the blocking exclusion, re-prompt; nothing deleted |
| Remote rsync missing | detect the failure and explain that rsync is required on both ends, exit 1 |
| Unexpected scan output | abort the round and report the offending lines; never guess |
| Delete/copy failure | print stderr, continue to the rescan so reality is shown |
| `Ctrl-C` | close the control socket, exit 130 |
| No differences | print `In sync.`, exit 0 |
| Both prompts skipped | exit 0 without a rescan |
| Console `BrokenPipeError` | exit quietly |

## 11. Testing

Unit tests (pytest):

- `parse_itemized`: new file, new directory, new symlink, file deletion, directory deletion, attribute-only and modified lines ignored, known summary lines ignored, unknown lines rejected, root `.` ignored, trailing-slash normalization, spaces and Unicode, type-conflict dedupe plus descendant removal.
- Type-conflict detection: a remote kind that differs from the local kind removes the path and its descendants, creation-root probing, and missing/same-kind paths left alone.
- Selection parsing: blank, `all`, commas/spaces, `q`, duplicates, invalid token, out-of-range index.
- Nested pruning: parent+child, siblings, folder selection; separate delete/copy selections.
- Path validation: rejects `..`, absolute paths, `.`, empty, NUL, newline; accepts spaces and Unicode; rejects the root and any root that normalizes to it.
- Exclude paths: normalize `./` and trailing `/`; reject absolute, `..`, empty, NUL, newline; dedupe and drop nested duplicates; escape rsync metacharacters; detect a selected path that is an ancestor of an exclusion.
- Host-spec parsing: `user@host:/abs`, `host:/abs`, `[::1]:/path`, `user@[::1]:/path`, `user@host:~/x`, `user@host:~`; rejects a missing colon, empty host, or relative path; rsync destinations bracket IPv6 hosts.
- Command construction with a fake runner: ssh options, control path, quoting, batching, `--` guards, dry-run formatting, copy working directory, `--relative` source prefix, IPv6 rsync destinations, the remote type probe, and the invariant that the scan argv always contains both `-n` and `--delete` (and `--8-bit-output`).

Integration tests (no network, skipped when `rsync` is missing):

- Real `rsync` itemization against temporary source/destination trees, feeding actual output into `parse_itemized`.
- Full scan logic against a second local directory (no ssh): files, empty directories, nested trees, spaces/Unicode under `LC_ALL=C` (including a real copy), same-named content differences ignored, and both directions of a real file-vs-directory conflict skipped.
- Copy via real `rsync` into a temporary destination: selected folder tree intact including empty dirs; file-only selection creates parents.
- Exclusions: an excluded folder is absent from both lists even when present on only one side; a sibling with the same name elsewhere is still compared; `--delete` does not list or remove excluded remote folders; copying a parent folder skips an excluded subfolder; deleting a parent that contains an excluded folder is refused while a sibling deletes normally.
- Delete via a local `rm -rf` stand-in rooted at a temporary directory: recursive folder removal, nested pruning, and validation refusing escapes.

Manual smoke test against a real host is documented in the README.

## 12. Dependencies

Runtime: Python 3.9+, OpenSSH client locally, `rsync` locally and remotely, POSIX `sh` on the remote. Dev: pytest.

## 13. Limitations

- Filenames containing newlines are not supported by the line-oriented scan.
- Type conflicts are skipped, not resolved.
- Symlinks are transferred as symlinks, not followed; a dangling link stays dangling.
- No content comparison, so two same-named files with different content are considered synced.
- Excludes are literal folder paths shared by both sides; globs, per-side lists, and exclude files are not supported.
- A recursive delete of a folder that contains an excluded folder is refused; select the folder's other children individually (the excluded folder, and therefore its parent, remain remotely).
- The tool trusts the remote ssh/rsync environment; ssh host-key prompts and ssh config behave normally.
- The user must not modify the trees concurrently while an operation runs.

## 14. Future (not in this plan)

- Glob patterns, per-side exclude lists, and exclude files.
- Optional content/size checking.
- Non-interactive flags for scripting.
- Delete preview with total size and item count per folder.
- Parallel transfers and compression options.

## 15. Acceptance criteria

- A fixture tree with remote-only and local-only files and folders produces correct, disjoint numbered lists; folders display with `/`.
- Selecting a remote-only folder number deletes the folder and all its contents after `yes`; `-n` only prints the command.
- Selecting a local-only folder number copies the folder and all its contents with visible progress; empty directories are created.
- Selecting a file inside a missing folder copies the file and creates its parents.
- A same-named file with different content is not listed.
- A file-vs-directory conflict is not listed, its descendants are not listed, and a warning is printed.
- An excluded folder is absent from both lists even if it exists on only one side; copying a parent folder skips an excluded subfolder; deleting a parent that contains an excluded folder is refused; deleting a sibling works.
- Invalid selections or inputs never execute anything.
- `Ctrl-C` exits without a traceback and cleans up the control socket.
- All unit and integration tests pass.
