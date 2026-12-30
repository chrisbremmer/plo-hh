#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["anthropic>=2.25", "numpy>=2", "pydantic>=2.7"]
# ///
"""Turn a screen recording of ClubWPT Gold PLO tables into a hand history file for GTO Wizard.

    uv run plo_hh.py recording.mp4

How it works (nothing here touches the poker client; it only reads a finished video file):
  1. Claude finds the table windows in one frame of the recording.
  2. ffmpeg cuts each table out at 2 frames per second.
  3. Claude marks where each new hand starts on each table.
  4. Claude reads every hand from the frames where something changed.
  5. The read is checked (pot math, stacks, duplicate cards) and written as text.

Hands that pass the checks go to <recording>.gtow.txt. Everything else (hands cut off by the
start or end of the recording, 5-card tables, reads that don't add up) goes to
<recording>.skipped.txt with the reason, so nothing wrong lands in the import file unnoticed.

Frames and Claude's answers are kept in <recording>.work until a run finishes, so a run that
was stopped (a usage limit, Ctrl-C) carries on from where it was when the same command is run
again.

Claude access, either of:
  - Claude Code installed and signed in (`claude` on PATH): uses your Claude subscription.
  - The Anthropic API: `ant auth login`, or set ANTHROPIC_API_KEY. Billed per use.
"""

import argparse
import base64
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

API_MODEL = "claude-opus-5-6"
CLAUDE_CODE_MODEL = "opus"
CURRENCY, CURRENCY_CODE = "$", "usd"  # ClubWPT Gold plays in chips; GTO Wizard wants a currency

FPS = 2  # frames per second cut from each table
READ_WIDTH = 1176  # px; tables are upscaled so small stack and bet numbers stay legible
THUMB_WIDTH = 560  # px; enough to see that a new hand was dealt
THUMB_EVERY = 3  # every 3rd frame (1.5 s) is shown when looking for hand starts
THUMBS_PER_CALL = 60
MAX_HAND_FRAMES = 48
GREY_SIZE = (256, 176)
CHANGE_DELTA = 25  # grey-level change that counts as a changed pixel
CHANGE_FRACTION = 0.004  # an action tag or a chip stack changing is a small area
TABLE_PAD = 0.01  # tables are cropped slightly generously
# ClubWPT Gold takes 5% of the pot up to 0.50/1 and 4% above, capped by stake and players:
# https://support.clubwptgold.com/portal/en/kb/articles/fee-structure
MAX_RAKE = 0.05
LOCATE_WIDTH = 1456  # Claude sees a 16:9 frame at this width without resizing it

Street = Literal["preflop", "flop", "turn", "river"]
STREETS: list[Street] = ["preflop", "flop", "turn", "river"]


# ---------------------------------------------------------------- what Claude returns


class Box(BaseModel):
    x0: int
    y0: int
    x1: int
    y1: int


class Tables(BaseModel):
    tables: list[Box] = Field(description="One box per poker table window, in image pixels")


class HandStarts(BaseModel):
    new_hand_frames: list[int] = Field(description="Frame numbers where a new hand begins")


class Player(BaseModel):
    name: str
    stack_bb: float = Field(
        description="Stack at the start of the hand, before posting ante and blinds, in BB"
    )
    is_button: bool
    sitting_out: bool = Field(description="Seated but not dealt in (e.g. marked 'Waiting')")
    hole_cards: list[str] = Field(
        description='Cards if seen face up at any point, e.g. ["Qh","Jc","9d","2s"]; else empty'
    )


class Post(BaseModel):
    player: str
    kind: Literal["small_blind", "big_blind", "straddle"]
    amount_bb: float


class Action(BaseModel):
    street: Street
    player: str
    action: Literal["fold", "check", "call", "bet", "raise"]
    to_bb: float = Field(
        description="Player's total chips put in on this street after the action (0 for "
        "fold/check). For 'raise to 21' write 21; for a call of a 21 bet write 21."
    )
    all_in: bool


class Winner(BaseModel):
    player: str
    amount_bb: float = Field(description="Amount collected as shown by the client, in BB")


class HandRead(BaseModel):
    table_title: str | None = Field(
        description="Window title bar text at the top of the image, e.g. 'Ring Game (PLO4) | "
        "0.50/1 (0.25) CHIPS | PLO4056'; null if no title bar is visible"
    )
    blinds_text: str = Field(description="Blinds exactly as shown, e.g. '0.50/1 (0.25)'")
    small_blind_chips: float = Field(description="From the blinds text: '0.50/1 (0.25)' -> 0.5")
    big_blind_chips: float = Field(description="From the blinds text: '0.50/1 (0.25)' -> 1")
    ante_chips: float = Field(
        description="From the blinds text: '0.50/1 (0.25)' -> 0.25; 0 if there is no ante"
    )
    hole_cards_per_player: int = Field(description="4 for PLO4, 5 for PLO5, 2 for Hold'em")
    max_seats: int = Field(description="Number of seat positions at the table, incl. empty")
    hero: str | None = Field(
        description="Name of the player at the bottom centre whose cards are face up all hand"
    )
    players: list[Player] = Field(description="Every seated player, in clockwise order")
    posts: list[Post] = Field(description="Blinds and straddles only; antes are not listed")
    actions: list[Action] = Field(description="Every action in order, preflop to river")
    board: list[str] = Field(description="Community cards in deal order, e.g. ['3h','7d','7h']")
    winners: list[Winner] = Field(
        description="Players seen being awarded the pot. Empty if the screenshots end before "
        "the hand finishes; never guess a winner"
    )
    starts_at_deal: bool = Field(
        description="True if the screenshots show this hand from its deal (before any preflop "
        "action); false if the first screenshot is already partway through it"
    )
    uncertain: list[str] = Field(
        description="Anything you could not read confidently or had to infer"
    )


