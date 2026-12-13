# htpc-sync — file-size comparison and resumable copies

- Date: 2026-12-13
- Status: design approved, spec awaiting review
- Target use: the same media/HTPC mirror as the 2026-12-12 design, where large
  files are copied over a link that can drop and a copy may be interrupted.
- Supersedes the presence-only comparison and the "no partial transfers"
  statements in `2026-12-12-htpc-sync-design.md` (§3 and §8.3). Everything
  else in that design still holds.

## 1. Purpose

Extend the presence comparison so that a same-named **regular file** whose
size differs is reported as a difference, and so that an interrupted copy can
be continued instead of restarting the file from zero. Deleting remote-only
items remains presence-based.

## 2. Goals

- Detect a same-named regular file whose local and remote sizes differ.
- Show both sizes and which side is larger.
- Offer those files for copying in the same selected, explicit way as
  local-only items.
- Keep a partial transfer from an interrupted copy and resume it on the next
  copy using rsync's delta algorithm.
- Keep the scan read-only and the copy explicit.

## 3. Non-goals

- Content or checksum comparison. A same-size file with different content is
  still considered synced.
- Comparing sizes of directories, symlinks, or hardlinks.
- Automatically copying or deleting anything without a selection.
- Deleting size-mismatched remote files. Only remote-only paths are deletable.
- `--append` / `--append-verify`, compression tuning, or bandwidth limits.
- A partial-dir (`.rsync-partial`-style) side channel; partials stay at the
  real destination path.

## 4. Resolved decisions

- A size mismatch is a copy candidate, not a conflict.
- All copy candidates — local-only and size mismatch — appear in one numbered
  **Needs copy** list with one prompt.
- A remote file that is larger than its local counterpart is listed and
  labeled, and is only replaced when the user selects it.
- Resume uses `--partial` plus rsync's default block delta. `--append-verify`
  is not used because it skips a remote file that is not shorter.
- The delete list remains presence-only and separate.

## 5. Comparison

### 5.1 Scan format

The scan keeps its dry-run, delete, protect-args, 8-bit, exclude and ssh
options, and changes only the output format:

```
--out-format='%i %l %n'
```

`%i` is the 11-character itemize code, `%l` the sending side's size in bytes,
and `%n` the path. Deletion lines carry size `0`; the size is not used for
them. Directory sizes are not used.

### 5.2 Parsing

`parse_itemized` keeps its current rejection rules and summary-line handling.
On a line whose code is itemized:

- `*deleting` keeps producing a remote-only entry, as today.
- An all-`+` code keeps producing a local-only entry, as today; a regular
  file also records its local size.
- A non-new, non-deletion line for a regular file (`code[1] == "f"`) whose
  size flag is set (`code[3] == "s"`) produces a size mismatch with the local
  size.
- Every other line (time-only, permission-only, attribute-only, summary) is
  ignored, as today.

Ancestor fallback, root-entry skipping, type-conflict dedupe and the
unknown-output abort are unchanged. Type conflicts are itemized by rsync as
new paths, so they never enter the size-mismatch set.

### 5.3 Remote sizes

The local size is in the scan output. The remote size is read with one
batched, read-only `ssh` probe, run only when at least one mismatch exists:

```
for p in <shell-quoted absolute paths>; do
  if [ -f "$p" ] && [ ! -L "$p" ]; then
    s=$(wc -c < "$p" 2>/dev/null) || s='?'
    printf '%s\n' "$s"
  else
    printf '?\n'
  fi
done
```

At most 200 paths per call. A `?` (missing, unreadable, or not a regular file)
becomes `remote_size=None` and is displayed as "remote size unknown". A probe
failure is a scan error, like the existing type probe.

## 6. Data model

- `Entry` gains `size: Optional[int] = None`, set for regular local-only
  files and `None` for directories and other kinds.
- `SizeMismatch(path: str, local_size: int, remote_size: Optional[int])`.
- `Differences` gains `size_mismatches: list[SizeMismatch]`; `empty` is true
  only when `remote_only` and `copy_candidates` are empty.
- `Differences.copy_candidates` returns the ordered union of local-only
  entries and size mismatches as `CopyCandidate(path, kind, local_size,
  remote_size, reason)`, where `reason` is `"missing"` or `"size"`. Ordering
  uses `os.fsencode(path)`.
- `selection.prune_nested` and `operations.copy_commands` continue to work on
  anything with `path` (and `kind` for pruning).

