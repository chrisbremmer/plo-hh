# plo-hh

Turns a screen recording of ClubWPT Gold PLO tables into a hand history file you can upload to
GTO Wizard. ClubWPT Gold has no hand history export, so this reads the hands off the video with
Claude.

```sh
uv run plo_hh.py "2026-11-17 17-21-27.mp4"
```

That writes two files next to the recording:

- `<recording>.gtow.txt`: the hands that were read cleanly, ready to upload.
- `<recording>.skipped.txt`: every hand that was left out, each with the reason on top. This
  covers hands cut off by the start or end of the recording, 5-card tables, and reads where
  the bets don't add up to the pot that was paid out.

It only ever reads a finished video file. Record with OBS (or anything else) while you play and
run this afterwards.

## Setup

1. Install [uv](https://docs.astral.sh/uv/) and ffmpeg (`brew install uv ffmpeg` on macOS).
   uv fetches Python and the script's dependencies on first run.
2. Give it access to Claude, either way:
   - **Claude subscription:** install [Claude Code](https://claude.com/claude-code) and sign
     in. If `claude` is on your PATH the script uses it. Nothing else to set up.
   - **Anthropic API (billed per use):**

     ```sh
     ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
     ```

     The API path uses Claude Opus 5.6, which needs 30-day data retention on your API
     organization (the default).

## Options

| Option | What it does |
| --- | --- |
| `-o FILE` | Where to write the hands. Default: `<recording>.gtow.txt`. |
| `--hero NAME` | Your screen name, if the script doesn't pick it up from the table. |
| `--no-dealt-to` | Leave out the `Dealt to <hero> [...]` line. |
| `--grid 2x2` | Tables tile the whole frame evenly; skips asking Claude where they are. |
| `--backend claude-code\|api` | Force one way of reaching Claude. Default: API if `ANTHROPIC_API_KEY` is set, otherwise Claude Code. |
| `--jobs N` | Claude requests at once. Default 4. |
| `--work-dir DIR` | Keep the frames and Claude's raw reads. A re-run with the same folder reuses them instead of asking Claude again. |

## What to expect

- A 100-second recording of four tables (ten hands) takes about a minute and a half, reading
  four hands at a time.
- Any number of tables can be on screen. Hands that start before the recording does, or are
  still running when it stops, are skipped, so leave a few seconds either side of the hand you
  care about.
- Amounts are converted from the client's big-blind display to chips using the blinds shown on
  the table, and written with `$` since GTO Wizard wants a currency.
- Streets are marked the usual way (`*** FLOP ***`), and your own cards go in a
  `Dealt to <name> [...]` line. Other players' cards appear only if they were shown.
- Dates come from the OBS file name (`2026-11-17 17-21-27...`), otherwise from the file's
  modified time.
- It is a vision read, not an export. Every hand is checked (bets against the pot paid out,
  stacks, duplicate cards) and anything that fails goes to the skipped file, but a hand that
  passes can still have a wrong fold order or a misread card. Skim hands you plan to study.

## Tests

```sh
uv run --with pytest --with numpy --with pydantic pytest
```

`test_format.py` checks that the formatter reproduces a reference GTO Wizard hand history
exactly.