LOCATE_PROMPT = """This is one frame of a screen recording of an online poker client with one \
or more table windows open. Return the bounding box of every poker table window, in pixels of \
this image ({w}x{h}, origin top left). Each box covers the whole window: its title bar if one is \
visible, all seats, and the action buttons under the table. Boxes of neighbouring windows touch \
but do not overlap. Ignore black bars and anything that is not a poker table."""

STARTS_PROMPT = """These are screenshots of one online poker table, taken every {step:g} \
seconds. Each is preceded by its frame number. Several hands are played one after another.

List the frame numbers where a NEW hand begins: the first frame in which the previous hand's \
board cards and pot are gone and the next hand's antes or blinds are posted or its cards are \
being dealt. Do not list the first frame shown (you cannot tell whether its hand just began). \
Return an empty list if no new hand begins."""

HAND_PROMPT = """These are consecutive screenshots, in time order, of one ClubWPT Gold Omaha \
table during a single hand, from the deal to the end of the hand. Reconstruct the complete hand \
history.

How the client displays things:
- Amounts are in big blinds (BB). Stacks are shown under each player's name. The real blinds \
and ante in chips are in the top right corner ("BLINDS 0.50/1 (0.25)": small blind 0.50, big \
blind 1, ante 0.25) and in the window title bar when it is visible at the very top of the \
image. A strip of another window's title bar at the bottom edge is not part of this table.
- Every dealt-in player posts the ante before the deal; it goes straight into the pot. Do not \
list antes in `posts`.
- Each player's latest action appears as a small tag under their name (FOLD, CHECK, CALL, BET, \
RAISE, ALL-IN, SB, BB, STRADDLE). Chips in front of a player show their total bet on the \
current street. The pot is shown above the board.
- A number inside a circle on a player's avatar is that player's countdown to act. It is not \
an amount.
- The dealer button is the white "D" disc. A seat marked "Waiting", or with no cards while \
others have them, is sitting out.
- The hero sits at the bottom centre with face-up cards all hand; a label above them (HIGH \
CARD, PAIR, TWO PAIR...) is only the client's description of the hero's hand. The Fold / Check \
/ Call / Bet / Raise buttons and the bet slider at the bottom right are the hero's options, \
not actions. Dimmed cards mean that player has folded.
- Other players' cards are face down unless shown at showdown; cards shown face up next to a \
player belong to that player.
- Stacks in the first screenshot may already have the ante and blinds deducted; report \
starting stacks as they were before posting anything.
- Cards use rank+suit notation: ranks 2-9, T, J, Q, K, A; suits h, d, c, s. This client uses a \
four-colour deck: hearts red, diamonds blue, clubs green, spades grey/black.

Report every action in the order it happened, including folds. If an action happened between \
two screenshots but isn't shown, infer it from stack, bet and pot changes and list the \
inference in `uncertain`. Check your read against the pot: the antes plus every bet you report \
must add up to the pot shown at each street.

The first or last few screenshots may show the end of the previous hand or the start of the \
next one (board cleared, button moved, new blinds posted): ignore those. The screenshots may \
also begin partway through the hand or stop before it is over. Report only what you can see: \
set `starts_at_deal` to false if the hand's deal isn't shown, never guess actions after the \
last screenshot, and only list winners you actually see being awarded the pot."""

SYSTEM = (
    "You read poker table screenshots and return the requested structured data. "
    "Be precise about cards, amounts and the order of actions."
)


# ---------------------------------------------------------------- talking to Claude


class GiveUp(Exception):
    """The run can't go on. The message is one sentence the user can act on."""


class ClaudeError(Exception):
    """One request to Claude failed; the rest of the run can go on."""


gave_up: list[GiveUp] = []  # once something ends the run, requests still queued don't start


def failure(text: str, api: bool = False) -> Exception:
    """Sort a failed request: does it end the run (no sign-in, no usage left) or just itself?"""
    text = " ".join(text.split())[:300]
    low = text.lower()
    if any(s in low for s in ("/login", "logged in", "api key", "api-key", "authentication")):
        if api:
            return GiveUp(
                f"No Claude access found ({text}). Install Claude Code and sign in as the README "
                "shows, or for the API run ant auth login or set ANTHROPIC_API_KEY. Then run the "
                "same command again."
            )
        return GiveUp(
            f"Claude Code isn't signed in ({text}). Type claude and press Enter, sign in, type "
            "/exit, then run the same command again."
        )
    if any(s in low for s in ("usage limit", "credit balance")):
        return GiveUp(
            f"Claude won't take more requests for now ({text}). That is usually your plan's usage "
            "limit: wait for it to reset, then run the same command again to carry on from here."
        )
    return ClaudeError(text)


def image_block(path: Path) -> dict:
    data = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def pick_backend(choice: str) -> str:
    if choice != "auto":
        return choice
    if os.environ.get("ANTHROPIC_API_KEY") or not shutil.which("claude"):
        return "api"
    return "claude-code"


def ask[T: BaseModel](content: list[dict], answer: type[T], backend: str, cache: Path) -> T:
    """One question to Claude, answered as `answer`. Answers are kept in the work folder."""
    if cache.exists():
        try:
            return answer.model_validate_json(cache.read_text(encoding="utf-8"))
        except ValueError:
            pass  # cut short when an earlier run was stopped: ask again
    last: Exception | None = None
    for _ in range(2):  # a schema miss or a garbled reply is worth one more try
        if gave_up:
            raise gave_up[0]
        try:
            call = ask_claude_code if backend == "claude-code" else ask_api
            result = call(content, answer)
        except GiveUp as e:
            gave_up.append(e)
            raise
        except (ClaudeError, ValueError) as e:
            last = e
            continue
        part = cache.with_name(cache.name + ".part")  # never leave half an answer behind
        part.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        part.replace(cache)
        return result
    raise ClaudeError(f"{cache.stem}: {last}")