## 7. User interface

After the remote-only list, the tool prints one copy list:

```
Needs copy (missing on remote or size differs):
    1. dir/
    2. movie.mkv — missing, 4.2 GiB
    3. show/ep1.mkv — local 1.4 GiB, remote 620 MiB (resumable)
    4. show/ep2.mkv — local 1.4 GiB, remote 1.5 GiB (remote larger; copy replaces it)
    5. lost.mkv — local 1.0 GiB, remote size unknown
```

- One prompt: `Select items to copy to <target>:<path> (comma/space
  separated), 'all', blank to skip, q to quit:`.
- `all`, blank, `q`, invalid tokens, duplicates and nested pruning behave as
  today. A selected missing folder supersedes its listed children.
- The remote-only list and delete prompt are unchanged.
- If a delete was attempted, the copy list is reprinted before its prompt.
- `In sync.` requires an empty remote-only list and an empty copy-candidate
  list. Type-conflict warnings remain separate.

Sizes are formatted in binary units (B, KiB, MiB, GiB, TiB) with one decimal
above KiB.

## 8. Copy and resume

- `copy_commands` adds `--partial` to every batch. Everything else
  (`-a`, `--progress`, `--human-readable`, `--relative`, `--protect-args`,
  excludes, `--rsync-path`, ssh) is unchanged.
- An interrupted transfer keeps the partial file at the destination path. The
  next scan lists it as a remote-shorter size mismatch. The next copy passes
  it to rsync as the basis file, so only missing or changed blocks move.
- A remote file that is larger is used as the basis too; rsync rewrites it
  when selected. No append mode is used.
- Dry-run prints the command including `--partial` and executes nothing.
- A failed copy still prints rsync's error and the item reappears as a
  candidate on the next scan.

## 9. Safety and limitations

- A partial file is now visible between runs as a size mismatch; it cannot be
  mistaken for a synced file, and it is never a deletion candidate.
- Copying is still explicit. A remote-larger file is labeled and is replaced
  only when selected.
- Same-size, different-content files remain invisible to the comparison.
- Only regular files are size-compared; directories, symlinks and hardlinks
  are not.
- If the remote path changes between the scan and the size probe, the size is
  shown as unknown and the copy still proceeds when selected.
- A hard kill (`SIGKILL`) during a transfer may leave rsync's temporary file
  visible as a remote-only entry; it can be deleted through the normal delete
  flow.

## 10. Testing

Unit:

- Scan argv contains `%l` and both `-n` and `--delete`.
- Parser: new file records size; new directory does not; deletion unchanged;
  regular file with `s` becomes a mismatch; time-only and permission-only
  lines ignored; same-size difference ignored; spaces and Unicode paths;
  unknown output still aborts.
- Remote size probe: sizes, `?`, missing/dir/symlink, batching, unexpected
  output.
- Candidate building: ordering, reasons, local sizes, remote `None`.
- Selection and nested pruning over a mixed candidate list.
- `copy_commands` contains `--partial` exactly once and still respects
  `--rsync-path`, excludes, batching and path validation.
- Size formatter boundaries.

Integration (real `rsync`, no network):

- A shorter remote file and a longer remote file are both listed with correct
  local sizes; a local size probe reports the remote size.
- An mtime-only difference and a same-size content difference are not listed.
- A partial destination prefix is completed by the `--partial` copy and the
  resulting content matches the local file.
- `all` copies a missing file, a missing folder and a size mismatch in one
  batch; an excluded subfolder stays excluded.

## 11. Acceptance criteria

- A same-named regular file with a different size appears in the Needs copy
  list with both sizes and a `resumable` or `remote larger` label.
- A same-named file with the same size does not appear, even with different
  content or mtime.
- Selecting a size mismatch copies it with `--partial`; a shorter remote file
  resumes rather than restarting from zero.
- Selecting `all` copies missing and size-mismatched items together.
- Directory, symlink and hardlink sizes are not compared.
- Remote-only deletion, type-conflict handling, excludes, dry-run, `q`,
  Ctrl-C and exit codes behave as before.
- All unit and integration tests pass.

## 12. Documentation and version

- README: new "Sizes and interrupted copies" section; update the intro,
  session steps and safety notes; the presence-only wording changes.
- This spec is the design record; the 2026-12-12 spec stays as the base.
- Version bumps to 0.4.0 in `pyproject.toml` and `htpc_sync/__init__.py`.
