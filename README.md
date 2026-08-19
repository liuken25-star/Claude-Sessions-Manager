# Claude Sessions Manager

**English** · [繁體中文](README.zh-TW.md)

Manage [Claude Code](https://code.claude.com) sessions across every project: list, open,
stop, clean up, delete. Pure Python standard library (`curses`), **no dependencies**.

```
 claude-sessions  ·  Claude Code 2.1.234   3/3 sessions   1 running   retention 3650d   ⚙ 1 job(s) to clean
      session   Name                             Source      Size  Msgs Last seen
 ▾ /home/liuken/work/my-app                      2 session(s)  5270 KB   1 running
 ●     78bd1ada  Refactor auth module            cli        5254K  1685    7s ago
  ▪⚙   3cb79623  Run the test suite              sdk          16K     7    1h ago
 ▾ /home/liuken/work/infra                       1 session(s)   117 KB
       452b14ce  Debug the CI failure            vscode      117K    55    3h ago

 Enter open  v view chat  E export  i info  n new  N new(no save)  Space select  a all
 Tab group  / search  d delete   K stop   R clean job  o leftover  L lang  T theme  q quit
```

## Features

| Feature | What it does |
|---|---|
| **List across projects** | Every session on the machine in one list; `--list` / `--json` for scripting, with an automatic fallback when stdout is not a TTY |
| **Browse a conversation** | `v` opens the full exchange full-screen, including the actual command behind each tool call. Read-only: it does not resume the session or spend quota |
| **Export to markdown** | `E` writes the whole conversation to a `.md` file, never overwriting an existing one |
| **Open / resume** | `Enter` resumes in this terminal (`claude -r` when idle, `claude attach` when it is running in the background) and returns to the list on exit |
| **Start a session** | `n` asks for the directory first (defaulting to the project under the cursor, `Tab` cycles known ones); `N` starts one that records **nothing** |
| **Delete** | `d` removes a session's **full on-disk footprint** — transcript, `file-history/`, `todos/`, its job, its plan, and its lines in `history.jsonl` |
| **Trash** | Deleting moves to `~/.claude/.trash/<timestamp>/` instead of unlinking, with a manifest. `t` browses the batches in the TUI — `Enter` restores, `d` deletes forever — and `--trash` / `--restore` do the same from the CLI |
| **Stop and clean up** | `K` stops (background goes through `claude stop`, keeping the conversation); `R` removes a job with `claude rm` |
| **Find leftovers** | `o` lists orphaned processes from dropped SSH connections and jobs whose conversation is gone |
| **Group and search** | Grouped by project (the default), `/` searches names, UUIDs and cwd (CJK input works), and selections can be batched |
| **Retention** | Shows `cleanupPeriodDays` and how many days each session has left; `c` changes it |
| **Languages and themes** | English / 繁體中文 / 日本語 with auto-detection, nine colour themes, both remembered |
| **Compatibility tests** | `test-compat.py` freezes "is Claude Code still shaped like this?" into 34 runnable checks |

## What it fills in

Claude Code's own tooling leaves a few gaps:

| What you want | Official | This tool |
|---|---|---|
| List every session across projects | TUI only (`Ctrl+A` in the `/resume` picker) | ✅ also non-interactive, scriptable |
| Delete a **single** session | ❌ no command (only project-wide `claude project purge`) | ✅ including its full on-disk footprint |
| Find processes left behind by a dropped SSH connection | ❌ | ✅ |
| Clean up finished jobs that were never removed | one `claude rm <id>` at a time | ✅ in batches |
| See sessions created by `claude -p` | ❌ invisible to the picker | ✅ `--entry sdk-cli` |

## Install

```bash
git clone https://github.com/liuken25-star/Claude-Sessions-Manager.git
cd Claude-Sessions-Manager
./claude-sessions.py
```

Requires Python 3.8+, Linux or macOS, and an installed Claude Code.

## Language

The interface speaks **English / 繁體中文 / 日本語**. On startup it reads `LC_ALL` →
`LC_MESSAGES` → `LANG` (`zh*` → Chinese, `ja*` → Japanese, anything else → English). You can
also pass:

```bash
./claude-sessions.py --lang ja      # this run only
./claude-sessions.py --lang auto    # clear the stored preference, back to auto-detect
```

**To switch permanently, press `L` in the TUI** (cycles Chinese → English → Japanese). The
choice is stored in `~/.config/claude-sessions/config.json` (honouring `XDG_CONFIG_HOME`).

`--lang` deliberately **does not write to the config**: a command-line flag should apply to
one run only, and a `--lang ja` typed out of curiosity should not permanently change your
default. `--help` is translated too.

## Themes

Nine built-in palettes, **`ncurses` by default** (the classic white-on-black look). Pick
`default` if you want no colouring at all so your terminal's own palette shows through.

Every theme carries its own background. Foreground-only themes break the moment a light
theme's dark text lands on a dark terminal. All **nine** foreground/background pairs are enforced by a test: **4.0:1** or better for body
text, 2.0:1 between the cursor row and the background so the band reads as a band, and 2.5:1
for the status markers (WCAG luminance from the actual xterm-256 indices). Light themes invert
the cursor row (`sel_fg`) — a near-white background with very dark text cannot produce a band
that is both visible and readable.

| Theme | What it looks like |
|---|---|
| `ncurses` | **default** — classic ncurses look (white on black + the basic 8 colours, fine on a 16-colour terminal) |
| `default` | transparent (no colouring at all, uses your terminal's palette) |
| `solarized-dark` / `solarized-light` | Solarized (the light one is for light terminals) |
| `gruvbox` · `nord` · `dracula` · `one-dark` · `monokai` | common dark themes |

```bash
./claude-sessions.py --theme list      # list them all
./claude-sessions.py --theme nord      # this run only
```

Press **`T`** in the TUI to cycle and save (same config file as `L`). A theme colours six
semantic roles: the top and bottom bars, the cursor row, secondary text, and the three status
markers (`●` running, `▪` background-born, `⚙` has a job). Terminals with fewer than 256
colours fall back to no colouring.

## Usage

```bash
./claude-sessions.py                        # TUI
./claude-sessions.py --list                 # non-interactive listing (pipeable)
./claude-sessions.py --json                 # JSON output
./claude-sessions.py --orphans              # leftover processes and orphan jobs
./claude-sessions.py --cwd my-app           # only sessions whose cwd matches
./claude-sessions.py --entry sdk-cli        # only sessions created by claude -p
./claude-sessions.py --cleanup-days 3650    # set the transcript retention window
./claude-sessions.py --lang en              # interface language: zh / en / ja
./claude-sessions.py --theme nord           # colour theme (--theme list for all)
```

Without a TTY (pipes, redirection) it falls back to `--list` automatically.

### TUI keys

| Key | Action |
|---|---|
| `j`/`k`, `↑`/`↓`, `PgUp`/`PgDn`, `g`/`G` | move |
| `Enter` | **open in this terminal**: not running → `claude -r`, running in background → `claude attach`; returns to the list on exit |
| `n` / `N` | new session / **new but with nothing recorded**. Asks for the directory first, prefilled with the project under the cursor; `Tab` cycles known directories, `Enter` starts |
| `i` | details (every path deletion would touch, days until auto-delete, job info). **Scrolls** (`PgUp`/`PgDn`), `j`/`k` jump between the **openable paths**, and `Enter` opens one — a transcript shows as a conversation, a directory lists its contents, a text file shows its text. Also works in the **leftover view** and on a **group header** |
| `Space` / `a` | select / select all (`Space` on a group header takes the whole group) |
| `Tab` / `←` `→` | grouped ⇄ flat view (**grouped by default**) / collapse and expand |
| `/` | search names, UUIDs, cwd (CJK input works) |
| `Esc` | ladder: clear the search → clear the selection → only then quit |
| `d` | delete sessions (**press twice** to confirm, batches supported) |
| `K` | stop: background goes through `claude stop` (conversation kept), interactive gets SIGTERM |
| `R` | remove a job (`claude rm`, **press twice**, conversation untouched) |
| **`v`** | **browse this session's conversation** (full screen, read-only, does not resume it or spend quota). `j`/`k` scroll, `g`/`G` ends, `e` export, `q` back |
| **`E`** | **export to markdown** (path goes through the same input line; never overwrites) |
| `y` | copy the UUID (OSC 52, reaches the local clipboard over SSH and tmux) |
| `c` | change `cleanupPeriodDays` |
| **`L`** | cycle the interface language (remembered) |
| **`T`** | cycle the colour theme (9 of them, remembered) |
| **`t`** | **trash view**: every delete batch with its time, session count and size. `i` shows the contents, `Enter` restores (press twice), `d` deletes it forever (press twice) |
| `o` / `r` / `q` | leftover view / rescan / quit |

### Status column (three independent cells)

| Shown | Meaning |
|---|---|
| `●` | running (has a pid in `claude agents`) |
| `▪` | background-born (`sessionKind == "bg"` in the transcript) — stays visible long after the process ended |
| `⚙` | has a job (`~/.claude/jobs/<id>/`), removable with `R` |

### Source column

The transcript's `entrypoint` — that is, **where the conversation was started from**:

| Shown | Raw value | Meaning |
|---|---|---|
| `cli` | `cli` | `claude` run straight from a terminal |
| `vscode` | `claude-vscode` | the VS Code extension |
| `sdk` | `sdk-cli` | left behind by `claude -p` (headless) |
| `-` | none | not recorded (old transcripts, unusual paths) |
| anything else | truncated as-is | an unknown new value is never forced into one of the buckets above |

The full raw value is in the `i` panel.

## What deleting actually does

Removing just `<uuid>.jsonl` leaves orphans behind. This tool cleans every location named
after the sessionId (missing ones are skipped silently):

```
<project>/<uuid>.jsonl / .ccr-tip.json / .precompact.json / <uuid>/
~/.claude/file-history/<uuid>/     ~/.claude/session-env/<uuid>/
~/.claude/tasks/<uuid>/            ~/.claude/todos/<uuid>*
~/.claude/debug/ security/ telemetry/   matching files
~/.claude/jobs/<id>/               (matched against state.json's sessionId, never guessed from the directory name)
~/.claude/plans/<slug>.md + <slug>.workshop.md   (only when no other session shares that slug)
~/.claude/history.jsonl            lines for that sessionId (backed up with a timestamp, see below)
```

**The project itself is left alone.** The `~/.claude/projects/<encoded-cwd>/` directory, the
`memory/` inside it (project-level memory, shared across sessions), and the project's entry in
`~/.claude.json` (trust state, `allowedTools`) belong to no single session, so deleting a
session should not quietly decide their fate. Deleting every session in a project therefore
leaves an empty directory behind.

### This tool does not delete at project granularity

To clear a whole project — the empty directory, `memory/`, the `~/.claude.json` entry, and
that project's prompts in `history.jsonl` — run the official command yourself:

```bash
claude project purge --dry-run <cwd>   # see what would go
claude project purge <cwd>
```

⚠️ **`purge` is recursive over the path**: point it at `/Users/you` and **every** project
under your home directory goes, and it has **no trash**. Read every `dir:` line in the
`--dry-run` output first.

This tool used to offer it (the `P` key). Its backup scope did not keep up with that
recursion and it caused real data loss, so it was **removed entirely**. An action this
irreversible, whose blast radius is hard to predict, is safer run as the official command
with the user reading the plan than wrapped in an interface that looks safe. The leftover
view no longer lists empty project directories either.

### Trash (deletions are reversible)

Deleting is **not `unlink`** — files move to `~/.claude/.trash/<timestamp>/`, keeping their
path relative to `~/.claude`, alongside a `manifest.json` (each session's UUID, name, cwd, and
the paths that were moved) and `history-removed.jsonl` (the prompt-history lines that were
taken out).

```bash
./claude-sessions.py --trash                     # list what is in the trash
./claude-sessions.py --restore 20260818-181547   # restore a whole batch (history lines included)
```

Trash directories are never cleaned automatically — delete them yourself once you are sure.

### Safety mechanisms

- **Names the sessions about to be deleted** (not just a count), plus the path count and how
  many `history.jsonl` lines match — and `d` must be pressed twice
- **Deletions are reversible** — moved to trash, never unlinked
- **Refuses to delete a running session** — deleting while a process is still writing desyncs its state
- **Refuses to stop the session you are inside** (checked two ways: `CLAUDE_CODE_SESSION_ID` and ancestor pids)
- Sessions in the `busy` state need two presses before being stopped
- `history.jsonl` is backed up before being rewritten, **with a timestamp**, so consecutive deletions never overwrite each other
- A batch delete rewrites `history.jsonl` **once**; running sessions are skipped rather than aborting the batch
- Plan files are deleted only when **no other session shares that slug** (fork and branch copy it)
- Inherited runtime environment variables are cleared before spawning anything (see below)
- **No project-granularity deletion** — that is the official `purge`'s job, and it is
  recursive over the path and has no trash
- `--restore` accepts only a **directory name** from the trash, never a path — `Path("/a/b")
  / "/abs"` replaces the whole path, which once moved 235,000 files from a home directory
  into `~/.claude`

### ⚠ A trap this happens to block

The shell Claude Code spawns carries `CLAUDE_CODE_CHILD_SESSION=1`, and every child process
inherits it. Starting an **interactive** session with that marker set makes Claude Code treat
it as a child session and **turn transcript writing off** — the conversation runs, the quota is
spent, and nothing reaches disk. The only warning is a single line at startup.

This tool's `Enter` and `n` clear those markers before launching (keeping real settings such as
`CLAUDE_CONFIG_DIR`), so a session opened from here is always recorded properly. By hand:

```bash
env -u CLAUDE_CODE_CHILD_SESSION claude
```

## Compatibility tests

This tool rests on **a pile of assumptions derived from experiment**: transcript field names,
the shape of `jobs/state.json`, the fields in `claude agents --json`, whether the hidden
subcommands still exist, how `stop` and `rm` divide the work. Any Claude Code release can
change them, so the assumptions are frozen into runnable checks.

```bash
claude update && ./test-compat.py --live
```

```
Claude Code 2.1.234
Last run 2.1.234 2026-08-18T17:02: 19 passed, 0 failed (same version)

Static checks (read-only, no quota spent)
  ✓ transcript still has the fields the tool depends on      all present
  ✓ background items have id, interactive ones do not        1 bg / 1 interactive as expected
  ✓ hidden subcommands attach/stop/rm/logs still exist       all four
  ...
Live checks (dispatches a throwaway background task, cleaned up afterwards)
  ✓ jobs/<id>/state.json shape unchanged      sessionId / daemonShort line up
  ✓ claude stop ends the process, keeps the job    job kept, pid gone
  ✓ claude rm removes the job, keeps the conversation   job gone, conversation intact

Claude Code 2.1.234   38 passed   0 failed   0 skipped
```

- **34 static checks**: read-only plus help-text comparison; no quota spent, nothing written
- **4 live checks** (`--live`): dispatch a throwaway background task to verify the job
  lifecycle, cleaned up when done
- Every failure states **which feature it breaks**, pointing straight at what to fix
- Five regression assertions: **whole-file undefined-name scan** (ast, no pyflakes needed),
  **`--list` column alignment in all three languages**, **TUI column alignment**,
  **group-header field boundaries**, and **leftover-view kind column not gluing** (the last
  three intercept `put()`, so no pty or terminal emulator is involved)
- Two static-scan assertions: **every key `t()` uses exists** (keys are strings, not names,
  so the undefined-name scan cannot see them) and **every label fits its column in all three
  languages** (scans the whole file for `fit(t(...), N)`, so new labels are covered
  automatically; a width it cannot resolve is reported, never skipped)
- Each run appends the Claude Code version and per-check results to
  `test-compat-history.jsonl`, then compares against the last *different* version and lists
  only the checks whose status changed

```bash
./test-compat.py --history     # list past runs
./test-compat.py --no-record   # do not append to the history
```

Exit code 0 = everything passed (SKIP is not a failure), 1 = something failed. Ready for CI.

## Known risks and limits

**It parses transcripts directly.** The official docs say plainly that the `.jsonl` format is
an internal implementation detail that changes between versions, and that "scripts that parse
these files directly can break on any release". This tool does it anyway, because there is no
non-interactive cross-project query interface. What keeps the risk down:

- It reads only a few stable fields (`cwd`, `aiTitle`, `sessionKind`, `entrypoint`,
  `timestamp`, …) and **never touches the internals of `message`**
- Every field goes through `.get()` with a default, so a vanished field shows up blank instead
  of raising
- Malformed lines are skipped, never aborting the scan
- **Deletion works from path rules, not transcript content**, so it is unaffected by format
  changes

If the listing looks wrong after a Claude Code upgrade, run `./test-compat.py` first.

**Other limits**

- Linux and macOS both work (process enumeration uses `ps`, never `/proc`)
- No rename — `/rename` works by appending a record to the transcript, which would turn this
  tool from a reader into a writer of an internal format. Rename from inside the session with
  `/rename`, or with `Ctrl+R` in the `/resume` picker
- The interface is translated into zh / en / ja; comments and docstrings in the source stay in
  Chinese (they are for the maintainer)

## Related projects

- [claude-chats-delete](https://github.com/ataleckij/claude-chats-delete) — a TUI written in Go
  with broader deletion coverage (debug, security, telemetry, plans included). In exchange it
  has no dry-run, does not clean `history.jsonl`, has no "refuse to delete a running session"
  guard, and offers no non-interactive mode. They coexist happily: browse with that one, reach
  for this one when you need scripting or careful deletion.

## Licence

MIT
