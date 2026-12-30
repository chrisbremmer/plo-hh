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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, ValidationError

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
        return answer.model_validate_json(cache.read_text())
    last: Exception | None = None
    for _ in range(2):  # a schema miss or a garbled reply is worth one more try
        try:
            call = ask_claude_code if backend == "claude-code" else ask_api
            result = call(content, answer)
            cache.write_text(result.model_dump_json(indent=2))
            return result
        except (RuntimeError, ValidationError, ValueError) as e:
            last = e
    raise RuntimeError(f"{cache.stem}: {last}")


def ask_api[T: BaseModel](content: list[dict], answer: type[T]) -> T:
    import anthropic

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
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise RuntimeError(f"no usable answer (stop_reason={response.stop_reason})")
    return response.parsed_output


def ask_claude_code[T: BaseModel](content: list[dict], answer: type[T]) -> T:
    """Headless Claude Code with images over stream-json; uses the signed-in subscription."""
    message = {"type": "user", "message": {"role": "user", "content": content}}
    cmd = [
        "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--json-schema", json.dumps(answer.model_json_schema()),
        "--tools", "", "--no-session-persistence", "--model", CLAUDE_CODE_MODEL,
        "--system-prompt", SYSTEM,
    ]  # fmt: skip
    with tempfile.TemporaryDirectory() as cwd:  # keep any project instructions out of it
        proc = subprocess.run(
            cmd, input=json.dumps(message) + "\n", capture_output=True, text=True, cwd=cwd,
            timeout=900,
        )  # fmt: skip
    result = None
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
    if result is None:
        raise RuntimeError(f"claude -p produced no result: {proc.stderr.strip()[:300]}")
    if result.get("is_error") or result.get("structured_output") is None:
        raise RuntimeError(f"claude -p failed: {str(result.get('result'))[:300]}")
    return answer.model_validate(result["structured_output"])


# ---------------------------------------------------------------- video


@dataclass(frozen=True)
class Video:
    path: Path
    width: int
    height: int
    duration: float


def probe(path: Path) -> Video:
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
    count: int
    grey: np.ndarray  # count x H x W, for spotting changes

    def frame(self, i: int) -> Path:
        return self.folder / f"f{i + 1:05d}.jpg"

    def thumb(self, i: int) -> Path:
        return self.folder / f"t{i + 1:05d}.jpg"


def cut_table(video: Video, box: Box, folder: Path) -> TableFrames:
    """One ffmpeg pass: reading frames, thumbnails and tiny grey frames, all at FPS."""
    folder.mkdir(parents=True, exist_ok=True)
    gw, gh = GREY_SIZE
    raw = folder / "grey.raw"
    if not raw.exists():
        w, h = (box.x1 - box.x0) // 2 * 2, (box.y1 - box.y0) // 2 * 2
        graph = (
            f"[0:v]crop={w}:{h}:{box.x0}:{box.y0},fps={FPS},split=3[a][b][c];"
            f"[a]scale={READ_WIDTH}:-2:flags=lanczos[full];"
            f"[b]scale={THUMB_WIDTH}:-2[thumb];"
            f"[c]scale={gw}:{gh},format=gray[grey]"
        )
        tmp = folder / "grey.part"
        subprocess.run(
            [
                "ffmpeg", "-v", "error", "-y", "-i", str(video.path), "-filter_complex", graph,
                "-map", "[full]", "-q:v", "3", str(folder / "f%05d.jpg"),
                "-map", "[thumb]", "-q:v", "4", str(folder / "t%05d.jpg"),
                "-map", "[grey]", "-f", "rawvideo", str(tmp),
            ],
            check=True,
        )  # fmt: skip
        tmp.rename(raw)
    grey = np.fromfile(raw, np.uint8).reshape(-1, gh, gw)
    count = min(len(grey), len(list(folder.glob("f*.jpg"))))
    return TableFrames(folder, count, grey[:count])


