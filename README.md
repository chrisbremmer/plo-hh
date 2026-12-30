# plo-hh

You record your ClubWPT Gold PLO tables while you play. Afterwards this program turns the
recording into a hand history file (the text record of each hand) that you can upload to GTO
Wizard. ClubWPT Gold has no hand history export, so Claude (an AI) watches the video and writes
the hands down.

**It reads the screen, it is not an export.** Every hand is checked before it is written, but a
hand that passes can still have a misread card or a fold in the wrong order. Skim a hand before
you study it.

## What you need

- A Windows 10 or 11 PC. (On a Mac, the steps are in [On a Mac](#on-a-mac).)
- **4-card PLO tables.** 5-card tables are recognised and left out.
- A paid Claude plan: Pro or higher. Create an account at [claude.ai](https://claude.ai) and
  upgrade it there; plans are listed at [claude.com/pricing](https://claude.com/pricing). The
  free plan does not work. This program uses a lot of the plan's allowance, so on a long
  recording it may pause until your allowance resets, then carry on when you run it again.
- A GTO Wizard account, for the upload at the end. Nobody has uploaded one of these files to
  GTO Wizard yet, so it is not confirmed that it accepts them.
- A video file of your tables, recorded with [OBS](https://obsproject.com) or anything else,
  with every table fully visible and none overlapping. `.mp4` and `.mkv` both work. See
  [Recording tips](#recording-tips) before your next session.
- For your first try, use a recording of a few minutes. It shows whether everything works
  without using much of your plan.
- About 15 minutes for the one-time setup, plus download time.

Screenshots from your recording are sent to Claude to be read, including anything else that
was on screen.

## Set up (once)

You don't need to download anything from this page yourself; step 7 does it. Each grey box
below holds one command. Hover over a box and click the copy icon in its corner to copy it.

1. **Open PowerShell**, the window where you type commands. Press the Windows key, type
   `PowerShell`, and choose **Windows PowerShell** (not "ISE", not "x86"). A window opens with
   a line like `PS C:\Users\you>`. For every command below: copy it, click in that window,
   press Ctrl+V to paste, then press Enter. Wait for the `PS ...>` line to come back before the
   next one.

   Steps 2 to 4 install three free helper programs. They may print messages about "PATH" or
   about restarting your shell. Ignore those; step 5 takes care of it.

2. **Install uv**, which runs the program. It takes a few seconds.

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

3. **Install ffmpeg**, which cuts the video into pictures. If it asks whether you agree to
   terms, type `Y` and press Enter. This one can take several minutes and ends with
   `Successfully installed`. If it says `'winget' is not recognized`, install **App Installer**
   from the Microsoft Store, open a new PowerShell window and paste the command again.

   ```powershell
   winget install -e --id Gyan.FFmpeg
   ```

4. **Install Claude Code**, which is how the program talks to Claude:

   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```

5. **Close the PowerShell window and open a new one** (step 1 again). Windows only notices
   newly installed programs in a new window.

6. **Sign in to Claude.** Type this and press Enter:

   ```powershell
   claude
   ```

   The first time, it asks a few questions. Answer with the arrow keys and Enter; clicking does
   nothing. Accept what it suggests, except:
   - when it asks how to sign in, choose the option for a Claude account with a subscription;
   - your browser opens: sign in with the account that has the paid plan and click
     **Authorize**, then go back to the PowerShell window;
   - if it asks whether you trust the files in this folder, choose **Yes**.

   When it shows an empty box waiting for you to type, type `/exit` and press Enter. You are
   back at the `PS ...>` line, and you stay signed in.

7. **Download the program** into your user folder (`C:\Users\your name`). This prints nothing;
   if the `PS ...>` line comes back with no red text, it worked.

   ```powershell
   irm https://raw.githubusercontent.com/chrisbremmer/plo-hh/main/plo_hh.py -OutFile "$HOME\plo_hh.py"
   ```

   Run this same command again any time you are told there is a newer version.

## Turn a recording into hands (each time)

1. Open PowerShell (press the Windows key, type `PowerShell`, choose **Windows PowerShell**).
   Open File Explorer (the folder icon) at the folder with your recording, and place the two
   windows so you can see both.

2. Paste this into PowerShell, **but do not press Enter yet**:

   ```powershell
   uv run "$HOME\plo_hh.py"
   ```

   Then press the spacebar once, so there is a gap after the last quote mark.

3. Drag your recording from File Explorer onto the PowerShell window and let go. The file's
   full location appears after what you pasted. Now press Enter. The whole line looks something
   like this:

   ```text
   uv run "$HOME\plo_hh.py" "C:\Users\you\Videos\2026-11-17 17-21-27.mp4"
   ```

   If dragging does nothing: right-click the recording in File Explorer, choose **Copy as
   path** (on Windows 10, hold Shift while you right-click), then click in PowerShell and press
   Ctrl+V.

4. Wait, and leave the window open. You can use other programs meanwhile, but don't let the PC
   go to sleep. The very first run spends a minute downloading what it needs. After that it
   prints a line as it finds the tables and as it reads each hand. A 100-second recording of
   four tables takes about a minute and a half; a long session takes about as long as the
   recording.

5. When it says `hand(s) written to`, you are done. There are two new files next to your
   recording. If it says `Stopped:` instead, see [If something goes wrong](#if-something-goes-wrong).

To stop it early, click in the window and press Ctrl+C. Whenever this page says "run the same
command again", press the Up arrow in PowerShell and then Enter (in a new window, repeat
steps 1 to 3). It carries on from where it stopped; it does not start over.

## The two files

They sit in the same folder as the recording and open in Notepad. For a recording called
`2026-11-17 17-21-27`, they are:

- **`2026-11-17 17-21-27.gtow.txt`** holds the hands that passed every check. This is the file
  you upload.
- **`2026-11-17 17-21-27.skipped.txt`** lists every hand that was left out, with the reason
  above it, and ends with notes about the hands that *were* written. Never upload this one.

Windows usually hides the `.txt`, so you will see them as `... .gtow` and `... .skipped`.

While the program is working there is also a folder ending in `.work` next to the recording.
It holds the pictures and Claude's answers, and it is deleted when a run finishes. If it is
still there after the program has stopped, that run did not finish: run the same command
again.

## Upload to GTO Wizard

1. Sign in at [gtowizard.com](https://gtowizard.com) and open **Analyze**.
2. Click **Upload** in the top right corner.
3. Choose to upload files and pick your `.gtow` file, or drag it in.
4. Wait until the upload shows as analyzed, then open **Hands**.

GTO Wizard's own guide, with pictures, is
[How to Upload Your Hand Histories](https://help.gtowizard.com/how-to-upload-your-hand-histories/).

This upload has not been tried with a file from this program yet, so the buttons may be named
differently, and it is not confirmed that GTO Wizard accepts the file. If it rejects the file
or shows a hand wrongly, please [open an issue](https://github.com/chrisbremmer/plo-hh/issues)
(a message to the author; it needs a free GitHub account) and attach the `.gtow` file.

## When a hand is in the skipped file

Open the `.skipped` file. Each skipped hand starts with lines beginning with `#` that say where
it was (`table 2 at 88s` is the second table, 88 seconds into the recording) and why.

| The reason says | What it means | What to do |
| --- | --- | --- |
| `the recording starts partway through this hand` or `the recording ends before this hand does` | The video did not show the whole hand. | Nothing. Next time, start recording a few seconds before the hand and stop a few seconds after it. |
| `5-card game, not 4-card PLO` | Only 4-card PLO is supported. After the first hand, a 5-card table is not read at all. | Nothing. |
| `could not be read` | Claude gave no usable answer for that hand. | Run the same command again. Only the missing hands are read. |
| Anything else, such as `the bets add up to a $12.50 pot but the winners collected $20.00`, `card read twice`, or `neither calls nor folds` | Claude misread something, and the check caught it. | The hand as it was read is printed under the reasons. If you care about that hand, watch it in the recording and fix the text by hand, or leave it out. |

At the bottom of the file, under `The hands below were written to the import file`, are
Claude's own notes on hands that did pass: things it worked out instead of seeing, such as a
fold that happened between two pictures. Look at those hands first when you skim.

## If something goes wrong

- **`'uv' is not recognized`, `'claude' is not recognized`, or `Stopped: ffmpeg isn't
  installed, or this window was opened before it was`.** Close PowerShell, open a new window
  and try again. If it still says so, repeat that program's install step from
  [Set up](#set-up-once). If `claude` is still not recognized after that, paste the command
  below, then close PowerShell and open a new window. It tells Windows where Claude Code was
  installed.

  ```powershell
  [Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";$HOME\.local\bin", "User")
  ```

When the program itself gives up, it prints one sentence starting `Stopped:`. The usual ones:

- **`Claude Code isn't signed in`.** Type `claude` and press Enter. If it doesn't ask you to
  sign in, type `/login`. Sign in as in step 6 of [Set up](#set-up-once), then type `/exit`.
- **`Claude won't take more requests for now`.** You have used up your Claude plan's allowance
  for the moment. This program uses a lot of it: each hand sends Claude up to 48 screenshots.
  Wait until the allowance resets (claude.ai shows when, under Settings, then Usage), then run
  the same command again. It keeps what it has read and carries on.
- **`There is no file called ...`.** The location of the recording was not typed exactly. Use
  the drag-and-drop in step 3 instead of typing it.
- **`No poker tables found in the recording`.** If your four tables fill the screen two across
  and two down, press the Up arrow, type a space and then `--grid 2x2`, and press Enter. For
  one full-screen table, use `--grid 1x1`.
- **`The folder ... holds something else`.** If the folder it names ends in `.work`, delete it
  and run again. If it doesn't, leave it alone and ask.

Anything else: select the text in the PowerShell window with the mouse, press Ctrl+C to copy
it (only once the program has stopped, since Ctrl+C also stops it), and paste it into a new
[issue](https://github.com/chrisbremmer/plo-hh/issues).

## Recording tips

- Record the whole screen with all your tables visible and not overlapping each other. Any
  number of tables works.
- Let OBS name the file (`2026-11-17 17-21-27.mp4`). The date and time of each hand come from
  that name.
- A hand that is already going when the recording starts, or still going when it stops, is
  skipped. Leave a few seconds either side.
- Shorter recordings finish sooner and use less of your Claude plan.

## On a Mac

Open **Terminal** (press Cmd+Space, type `Terminal`, press Enter) and paste these one at a
time. The third needs [Homebrew](https://brew.sh); install that first if `brew` is not found.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```sh
curl -fsSL https://claude.ai/install.sh | bash
```

```sh
brew install ffmpeg
```

Close Terminal and open it again. Type `claude`, sign in, then type `/exit`. Download the
program:

```sh
curl -fsSL https://raw.githubusercontent.com/chrisbremmer/plo-hh/main/plo_hh.py -o ~/plo_hh.py
```

To run it, paste `uv run ~/plo_hh.py ` (with the space at the end), drag the recording onto
the Terminal window, and press Enter. Everything else on this page is the same.

---

The rest is reference. You do not need it to use the program.

## Options

Add these to the end of the command.

| Option | What it does |
| --- | --- |
| `-o FILE` | Where to write the hands. Default: `<recording>.gtow.txt`. |
| `--hero NAME` | Your screen name, if the script doesn't pick it up from the table. |
| `--no-dealt-to` | Leave out the `Dealt to <hero> [...]` line. |
| `--grid 2x2` | Tables tile the whole frame evenly; skips asking Claude where they are. |
| `--backend claude-code\|api` | Force one way of reaching Claude. Default: API if `ANTHROPIC_API_KEY` is set, otherwise Claude Code. |
| `--jobs N` | Claude requests at once. Default 4. |
| `--work-dir DIR` | Keep the frames and Claude's raw reads in this folder, and don't delete them afterwards. Default: `<recording>.work`, deleted when a run finishes. |

## How it works

1. Claude finds the table windows in one frame of the recording.
2. ffmpeg cuts each table out at 2 frames per second.
3. Claude marks where each new hand starts on each table.
4. Claude reads every hand from the frames where something changed, at most 48 per hand. The
   first hand on each table is read first; a table that isn't 4-card PLO is not read further.
5. The read is checked and written as text. The checks: bets against the pot that was paid
   out (rake up to 5%), stacks, duplicate and unreadable cards, a player left owing a call,
   board cards after everyone folded, and the pot going to the best hand shown.

Other details:

- Amounts are converted from the client's big-blind display to chips using the blinds shown on
  the table, and written with `$` since GTO Wizard wants a currency.
- Streets are marked the usual way (`*** FLOP ***`), and your own cards go in a
  `Dealt to <name> [...]` line. Other players' cards appear only if they were shown.
- Seat numbers count clockwise from wherever the read started, so they are not the client's
  seat numbers. The order of the players and the button are what matter.
- Usage, measured on a 98-second recording of four tables (two of them 5-card): 16 requests,
  about 425,000 input tokens and 18,000 output tokens. A 4-card hand read averaged about
  52,000 tokens. Looking for hand starts costs about 12,000 tokens per 90 seconds of each
  table.

## Using the Anthropic API instead of a Claude plan

Billed per use. This path has not been run yet.

```sh
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Then add `--backend api` to the command. It uses Claude Opus 5.6, which needs 30-day data
retention on your API organization (the default).

## Tests

```sh
uv run --python 3.12 --with pytest --with numpy --with pydantic pytest
```

`test_format.py` checks that the formatter reproduces a reference GTO Wizard hand history
exactly, and that each kind of bad read comes back as a reason instead of a wrong hand. Two
tests are marked as known gaps: a sitting-out player who acts, and a blind bigger than the
stack, are not flagged yet.
