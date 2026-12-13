# htpc-sync

`htpc-sync` mirrors one local folder to a remote folder over SSH by presence
and, for regular files, by size. It scans both sides, prints a **remote-only**
list and a **Needs copy** list, then lets you delete selected remote-only items
and copy selected missing or size-different items with `rsync` progress.
Nothing changes without an explicit selection.

Same-named files count as synced when their sizes match, even when their
content differs. Folders are first-class entries: selecting one operates on its
whole tree. Paths with spaces or non-ASCII names are supported on both sides.

## Requirements

- Python 3.9+
- OpenSSH client on the local machine
- `rsync` on the local and remote machines (rsync 3.0+ for `--protect-args`;
  `--8-bit-output` keeps Unicode names intact)
- POSIX `sh` on the remote

Authentication uses your ssh key or ssh-agent. ssh itself prompts for a
password when needed; the password is never passed on the command line.

## Install

```bash
pipx install .
# or, for development:
python -m pip install -e '.[dev]'
```

Run it as `htpc-sync` or `python -m htpc_sync`.

## Usage

```
htpc-sync [options] USER@HOST:/REMOTE/PATH LOCAL_PATH
```

`USER@` is optional. The remote path must be absolute or start with `~/` (or
be exactly `~`). The local path must be an existing directory. IPv6 hosts can
be written in brackets, for example `user@[::1]:/srv/media`.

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

```bash
htpc-sync user@htpc:/srv/media /mnt/media
htpc-sync -p 2222 -i ~/.ssh/htpc user@htpc:~/media /mnt/media
htpc-sync -n user@htpc:/srv/media /mnt/media
htpc-sync --exclude .git --exclude private/tmp \
  user@htpc:/srv/media /mnt/media
```

## A session

1. `htpc-sync` scans with a dry-run `rsync` and prints the two numbered lists.
   Type conflicts (a file on one side, a directory on the other) are detected
   with a small read-only `ssh` probe where rsync cannot reveal them, and are
   skipped with a warning together with everything inside them.
2. For **Needs copy**, the **Needs copy** list is shown and the prompt
   `Select items to copy to <target>:<path>` takes numbers such as `1, 3 7` or
   `all`, or a blank line to skip. Each line shows why it is there: `missing,
   4.2 GiB` or `local 4.2 GiB, remote 1.2 GiB (resumable)`. Folders and files
   are copied with progress; empty directories are created and a file inside a
   missing folder creates its parents.
3. For **remote-only**, the **Remote-only** list is shown and the prompt
   `Select remote-only numbers to delete from <target>:<path>` takes numbers
   such as `1, 3 7` or `all`, or a blank line to skip. Folders are deleted
   recursively. You must type `yes` unless `-y` is given.
4. After an operation the tool rescans and shows the new state. `q` quits at
   any prompt. `-n` prints the commands without running them; if the remote
   root is missing, it prints the `mkdir -p` command instead of creating it.

## Sizes and interrupted copies

A same-named regular file whose local and remote sizes differ appears in the
Needs copy list with both sizes. A remote file that is shorter is almost always
an aborted copy and is marked `(resumable)`. A remote file that is larger is
marked `(remote larger; copy replaces it)` and is only replaced when you select
it.

Copies run with `--partial`, so an interrupted transfer keeps the partial file
at the destination path. The next scan sees it as a size mismatch, and the next
copy resumes from it using rsync's delta algorithm. Directories, symlinks, and
hardlinks are not size-compared. Same-size files with different content are
still treated as synced; use rsync directly if you need checksum comparison.

## Exclusions

`--exclude PATH` hides a folder from scanning, comparison, copying, and
deleting. Each value is a literal folder path relative to each root, and the
same list applies to both sides.

```bash
# hides <root>/cache but keeps <root>/sub/cache
htpc-sync --exclude cache htpc:/srv /mnt

# hides <root>/sub/cache
htpc-sync --exclude sub/cache htpc:/srv /mnt
```

Matching is anchored to each root. Leading `./` and trailing `/` are ignored.
Glob characters in a path are matched literally. Excluded folders never appear
in either list, even when they exist on only one side.

Copying a selected parent never copies an excluded child. Deleting a selected
folder that contains an excluded folder is refused: select that folder's other
children individually instead, so the excluded folder is never touched.

## Safety notes

- The scan, the type probe, and the size probe are read-only: they never write
  to either side.
- Copy runs with `--partial`, so an interrupted transfer keeps a partial file at
  the destination path. The size comparison reports it as a mismatch, so it
  cannot be mistaken for synced, and the next copy resumes it.
- The remote root `/` is refused, as is any root that normalizes to it
  (`//`, `/.`, `/..`). Relative paths that escape the root are rejected.
  Commands are argument lists; remote paths are shell-quoted and rsync and
  mkdir receive `--` guards.
- SSH connection multiplexing requests a password at most once per run. The
  control socket lives in a private temporary directory and is removed on
  exit, including after Ctrl-C.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | success, including an in-sync tree or a skipped prompt |
| `1` | fatal error (bad root, auth/ssh failure, scan failure) |
| `2` | usage error, including an invalid `--exclude` |
| `130` | interrupted with Ctrl-C |

## Development

```bash
python -m pip install -e '.[dev]'
python -m pytest -v
```

Tests use temporary directories and a fake command runner; the integration
tests also run real `rsync` locally when it is installed. No network is used.

## Manual smoke test

Use scratch folders on a host you can reach:

```bash
ssh me@htpc 'mkdir -p ~/htpc-sync-smoke/remote'
mkdir -p ~/htpc-sync-smoke/local
printf x > ~/htpc-sync-smoke/local/local-only.txt
mkdir -p ~/htpc-sync-smoke/local/folder/sub
printf x > ~/htpc-sync-smoke/local/folder/sub/file.txt
ssh me@htpc 'printf x > ~/htpc-sync-smoke/remote/remote-only.txt'
ssh me@htpc 'mkdir -p ~/htpc-sync-smoke/remote/old && printf x > ~/htpc-sync-smoke/remote/old/file.txt'

# 1. Dry run: verify both lists and the planned commands.
htpc-sync -n me@htpc:~/htpc-sync-smoke/remote ~/htpc-sync-smoke/local

# 2. Excluded folder: create it on only one side; it must not be listed.
mkdir -p ~/htpc-sync-smoke/local/cache
htpc-sync -n --exclude cache me@htpc:~/htpc-sync-smoke/remote ~/htpc-sync-smoke/local

# 3. Real run in the scratch folder: delete remote-only, copy local-only.
htpc-sync me@htpc:~/htpc-sync-smoke/remote ~/htpc-sync-smoke/local

# 3b. Size mismatch and resume: make the remote copy shorter, then copy it.
printf 'abcdefghij' > ~/htpc-sync-smoke/local/resume.bin
ssh me@htpc 'printf abc > ~/htpc-sync-smoke/remote/resume.bin'
htpc-sync -n me@htpc:~/htpc-sync-smoke/remote ~/htpc-sync-smoke/local
# Select resume.bin when prompted; a rerun should report it in sync.

# 4. Confirm, then rerun: it should print "In sync."
htpc-sync -n me@htpc:~/htpc-sync-smoke/remote ~/htpc-sync-smoke/local

# 5. Cleanup.
ssh me@htpc 'rm -rf ~/htpc-sync-smoke'
rm -rf ~/htpc-sync-smoke
```