def hand_starts(frames: TableFrames, backend: str) -> list[int]:
    """Frame indexes (at FPS) where a new hand begins on this table."""
    thumbs = list(range(0, frames.count, THUMB_EVERY))
    starts: set[int] = set()
    step = THUMBS_PER_CALL - 1  # windows share one frame, so a start on the seam isn't missed
    for n, lo in enumerate(range(0, max(len(thumbs) - 1, 1), step)):
        window = thumbs[lo : lo + THUMBS_PER_CALL]
        content: list[dict] = []
        for k, i in enumerate(window, start=lo):
            content += [{"type": "text", "text": f"Frame {k}"}, image_block(frames.thumb(i))]
        content.append({"type": "text", "text": STARTS_PROMPT.format(step=THUMB_EVERY / FPS)})
        found = ask(content, HandStarts, backend, frames.folder / f"starts-{n}.json")
        starts |= {thumbs[k] for k in found.new_hand_frames if lo < k < lo + len(window)}
    return sorted(starts)


def keyframes(frames: TableFrames, first: int, last: int) -> list[int]:
    """Frames in [first, last] where something on the table changed, at most MAX_HAND_FRAMES."""
    picked = [first]
    prev = frames.grey[first].astype(np.int16)
    for i in range(first + 1, last + 1):
        grey = frames.grey[i].astype(np.int16)
        if float((np.abs(grey - prev) > CHANGE_DELTA).mean()) > CHANGE_FRACTION:
            picked.append(i)
            prev = grey
    if picked[-1] != last:
        picked.append(last)  # the final state shows the showdown / pot award
    if len(picked) <= MAX_HAND_FRAMES:
        return picked
    # Too many: a long hand, or the pulsing "your turn" glow changing every frame. Keep the
    # last change in each equal slice of time, so no street (or the showdown) is thinned away.
    span = last - first + 1
    latest = {(i - first) * MAX_HAND_FRAMES // span: i for i in picked}
    return sorted(latest.values())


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
    if bad := [c for c in seen if not re.fullmatch(r"[2-9TJQKA][hdcs]", c)]:
        problems.append(f"unreadable card: {' '.join(bad)}")
    if len(board) not in (0, 3, 4, 5):
        problems.append(f"board has {len(board)} cards")
    if len(seated) != len(set(seated)):
        problems.append("two players read with the same name")
    if not hand.starts_at_deal:
        problems.append("the recording starts partway through this hand")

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
    lines.append("*** HOLE CARDS ***")
    hero_name = hero or hand.hero
    hero_p = next((p for p in hand.players if hero_name and p.name == name(hero_name)), None)
    if dealt_to and hero_p and hero_p.hole_cards:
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
            if left < -0.011:
                problems.append(
                    f"{street}: {who} puts in more than their {money(stack[who])} stack"
                )
            all_in = " and is all-in" if a.all_in or abs(left) < 0.011 else ""
            if a.action == "call":
                lines.append(f"{who}: calls {money(added)}{all_in}")
            elif a.action == "bet" and top == 0:
                lines.append(f"{who}: bets {money(added)}{all_in}")
            else:
                lines.append(f"{who}: raises {money(to - top)} to {money(to)}{all_in}")
            street_in[who] = to
            top = max(top, to)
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
        problems.append("the recording ends before this hand does")
    # The client's win amount can include the winner's own uncalled bet coming back; a hand
    # history counts only the pot.
    if returned_to in won and sum(won.values()) > pot + 0.011:
        won[returned_to] = round(won[returned_to] - returned, 2)
    collected = round(sum(won.values()), 2)
    rake = round(pot - collected, 2)
    if won and not -0.011 <= rake <= pot * 0.1 + 0.011:
        problems.append(
            f"the bets add up to a {money(pot)} pot but the winners collected {money(collected)}"
        )
    rake = max(rake, 0.0) if won else 0.0
    if loose := [n for n in won if n in folded]:
        problems.append(f"pot awarded to a player who folded: {', '.join(loose)}")

    shown = [p for p in hand.players if p.hole_cards and p.name in live]
    showdown = bool(won) and len(live) > 1
    made = {p.name: describe(best_omaha(p.hole_cards, board)) for p in shown}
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
    return "\n".join(lines) + "\n", problems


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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("video", type=Path, help="screen recording of the tables (mp4, mkv, mov...)")
    ap.add_argument("-o", "--output", type=Path, help="default: <video name>.gtow.txt")
    ap.add_argument("--hero", help="your screen name, if it isn't picked up from the table")
    ap.add_argument("--no-dealt-to", action="store_true", help="leave out the 'Dealt to' line")
    ap.add_argument("--grid", metavar="COLSxROWS", help="tables tile the whole frame evenly, "
                    "e.g. 2x2 or 1x1; skips asking Claude where the tables are")  # fmt: skip
    ap.add_argument("--backend", choices=["auto", "claude-code", "api"], default="auto")
    ap.add_argument("--jobs", type=int, default=4, help="Claude requests at once (default 4)")
    ap.add_argument("--work-dir", type=Path, help="keep frames and Claude's raw reads here; "
                    "a second run with the same folder reuses them")  # fmt: skip
    args = ap.parse_args()

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            ap.error(f"{tool} not found; install ffmpeg first (macOS: brew install ffmpeg)")
    if not args.video.is_file():
        ap.error(f"no such file: {args.video}")
    backend = pick_backend(args.backend)
    if backend == "claude-code" and not shutil.which("claude"):
        ap.error("claude not found; install Claude Code or use --backend api")
    output = args.output or args.video.with_suffix(".gtow.txt")
    skipped_path = output.with_name(
        output.name.removesuffix(".txt").removesuffix(".gtow") + ".skipped.txt"
    )

    with tempfile.TemporaryDirectory() as tmp:
        work = args.work_dir or Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        video = probe(args.video)
        t0 = recording_start(video)
        say(f"{args.video.name}: {video.duration:.0f}s, reading with {backend}")

        boxes = grid_tables(video, args.grid) if args.grid else locate_tables(video, work, backend)
        if not boxes:
            say("No poker tables found. Try --grid 1x1 (one table) or --grid 2x2.")
            return 1
        say(f"{len(boxes)} table(s) found")

        with ThreadPoolExecutor(args.jobs) as pool:
            tables = list(pool.map(
                lambda nb: cut_table(video, nb[1], work / f"table{nb[0]}"),
                enumerate(boxes, start=1),
            ))  # fmt: skip
            starts = list(pool.map(lambda t: hand_starts(t, backend), tables))

            jobs: list[tuple[int, int, int]] = []  # (table number, first frame, last frame)
            for n, (table, begins) in enumerate(zip(tables, starts, strict=False), start=1):
                lead = THUMB_EVERY  # the deal happened somewhere before the frame that showed it
                # The recording may open right on a deal, so its first stretch is read too;
                # if that hand was already under way, the read says so and it is left out.
                begins = [0] + [b for b in begins if b > lead]
                ends = begins[1:] + [table.count - 1]
                jobs += [
                    (n, max(0, b - lead), e)
                    for b, e in zip(begins, ends, strict=False)
                    if e - b >= 2 * FPS
                ]
            say(f"{len(jobs)} hand(s) to read")

            def read(job: tuple[int, int, int]) -> HandRead | Exception:
                n, first, last = job
                table = tables[n - 1]
                content = [image_block(table.frame(i)) for i in keyframes(table, first, last)]
                content.append({"type": "text", "text": HAND_PROMPT})
                try:
                    hand = ask(content, HandRead, backend, table.folder / f"hand-{first:05d}.json")
                except RuntimeError as e:
                    return e
                say(f"  table {n} at {first / FPS:.0f}s: read")
                return hand

            reads = list(pool.map(read, jobs))

    good: list[str] = []
    skipped: list[str] = []
    for (n, first, last), hand in sorted(
        zip(jobs, reads, strict=False), key=lambda jr: (jr[0][1], jr[0][0])
    ):
        at = f"table {n} at {first / FPS:.0f}s"
        if isinstance(hand, Exception):
            skipped.append(f"# {at}: could not be read ({hand})\n")
            continue
        began = t0 + timedelta(seconds=first / FPS)
        title = (hand.table_title or "").split("|")[-1].strip().replace("'", "")
        text, problems = format_hand(
            hand,
            hand_id=int(began.timestamp()) * 10 + n,
            table=title or f"Table {n}",
            started=began,
            ended=t0 + timedelta(seconds=last / FPS),
            hero=args.hero,
            dealt_to=not args.no_dealt_to,
        )
        if hand.hole_cards_per_player != 4:
            problems.append(f"{hand.hole_cards_per_player}-card game, not 4-card PLO")
        if problems:
            skipped.append("".join(f"# {at}: {p}\n" for p in problems) + text)
        else:
            good.append(text)
            for note in hand.uncertain:
                say(f"  note, {at}: {note}")

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n\n".join(good))
    say(f"{len(good)} hand(s) written to {output}")
    if skipped:
        skipped_path.write_text("\n\n".join(skipped))
        say(f"{len(skipped)} hand(s) left out, with reasons, in {skipped_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