def ask_api[T: BaseModel](content: list[dict], answer: type[T]) -> T:
    import anthropic

    try:
        response = anthropic.Anthropic().beta.messages.parse(
            model=API_MODEL,
            max_tokens=16000,
            system=SYSTEM,
            output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # if a safety filter declines, the API retries on another model
            messages=[{"role": "user", "content": content}],
            output_format=answer,
        )
    except anthropic.AuthenticationError as e:
        raise failure(f"authentication: {e}", api=True) from None
    except anthropic.APIError as e:
        raise failure(str(e), api=True) from None
    except TypeError as e:  # how the SDK reports that it found no key and no sign-in
        raise failure(f"authentication: {e}", api=True) from None
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise ClaudeError(f"no usable answer (stop_reason={response.stop_reason})")
    return response.parsed_output


def ask_claude_code[T: BaseModel](content: list[dict], answer: type[T]) -> T:
    """Headless Claude Code with images over stream-json; uses the signed-in subscription."""
    message = {"type": "user", "message": {"role": "user", "content": content}}
    cmd = [
        shutil.which("claude") or "claude",  # the full path: Windows won't run a bare name
        "-p", "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--json-schema", json.dumps(answer.model_json_schema()),
        "--tools", "", "--no-session-persistence", "--model", CLAUDE_CODE_MODEL,
        "--system-prompt", SYSTEM,
    ]  # fmt: skip
    try:
        with tempfile.TemporaryDirectory() as cwd:  # keep any project instructions out of it
            proc = subprocess.run(
                cmd, input=json.dumps(message) + "\n", capture_output=True, cwd=cwd, timeout=900,
                encoding="utf-8", errors="replace",  # not the Windows code page
            )  # fmt: skip
    except subprocess.TimeoutExpired:
        raise ClaudeError("no answer within 15 minutes") from None
    except OSError as e:
        raise GiveUp(f"Claude Code could not be started ({e}).") from None
    result = None
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
    if result is None:
        raise failure(proc.stderr.strip() or "Claude Code returned nothing")
    if result.get("is_error"):
        raise failure(str(result.get("result")))
    if result.get("structured_output") is None:
        raise ClaudeError(f"answer not in the asked form: {str(result.get('result'))[:200]}")
    return answer.model_validate(result["structured_output"])


# ---------------------------------------------------------------- video


@dataclass(frozen=True)
class Video:
    path: Path
    width: int
    height: int
    duration: float


def probe(path: Path) -> Video:
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path),
            ],
            capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
        data = json.loads(out)
        stream = data["streams"][0]
        return Video(
            path, int(stream["width"]), int(stream["height"]), float(data["format"]["duration"])
        )
    except (subprocess.CalledProcessError, LookupError, ValueError):
        raise GiveUp(f"{path.name} isn't a video file that ffmpeg can read.") from None


def locate_tables(video: Video, work: Path, backend: str) -> list[Box]:
    """Table windows in full-video pixels, top row first, left to right."""
    frame = work / "locate.jpg"
    w = min(video.width, LOCATE_WIDTH)
    h = round(video.height * w / video.width)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-ss", f"{video.duration / 2:.2f}", "-i",
            str(video.path), "-frames:v", "1", "-vf", f"scale={w}:{h}", "-q:v", "3", str(frame),
        ],
        check=True,
    )  # fmt: skip
    content = [image_block(frame), {"type": "text", "text": LOCATE_PROMPT.format(w=w, h=h)}]
    found = ask(content, Tables, backend, work / "tables.json").tables
    scale = video.width / w
    boxes = []
    for b in found:
        pad_x, pad_y = (b.x1 - b.x0) * TABLE_PAD, (b.y1 - b.y0) * TABLE_PAD
        x0 = max(0, int((b.x0 - pad_x) * scale))
        y0 = max(0, int((b.y0 - pad_y) * scale))
        x1 = min(video.width, int((b.x1 + pad_x) * scale))
        y1 = min(video.height, int((b.y1 + pad_y) * scale))
        if x1 - x0 > video.width * 0.1 and y1 - y0 > video.height * 0.1:
            boxes.append(Box(x0=x0, y0=y0, x1=x1, y1=y1))
    row = max((b.y1 - b.y0 for b in boxes), default=1) / 2
    return sorted(boxes, key=lambda b: (round(b.y0 / row), b.x0))


def grid_tables(video: Video, grid: str) -> list[Box]:
    cols, rows = (int(n) for n in grid.lower().split("x"))
    w, h = video.width // cols, video.height // rows
    return [
        Box(x0=c * w, y0=r * h, x1=(c + 1) * w, y1=(r + 1) * h)
        for r in range(rows)
        for c in range(cols)
    ]


@dataclass
class TableFrames:
    folder: Path
    count: int  # frames, at FPS

    def frame(self, i: int) -> Path:
        return self.folder / f"f{i + 1:05d}.jpg"

    def thumb(self, k: int) -> Path:  # thumbnail k shows frame k * THUMB_EVERY
        return self.folder / f"t{k + 1:05d}.jpg"

    def grey(self, first: int, last: int) -> np.ndarray:
        """Tiny grey copies of frames first..last, for spotting changes. Read a hand at a time:
        an hour of one table is 300 MB."""
        gw, gh = GREY_SIZE
        raw = np.fromfile(
            self.folder / "grey.raw", np.uint8, (last - first + 1) * gw * gh, offset=first * gw * gh
        )
        return raw.reshape(-1, gh, gw)


def cut_table(video: Video, box: Box, folder: Path) -> TableFrames:
    """One ffmpeg pass: reading frames and tiny grey frames at FPS, a thumbnail of every 3rd."""
    folder.mkdir(parents=True, exist_ok=True)
    gw, gh = GREY_SIZE
    raw = folder / "grey.raw"
    if not raw.exists():
        w, h = (box.x1 - box.x0) // 2 * 2, (box.y1 - box.y0) // 2 * 2
        graph = (
            f"[0:v]crop={w}:{h}:{box.x0}:{box.y0},fps={FPS},split=3[a][b][c];"
            f"[a]scale={READ_WIDTH}:-2:flags=lanczos[full];"
            f"[b]select='not(mod(n,{THUMB_EVERY}))',scale={THUMB_WIDTH}:-2[thumb];"
            f"[c]scale={gw}:{gh},format=gray[grey]"
        )
        tmp = folder / "grey.part"
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y", "-i", str(video.path), "-filter_complex", graph,
                "-map", "[full]", "-q:v", "3", str(folder / "f%05d.jpg"),
                "-map", "[thumb]", "-fps_mode", "vfr", "-q:v", "4", str(folder / "t%05d.jpg"),
                "-map", "[grey]", "-f", "rawvideo", str(tmp),
            ],
            check=True,
        )  # fmt: skip
        tmp.replace(raw)
    count = min(raw.stat().st_size // (gw * gh), len(list(folder.glob("f*.jpg"))))
    return TableFrames(folder, count)


def start_windows(frames: TableFrames) -> list[int]:
    """The first thumbnail of each request for hand starts. Neighbouring requests share one
    thumbnail, so a start on the seam isn't missed."""
    thumbs = len(range(0, frames.count, THUMB_EVERY))
    return list(range(0, max(thumbs - 1, 1), THUMBS_PER_CALL - 1))


def hand_starts(frames: TableFrames, lo: int, backend: str) -> set[int]:
    """Frame indexes (at FPS) where a new hand begins, among the thumbnails from `lo` on."""
    thumbs = len(range(0, frames.count, THUMB_EVERY))
    window = range(lo, min(lo + THUMBS_PER_CALL, thumbs))
    content: list[dict] = []
    for k in window:
        content += [{"type": "text", "text": f"Frame {k}"}, image_block(frames.thumb(k))]
    content.append({"type": "text", "text": STARTS_PROMPT.format(step=THUMB_EVERY / FPS)})
    cache = frames.folder / f"starts-{lo // (THUMBS_PER_CALL - 1)}.json"
    found = ask(content, HandStarts, backend, cache)
    return {k * THUMB_EVERY for k in found.new_hand_frames if lo < k < window.stop}


def keyframes(grey: np.ndarray, first: int = 0) -> list[int]:
    """Frames where something on the table changed, at most MAX_HAND_FRAMES. `grey` holds one
    hand's frames; the numbers returned count from `first`."""
    last = len(grey) - 1
    picked = [0]
    prev = grey[0].astype(np.int16)
    for i in range(1, last + 1):
        cur = grey[i].astype(np.int16)
        if float((np.abs(cur - prev) > CHANGE_DELTA).mean()) > CHANGE_FRACTION:
            picked.append(i)
            prev = cur
    if picked[-1] != last:
        picked.append(last)  # the final state shows the showdown / pot award
    if len(picked) > MAX_HAND_FRAMES:
        # Too many: a long hand, or the pulsing "your turn" glow changing every frame. Keep the
        # last change in each equal slice of time, so no street (or the showdown) is thinned
        # away. The slices are as fine as the limit allows: only slices with a change in them
        # count, so a table sitting idle after the hand doesn't use the limit up.
        changed = np.array(picked)
        slices = used = 0
        for n in range(MAX_HAND_FRAMES, len(grey) + 1):
            now = len(np.unique(changed * n // len(grey)))
            if used < now <= MAX_HAND_FRAMES:
                slices, used = n, now
            if used == MAX_HAND_FRAMES:
                break
        picked = sorted({i * slices // len(grey): i for i in picked}.values())
    return [first + i for i in picked]


# ---------------------------------------------------------------- Omaha hand names

RANKS = "23456789TJQKA"
SINGULAR = dict(
    zip(
        RANKS,
        "Deuce Three Four Five Six Seven Eight Nine Ten Jack Queen King Ace".split(),
        strict=False,
    )
)
PLURAL = {r: n + ("es" if n == "Six" else "s") for r, n in SINGULAR.items()}


def score(five: tuple[str, ...]) -> tuple:
    """Comparable score: (category, tiebreak ranks...). Higher is better."""
    values = sorted((RANKS.index(c[0]) for c in five), reverse=True)
    flush = len({c[1] for c in five}) == 1
    uniq = sorted(set(values), reverse=True)
    straight_high = None
    if len(uniq) == 5 and uniq[0] - uniq[4] == 4:
        straight_high = uniq[0]
    elif uniq == [12, 3, 2, 1, 0]:  # wheel
        straight_high = 3
    groups = sorted(Counter(values).items(), key=lambda kv: (kv[1], kv[0]), reverse=True)
    shape = [n for _, n in groups]
    ordered = [v for v, _ in groups]
    if straight_high is not None and flush:
        return (8, straight_high)
    if shape == [4, 1]:
        return (7, *ordered)
    if shape == [3, 2]:
        return (6, *ordered)
    if flush:
        return (5, *values)
    if straight_high is not None:
        return (4, straight_high)
    if shape == [3, 1, 1]:
        return (3, *ordered)
    if shape == [2, 2, 1]:
        return (2, *ordered)
    if shape == [2, 1, 1, 1]:
        return (1, *ordered)
    return (0, *values)


def best_omaha(hole: list[str], board: list[str]) -> tuple | None:
    """Omaha: exactly two hole cards with exactly three board cards."""
    if len(hole) < 2 or len(board) < 3:
        return None
    return max(score(h + b) for h in combinations(hole, 2) for b in combinations(board, 3))


def describe(s: tuple | None) -> str:
    if s is None:
        return ""
    cat, *r = s
    name = [RANKS[v] for v in r]
    low = RANKS[r[0] - 4] if cat in (4, 8) and r[0] != 3 else "A"
    return {
        8: lambda: f"a straight flush, {SINGULAR[low]} to {SINGULAR[name[0]]}",
        7: lambda: f"four of a kind, {PLURAL[name[0]]}",
        6: lambda: f"a full house, {PLURAL[name[0]]} full of {PLURAL[name[1]]}",
        5: lambda: f"a flush, {SINGULAR[name[0]]} high",
        4: lambda: f"a straight, {SINGULAR[low]} to {SINGULAR[name[0]]}",
        3: lambda: f"three of a kind, {PLURAL[name[0]]}",
        2: lambda: f"two pairs, {PLURAL[name[0]]} and {PLURAL[name[1]]}",
        1: lambda: f"a pair of {PLURAL[name[0]]}",
        0: lambda: f"high card {SINGULAR[name[0]]}",
    }[cat]()


# ---------------------------------------------------------------- hand history text


def card(c: str) -> str:
    c = c.strip().replace("10", "T")
    return c[:-1].upper() + c[-1:].lower()


def money(chips: float) -> str:
    return f"{CURRENCY}{chips:.2f}"


def stamp(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y/%m/%d %H:%M:%S GMT")


def format_hand(
    hand: HandRead,
    hand_id: int,
    table: str,
    started: datetime,
    ended: datetime,
    hero: str | None = None,
    dealt_to: bool = True,
) -> tuple[str, list[str]]:
    """GTO Wizard hand history text, plus the reasons (if any) it shouldn't be trusted."""
    problems: list[str] = []
    cut_off: list[str] = []  # the recording missed part of the hand
    if not hand.players:
        return "", ["no players read"]
    bb = hand.big_blind_chips or 1.0

    def chips(x_bb: float) -> float:
        return round(x_bb * bb, 2)

    seated = [p.name for p in hand.players]

    def name(n: str) -> str:  # vision can garble a character of a name between frames
        if n in seated:
            return n
        close = difflib.get_close_matches(n, seated, n=1, cutoff=0.6)
        if not close:
            problems.append(f"action by a player who isn't seated: {n!r}")
        return close[0] if close else n

    for p in hand.players:
        p.hole_cards = [card(c) for c in p.hole_cards]
    board = [card(c) for c in hand.board]
    seen = Counter(board + [c for p in hand.players for c in p.hole_cards])
    if dupes := [c for c, n in seen.items() if n > 1]:
        problems.append(f"card read twice: {' '.join(dupes)}")
    bad = [c for c in seen if not re.fullmatch(r"[2-9TJQKA][hdcs]", c)]
    if bad:
        problems.append(f"unreadable card: {' '.join(bad)}")
    if len(board) not in (0, 3, 4, 5):
        problems.append(f"board has {len(board)} cards")
    if len(seated) != len(set(seated)):
        problems.append("two players read with the same name")
    if not hand.starts_at_deal:
        cut_off.append("the recording starts partway through this hand")

    seat = {p.name: i for i, p in enumerate(hand.players, start=1)}
    stack = {p.name: chips(p.stack_bb) for p in hand.players}
    dealt_in = [p.name for p in hand.players if not p.sitting_out]
    button = next((p.name for p in hand.players if p.is_button), None)
    if button is None:
        problems.append("dealer button not found")
        button = seated[0]
    after_button = seated[seat[button] :] + seated[: seat[button]]  # small blind first

    # ---- header, seats, antes and blinds
    stakes = f"{money(hand.small_blind_chips)}/{money(hand.big_blind_chips)}"
    if hand.ante_chips:
        stakes += f" ante {money(hand.ante_chips)}"
    game = (
        "Omaha" if hand.hole_cards_per_player == 4 else f"{hand.hole_cards_per_player} Card Omaha"
    )
    lines = [
        f"Hand #{hand_id}: {game} Pot Limit ({stakes} {CURRENCY_CODE}) {stamp(started)}",
        f"Table '{table}' {hand.max_seats}-max Seat #{seat[button]} is the button",
    ]
    for p in hand.players:
        out = " out of hand" if p.sitting_out else ""
        lines.append(f"Seat {seat[p.name]}: {p.name} ({money(stack[p.name])} in chips){out}")

    pot = 0.0
    total_in = dict.fromkeys(seated, 0.0)
    street_in = dict.fromkeys(dealt_in, 0.0)
    if hand.ante_chips:
        for who in (n for n in after_button if n in street_in):
            lines.append(f"{who}: posts the ante {money(hand.ante_chips)}")
            total_in[who] += hand.ante_chips
            pot += hand.ante_chips
    roles: dict[str, str] = {}
    kinds = ["small_blind", "big_blind", "straddle"]
    for post in sorted(hand.posts, key=lambda p: kinds.index(p.kind)):
        who, amount = name(post.player), chips(post.amount_bb)
        label = post.kind.replace("_", " ")
        lines.append(f"{who}: posts {label} {money(amount)}")
        roles.setdefault(who, label)
        total_in[who] = total_in.get(who, 0) + amount
        street_in[who] = street_in.get(who, 0) + amount
    all_in = {who for who in dealt_in if stack[who] - total_in[who] < 0.011}  # on the ante or blind
    lines.append("*** HOLE CARDS ***")
    hero_name = hero or hand.hero
    hero_p = None
    if hero_name:
        match = (
            [hero_name] if hero_name in seated else difflib.get_close_matches(hero_name, seated, 1)
        )
        hero_p = next((p for p in hand.players if p.name in match), None)
        if hero_p is None:
            problems.append(f"hero {hero_name!r} is not at this table")
    if hero_p and not hero_p.sitting_out:
        if len(hero_p.hole_cards) != hand.hole_cards_per_player:
            problems.append(f"not all hole cards read for {hero_p.name}")
        if dealt_to and hero_p.hole_cards:
            lines.append(f"Dealt to {hero_p.name} [{' '.join(hero_p.hole_cards)}]")

    # ---- streets
    folded: dict[str, Street] = {}
    by_street: dict[str, list[Action]] = {s: [] for s in STREETS}
    for a in hand.actions:
        by_street[a.street].append(a)
    returned, returned_to = 0.0, None
    for street in STREETS:
        if street != "preflop":
            n = {"flop": 3, "turn": 4, "river": 5}[street]
            if len(board) < n:
                if by_street[street]:
                    problems.append(f"{street} action without a {street} card")
                break
            if sum(who not in folded for who in dealt_in) < 2:
                problems.append(f"board shows a {street} after everyone else folded")
            pot += sum(street_in.values())
            street_in = dict.fromkeys(street_in, 0.0)
            if street == "flop":
                lines.append(f"*** FLOP *** [{' '.join(board[:3])}]")
            else:
                lines.append(
                    f"*** {street.upper()} *** [{' '.join(board[: n - 1])}] [{board[n - 1]}]"
                )
        top = max(street_in.values(), default=0.0)
        for a in by_street[street]:
            who = name(a.player)
            if who in folded:
                problems.append(f"{street}: {who} acts after folding")
            if a.action == "fold":
                lines.append(f"{who}: folds")
                folded[who] = street
                continue
            if a.action == "check":
                lines.append(f"{who}: checks")
                continue
            before = street_in.get(who, 0.0)
            to = chips(a.to_bb)
            if a.action == "call" and not a.all_in:
                to = top  # a call matches the bet, whatever was read off the chips
            added = round(to - before, 2)
            if added <= 0:
                problems.append(f"{street}: {who} {a.action}s {money(to)}, not more than before")
                continue
            total_in[who] = round(total_in.get(who, 0) + added, 2)
            left = stack.get(who, 0) - total_in[who]
            if who in stack and left < -0.011:
                problems.append(
                    f"{street}: {who} puts in more than their {money(stack[who])} stack"
                )
            if a.all_in or abs(left) < 0.011:
                all_in.add(who)
            suffix = " and is all-in" if who in all_in else ""
            # The amounts decide the wording: an all-in for less than the bet is a call and one
            # for more is a raise, whichever tag the client showed.
            if to <= top + 0.001:
                if a.action != "call" and who not in all_in:
                    problems.append(
                        f"{street}: {who} raises to {money(to)}, not above the {money(top)} bet"
                    )
                lines.append(f"{who}: calls {money(added)}{suffix}")
            elif top == 0:
                lines.append(f"{who}: bets {money(added)}{suffix}")
            else:
                lines.append(f"{who}: raises {money(to - top)} to {money(to)}{suffix}")
            street_in[who] = to
            top = max(top, to)
        for who in dealt_in:  # a missed fold leaves a player in the hand without the chips
            if who not in folded and who not in all_in and street_in[who] < top - 0.001:
                problems.append(f"{street}: {who} neither calls nor folds")
        # Uncalled bet: the street's top bet beyond what anyone else put in. Checked on every
        # street, since after an all-in the later streets are dealt with no more betting.
        if street_in:
            leader = max(street_in, key=lambda k: street_in[k])
            second = max((v for k, v in street_in.items() if k != leader), default=0.0)
            if street_in[leader] - second > 0.001:
                returned, returned_to = round(street_in[leader] - second, 2), leader
                street_in[leader] = second
                total_in[leader] = round(total_in[leader] - returned, 2)
                lines.append(f"Uncalled bet ({money(returned)}) returned to {leader}")
    pot = round(pot + sum(street_in.values()), 2)
    live = [n for n in dealt_in if n not in folded]

    # ---- showdown and who collected
    won: dict[str, float] = {}
    for w in hand.winners:
        won[name(w.player)] = round(won.get(name(w.player), 0) + chips(w.amount_bb), 2)
    if len(live) == 1 and not won:
        won[live[0]] = pot
    if not won:
        cut_off.append("the recording ends before this hand does")
    # The client's win amount can include the winner's own uncalled bet coming back; a hand
    # history counts only the pot.
    if returned_to in won and sum(won.values()) > pot + 0.011:
        won[returned_to] = round(won[returned_to] - returned, 2)
    collected = round(sum(won.values()), 2)
    rake = round(pot - collected, 2)
    if won and not -0.011 <= rake <= pot * MAX_RAKE + 0.02:
        problems.append(
            f"the bets add up to a {money(pot)} pot but the winners collected {money(collected)}"
        )
    rake = max(rake, 0.0) if won else 0.0
    if loose := [n for n in won if n in folded]:
        problems.append(f"pot awarded to a player who folded: {', '.join(loose)}")

    for who, amount in won.items():  # nobody wins more than their own chips matched
        most = sum(min(v, total_in.get(who, 0)) for v in total_in.values())
        if amount > most + 0.011:
            problems.append(f"{who} collected {money(amount)} but could win at most {money(most)}")

    shown = [p for p in hand.players if p.hole_cards and p.name in live]
    showdown = bool(won) and len(live) > 1
    scores = {
        p.name: s for p in shown if not bad and (s := best_omaha(p.hole_cards, board)) is not None
    }
    made = {p.name: describe(scores.get(p.name)) for p in shown}
    if showdown and len(board) == 5:
        for who in won:
            better = [
                n for n, s in scores.items()
                if who in scores and s > scores[who] and total_in[n] >= total_in[who] - 0.011
            ]  # fmt: skip
            if better:
                problems.append(f"{who} is paid but {better[0]} shows a better hand")
    if showdown:
        if short := [p.name for p in shown if len(p.hole_cards) != hand.hole_cards_per_player]:
            problems.append(f"not all hole cards read for {', '.join(short)}")
        if unseen := [n for n in won if n not in made]:
            # Not wrong, just incomplete: the hand still imports, without the winner's cards.
            hand.uncertain.append(f"showdown cards not read for {', '.join(unseen)}")
        if shown:
            lines.append("*** SHOW DOWN ***")
        for p in shown:
            what = f" ({made[p.name]})" if made[p.name] else ""
            lines.append(f"{p.name}: shows [{' '.join(p.hole_cards)}]{what}")
    for who, amount in won.items():
        lines.append(f"{who} collected {money(amount)} from pot")

    # ---- summary
    lines += ["*** SUMMARY ***", f"Total pot {money(pot)} | Rake {money(rake)}"]
    if board:
        lines.append(f"Board [ {' '.join(board)} ]")
    lines.append(f"Game ended: {stamp(ended)}")
    where = {"preflop": "before Flop", "flop": "on the Flop", "turn": "on the Turn",
             "river": "on the River"}  # fmt: skip
    for p in hand.players:
        tags = ("(button) " if p.name == button else "") + (
            f"({roles[p.name]}) " if p.name in roles else ""
        )
        if p.sitting_out:
            result = "folded before Flop (didn't bet)"
        elif p.name in folded:
            result = f"folded {where[folded[p.name]]}"
        elif showdown and p in shown:
            result = f"showed [{' '.join(p.hole_cards)}]"
            if p.name in won:
                result += f" and won ({money(won[p.name])})"
                result += f" with {made[p.name]}" if made[p.name] else ""
        elif p.name in won:
            result = f"collected ({money(won[p.name])})"
        else:
            result = "mucked"
        lines.append(f"Seat {seat[p.name]}: {p.name} {tags}{result}")
    # Half a hand can't add up, so being cut off is the whole reason it is left out.
    return "\n".join(lines) + "\n", cut_off or problems


# ---------------------------------------------------------------- putting it together


def recording_start(video: Video) -> datetime:
    """OBS names recordings by their start time; otherwise use when the file was last written."""
    m = re.search(r"(\d{4})-(\d\d)-(\d\d)[ _T](\d\d)[-.:](\d\d)[-.:](\d\d)", video.path.name)
    if m:
        return datetime(*(int(g) for g in m.groups())).astimezone()
    written = datetime.fromtimestamp(video.path.stat().st_mtime).astimezone()
    return written - timedelta(seconds=video.duration)


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def grid_arg(text: str) -> str:
    if not re.fullmatch(r"[1-9]\d?x[1-9]\d?", text.lower()):
        raise argparse.ArgumentTypeError("write it as COLUMNSxROWS, for example 2x2")
    return text.lower()


def claim(work: Path, video: Video) -> None:
    """A work folder holds one recording's frames and reads. Another recording must not pick
    them up, and the folder is deleted after a clean run, so it must be this script's own."""
    tag = work / "recording.json"
    mine = json.dumps({"name": video.path.name, "bytes": video.path.stat().st_size})
    if tag.exists():
        fresh = tag.read_text(encoding="utf-8") == mine
    else:
        fresh = not any(work.iterdir())
    if not fresh:
        raise GiveUp(
            f"The folder {work} holds something else: the reads of another recording, or files "
            "this script didn't make. Delete it, or choose another folder with --work-dir, then "
            "run again."
        )
    tag.write_text(mine, encoding="utf-8")


@contextmanager
def workers(count: int):
    """A thread pool that drops its queued work once the run has failed or Ctrl-C was pressed."""
    pool = ThreadPoolExecutor(count)
    try:
        yield pool
    except BaseException as e:
        gave_up.append(e if isinstance(e, GiveUp) else GiveUp("stopped"))
        raise
    finally:
        pool.shutdown(cancel_futures=True)


def run() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("video", nargs="+", help="screen recording of the tables (mp4, mkv, mov...)")
    ap.add_argument("-o", "--output", type=Path, help="default: <video name>.gtow.txt")
    ap.add_argument("--hero", help="your screen name, if it isn't picked up from the table")
    ap.add_argument("--no-dealt-to", action="store_true", help="leave out the 'Dealt to' line")
    ap.add_argument("--grid", metavar="COLSxROWS", type=grid_arg, help="tables tile the whole "
                    "frame evenly, e.g. 2x2 or 1x1; skips asking Claude where the tables are")  # fmt: skip
    ap.add_argument("--backend", choices=["auto", "claude-code", "api"], default="auto")
    ap.add_argument("--jobs", type=int, default=4, help="Claude requests at once (default 4)")
    ap.add_argument("--work-dir", type=Path, help="where frames and Claude's raw reads are kept, "
                    "and kept afterwards. Default: <video name>.work beside the result, deleted "
                    "after a run that finished")  # fmt: skip
    args = ap.parse_args()

    video_path = Path(" ".join(args.video))  # a file name with spaces, typed without quotes
    if not video_path.is_file():
        raise GiveUp(
            f"There is no file called {video_path}. Check the name, or drag the recording onto "
            "this window to paste its full name."
        )
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise GiveUp(
                f"{tool} isn't installed, or this window was opened before it was. Install it as "
                "the README shows, open a new terminal window and run the same command again."
            )
    backend = pick_backend(args.backend)
    if backend == "claude-code" and not shutil.which("claude"):
        raise GiveUp("Claude Code isn't installed. Install it as the README shows, then run again.")
    output = args.output or video_path.with_suffix(".gtow.txt")
    skipped_path = output.with_name(
        output.name.removesuffix(".txt").removesuffix(".gtow") + ".skipped.txt"
    )
    work = args.work_dir or output.with_name(video_path.stem + ".work")
    try:  # find out now, not after an hour of reading, that the result can't be saved
        output.parent.mkdir(parents=True, exist_ok=True)
        tempfile.TemporaryFile(dir=output.parent).close()
        work.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise GiveUp(
            f"Can't save files in {output.parent} or {work} ({e.strerror}). Choose another place "
            "for the result with -o."
        ) from None

    video = probe(video_path)
    claim(work, video)
    t0 = recording_start(video)
    say(f"{video_path.name}: {video.duration:.0f}s, reading with {backend}")

    with workers(args.jobs) as pool:
        boxes = grid_tables(video, args.grid) if args.grid else locate_tables(video, work, backend)
        if not boxes:
            raise GiveUp(
                "No poker tables found in the recording. If the tables fill the screen in an even "
                "grid, add --grid 2x2 to the command (--grid 1x1 for a single table)."
            )
        say(f"{len(boxes)} table(s) found, cutting out their frames")
        layout = f"grid{args.grid}-" if args.grid else ""  # a --grid run cuts its own tables
        tables = list(pool.map(
            lambda nb: cut_table(video, nb[1], work / f"{layout}table{nb[0]}"),
            enumerate(boxes, start=1),
        ))  # fmt: skip
        windows = [(n, lo) for n, table in enumerate(tables) for lo in start_windows(table)]
        say(f"looking for where hands start ({len(windows)} request(s))")
        found = list(pool.map(lambda w: hand_starts(tables[w[0]], w[1], backend), windows))

        jobs: list[tuple[int, int, int]] = []  # (table number, first frame, last frame)
        lead = THUMB_EVERY  # the deal happened somewhere before the frame that showed it
        for n, table in enumerate(tables):
            starts = set().union(*(f for (t, _), f in zip(windows, found, strict=True) if t == n))
            # The recording may open right on a deal, so its first stretch is read too;
            # if that hand was already under way, the read says so and it is left out.
            begins = [0] + sorted(b for b in starts if b > lead)
            ends = begins[1:] + [table.count - 1]
            jobs += [
                (n + 1, max(0, b - lead), e)
                for b, e in zip(begins, ends, strict=True)
                if e - b >= 2 * FPS
            ]
        say(f"{len(jobs)} hand(s) to read")

        def read(job: tuple[int, int, int]) -> HandRead | Exception:
            n, first, last = job
            table = tables[n - 1]
            try:
                content = [
                    image_block(table.frame(i)) for i in keyframes(table.grey(first, last), first)
                ]
                content.append({"type": "text", "text": HAND_PROMPT})
                hand = ask(content, HandRead, backend, table.folder / f"hand-{first:05d}.json")
            except (ClaudeError, GiveUp) as e:
                return e
            say(f"  table {n} at {first / FPS:.0f}s: read")
            return hand

        # Each table's first stretch is read first: it shows which game the table plays, and
        # the rest of a table that isn't 4-card Omaha is not worth reading. A count read with
        # no cards in view is a guess, and doesn't decide it.
        opening = [job for job in jobs if job[1] == 0]
        reads = dict(zip(opening, pool.map(read, opening), strict=True))
        other_game = {
            job[0]: hand.hole_cards_per_player
            for job, hand in reads.items()
            if isinstance(hand, HandRead)
            and hand.hole_cards_per_player != 4
            and any(len(p.hole_cards) == hand.hole_cards_per_player for p in hand.players)
        }
        rest = [job for job in jobs if job[1] > 0 and job[0] not in other_game]
        reads |= zip(rest, pool.map(read, rest), strict=True)

    good: list[str] = []
    skipped: list[str] = []
    notes: list[str] = []
    unread = failed = 0
    for (n, first, last), hand in sorted(reads.items(), key=lambda jr: (jr[0][1], jr[0][0])):
        at = f"table {n} at {first / FPS:.0f}s"
        if isinstance(hand, GiveUp):
            unread += 1
            continue
        if isinstance(hand, Exception):
            failed += 1
            skipped.append(f"# {at}: could not be read ({hand})\n")
            continue
        began = t0 + timedelta(seconds=first / FPS)
        hand_id = int(began.timestamp()) * 10 + n
        title = (hand.table_title or "").split("|")[-1].strip().replace("'", "")
        try:
            text, problems = format_hand(
                hand,
                hand_id=hand_id,
                table=title or f"Table {n}",
                started=began,
                ended=t0 + timedelta(seconds=last / FPS),
                hero=args.hero,
                dealt_to=not args.no_dealt_to,
            )
        except Exception as e:  # noqa: BLE001  a read that makes no sense costs a hand, not the run
            text, problems = "", [f"the read could not be written out ({type(e).__name__}: {e})"]
        if hand.hole_cards_per_player != 4:
            problems.append(f"{hand.hole_cards_per_player}-card game, not 4-card PLO")
        if problems:
            skipped.append("".join(f"# {at}: {p}\n" for p in problems) + text)
        else:
            good.append(text)
            notes += [f"# Hand #{hand_id}, {at}: {note}\n" for note in hand.uncertain]
    left_out = len(skipped)
    for n, cards in sorted(other_game.items()):
        if more := sum(job[0] == n and job[1] > 0 for job in jobs):
            skipped.append(
                f"# table {n}: a {cards}-card game, so its other {more} hand(s) were not read\n"
            )
    if notes:
        skipped.append(
            "# The hands below were written to the import file, but Claude noted something it\n"
            "# worked out rather than saw, or could not read clearly. Check these first.\n"
            + "".join(notes)
        )

    output.write_text("\n\n".join(good), encoding="utf-8")
    skipped_path.write_text("\n\n".join(skipped) or "# No hands were left out.\n", encoding="utf-8")
    say(f"{len(good)} hand(s) written to {output}")
    say(f"{left_out} hand(s) left out; the reasons, and notes on the written hands, are in")
    say(f"  {skipped_path}")
    if gave_up:
        say(f"Stopped early with {unread} hand(s) still to read. {gave_up[0]}")
        return 1
    if failed:
        say(f"{failed} hand(s) got no usable answer. Run the same command again to retry them.")
        return 1
    if not args.work_dir:
        shutil.rmtree(work, ignore_errors=True)
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # a Windows console can't print every player name
    try:
        return run()
    except GiveUp as e:
        say(f"Stopped: {e}")
    except ClaudeError as e:
        say(f"Stopped: Claude gave no usable answer ({e}). Run the same command again to retry.")
    except subprocess.CalledProcessError as e:
        say(
            f"Stopped: {Path(e.cmd[0]).name} could not process the recording; its message is above."
        )
    except OSError as e:
        say(f"Stopped: {e}")
    except KeyboardInterrupt:
        say("Stopped. Run the same command again to carry on from here.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
