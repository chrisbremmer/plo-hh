"""The formatter must reproduce a known-good GTO Wizard hand history exactly.

uv run --python 3.12 --with pytest --with numpy --with pydantic pytest
"""

from datetime import UTC, datetime

import numpy as np
import pytest

import plo_hh
from plo_hh import Action, HandRead, Player, Post, Winner, best_omaha, describe, format_hand

EXPECTED = """\
Hand #361725138: Omaha Pot Limit (€0.10/€0.25 ante €0.02 eur) 2026/01/11 21:43:09 GMT
Table 'PLO ₮25 VI' 7-max Seat #1 is the button
Seat 1: 321MeinsTV (€40.63 in chips)
Seat 2: Nkokordelis (€29.14 in chips)
Seat 3: OnlyFarm (€27.00 in chips)
Seat 4: CrackCowboys (€25.00 in chips) out of hand
Seat 5: okur (€25.00 in chips)
Seat 6: lightweight5412 (€4.09 in chips)
Nkokordelis: posts the ante €0.02
OnlyFarm: posts the ante €0.02
okur: posts the ante €0.02
lightweight5412: posts the ante €0.02
321MeinsTV: posts the ante €0.02
Nkokordelis: posts small blind €0.10
OnlyFarm: posts big blind €0.25
*** HOLE CARDS ***
okur: folds
lightweight5412: raises €0.60 to €0.85
321MeinsTV: calls €0.85
Nkokordelis: calls €0.75
OnlyFarm: folds
*** FLOP *** [Td 2s 7c]
Nkokordelis: checks
lightweight5412: bets €2.75
321MeinsTV: folds
Nkokordelis: raises €2.75 to €5.50
lightweight5412: calls €0.47 and is all-in
Uncalled bet (€2.28) returned to Nkokordelis
*** TURN *** [Td 2s 7c] [4h]
*** RIVER *** [Td 2s 7c 4h] [Jc]
*** SHOW DOWN ***
Nkokordelis: shows [Qd 9h 9c Jh] (a pair of Jacks)
lightweight5412: shows [Tc 3c 7h Ac] (two pairs, Tens and Sevens)
lightweight5412 collected €8.87 from pot
*** SUMMARY ***
Total pot €9.34 | Rake €0.47
Board [ Td 2s 7c 4h Jc ]
Game ended: 2026/01/11 21:43:47 GMT
Seat 1: 321MeinsTV (button) folded on the Flop
Seat 2: Nkokordelis (small blind) showed [Qd 9h 9c Jh]
Seat 3: OnlyFarm (big blind) folded before Flop
Seat 4: CrackCowboys folded before Flop (didn't bet)
Seat 5: okur folded before Flop
Seat 6: lightweight5412 showed [Tc 3c 7h Ac] and won (€8.87) with two pairs, Tens and Sevens
"""

BB = 0.25


def bb(chips: float) -> float:
    return chips / BB  # the client shows big blinds; the file is written in chips


def player(name, stack, button=False, out=False, cards=()):
    return Player(name=name, stack_bb=bb(stack), is_button=button, sitting_out=out,
                  hole_cards=list(cards))  # fmt: skip


def act(street, name, action, to=0.0, all_in=False):
    return Action(street=street, player=name, action=action, to_bb=bb(to), all_in=all_in)


def example() -> HandRead:
    return HandRead(
        table_title="PLO ₮25 VI", blinds_text="0.10/0.25 (0.02)", small_blind_chips=0.10,
        big_blind_chips=BB, ante_chips=0.02, hole_cards_per_player=4, max_seats=7, hero=None,
        players=[
            player("321MeinsTV", 40.63, button=True),
            player("Nkokordelis", 29.14, cards=["Qd", "9h", "9c", "Jh"]),
            player("OnlyFarm", 27.00),
            player("CrackCowboys", 25.00, out=True),
            player("okur", 25.00),
            player("lightweight5412", 4.09, cards=["Tc", "3c", "7h", "Ac"]),
        ],
        posts=[
            Post(player="OnlyFarm", kind="big_blind", amount_bb=bb(0.25)),
            Post(player="Nkokordelis", kind="small_blind", amount_bb=bb(0.10)),
        ],
        actions=[
            act("preflop", "okur", "fold"),
            act("preflop", "lightweight5412", "raise", 0.85),
            act("preflop", "321MeinsTV", "call", 0.85),
            act("preflop", "Nkokordelis", "call", 0.85),
            act("preflop", "OnlyFarm", "fold"),
            act("flop", "Nkokordelis", "check"),
            act("flop", "lightweight5412", "bet", 2.75),
            act("flop", "321MeinsTV", "fold"),
            act("flop", "Nkokordelis", "raise", 5.50),
            act("flop", "lightweight5412", "call", 3.22, all_in=True),
        ],
        board=["Td", "2s", "7c", "4h", "Jc"],
        winners=[Winner(player="lightweight5412", amount_bb=bb(8.87))],
        starts_at_deal=True, uncertain=[],
    )  # fmt: skip


def fmt(hand: HandRead, monkeypatch) -> tuple[str, list[str]]:
    monkeypatch.setattr(plo_hh, "CURRENCY", "€")
    monkeypatch.setattr(plo_hh, "CURRENCY_CODE", "eur")
    return format_hand(
        hand, hand_id=361725138, table="PLO ₮25 VI",
        started=datetime(2026, 1, 11, 21, 43, 9, tzinfo=UTC),
        ended=datetime(2026, 1, 11, 21, 43, 47, tzinfo=UTC),
    )  # fmt: skip


def test_reproduces_the_reference_hand(monkeypatch):
    text, problems = fmt(example(), monkeypatch)
    assert problems == []
    assert text == EXPECTED


def test_pot_that_does_not_add_up_is_flagged(monkeypatch):
    hand = example()
    hand.winners[0].amount_bb = bb(12.00)  # more than the bets put in
    _, problems = fmt(hand, monkeypatch)
    assert any("add up" in p for p in problems)


def test_unfinished_and_headless_hands_are_flagged(monkeypatch):
    hand = example()
    hand.winners, hand.starts_at_deal = [], False
    _, problems = fmt(hand, monkeypatch)
    assert any("ends before" in p for p in problems)
    assert any("partway" in p for p in problems)
    assert len(problems) == 2  # the sums that can't add up in half a hand aren't listed too


def test_duplicate_card_is_flagged(monkeypatch):
    hand = example()
    hand.board[4] = "Td"
    _, problems = fmt(hand, monkeypatch)
    assert any("twice" in p for p in problems)


def test_omaha_uses_exactly_two_hole_cards():
    board = ["Ah", "Kh", "Qh", "Jh", "2c"]
    # one heart is no flush and one ten is no straight: Omaha plays two hole cards, three board
    assert describe(best_omaha(["Th", "3c", "4d", "5s"], board)) == "high card Ace"
    assert describe(best_omaha(["Th", "Jd", "4d", "5s"], board)) == "a straight, Ten to Ace"
    assert describe(best_omaha(["9h", "3h", "4d", "5s"], board)) == "a flush, Ace high"
    wheel = best_omaha(["As", "4c", "8d", "8s"], ["2h", "3d", "5c", "Kh", "Qs"])
    assert describe(wheel) == "a straight, Ace to Five"


# ---------------------------------------------------------------- review findings
# Each test below failed before the review fixes. A bad read must come back as a reason, never a traceback,
# and a hand that cannot have happened must not reach the import file.


def test_action_by_an_unknown_player_is_a_reason_not_a_crash(monkeypatch):
    hand = example()
    hand.actions[2] = act("preflop", "Zzyzx_0000", "call", 0.85)  # nobody seated is close
    _, problems = fmt(hand, monkeypatch)
    assert any("isn't seated" in p for p in problems)


def test_unreadable_shown_card_is_a_reason_not_a_crash(monkeypatch):
    for bad in ("?", ""):
        hand = example()
        hand.players[1].hole_cards = ["Qd", "9h", bad, bad]
        _, problems = fmt(hand, monkeypatch)
        assert any("unreadable" in p for p in problems)


def test_read_with_no_players_is_a_reason_not_a_crash(monkeypatch):
    hand = example()
    hand.players = []
    _, problems = fmt(hand, monkeypatch)
    assert problems


def test_short_all_in_is_a_call_whatever_the_read_called_it(monkeypatch):
    hand = example()
    hand.actions[-1] = act("flop", "lightweight5412", "raise", 3.22, all_in=True)
    text, problems = fmt(hand, monkeypatch)
    assert problems == []
    assert text == EXPECTED  # not "raises €-2.28 to €3.22"


def test_all_in_over_the_bet_is_a_raise_whatever_the_read_called_it(monkeypatch):
    hand = example()
    hand.players[1].stack_bb = bb(0.02 + 0.85 + 5.50)  # Nkokordelis: the flop shove is her stack
    hand.actions[8] = act("flop", "Nkokordelis", "call", 5.50, all_in=True)
    text, _ = fmt(hand, monkeypatch)
    assert "Nkokordelis: raises €2.75 to €5.50 and is all-in" in text


def test_raise_that_does_not_top_the_bet_is_flagged(monkeypatch):
    hand = example()
    hand.actions[1] = act("preflop", "lightweight5412", "raise", 0.25)  # "raises €0.00 to €0.25"
    _, problems = fmt(hand, monkeypatch)
    assert any("raise" in p for p in problems)


def test_wrong_hero_name_is_one_clear_reason(monkeypatch):
    monkeypatch.setattr(plo_hh, "CURRENCY", "€")
    _, problems = format_hand(
        example(), hand_id=1, table="T", hero="NotAtTable",
        started=datetime(2026, 1, 11, tzinfo=UTC), ended=datetime(2026, 1, 11, tzinfo=UTC),
    )  # fmt: skip
    assert len(problems) == 1
    assert "hero" in problems[0].lower()


def test_hero_with_a_missing_hole_card_is_flagged(monkeypatch):
    hand = example()
    hand.hero = "okur"
    hand.players[4].hole_cards = ["Ah", "Kd", "2c"]  # written as "Dealt to okur [Ah Kd 2c]"
    _, problems = fmt(hand, monkeypatch)
    assert any("hole cards" in p for p in problems)


def test_player_who_neither_calls_nor_folds_is_flagged(monkeypatch):
    hand = example()
    del hand.actions[4]  # the big blind's fold was missed; he ends up "mucked" at showdown
    _, problems = fmt(hand, monkeypatch)
    assert any("OnlyFarm" in p for p in problems)


@pytest.mark.xfail(strict=True, reason="known gap, not fixed yet")
def test_sitting_out_player_who_acts_is_flagged(monkeypatch):
    hand = example()
    hand.actions.insert(0, act("preflop", "CrackCowboys", "call", 0.25))
    _, problems = fmt(hand, monkeypatch)
    assert any("CrackCowboys" in p for p in problems)


@pytest.mark.xfail(strict=True, reason="known gap, not fixed yet")
def test_blind_bigger_than_the_stack_is_flagged(monkeypatch):
    hand = example()
    hand.players[2].stack_bb = bb(0.10)  # OnlyFarm posts €0.02 + €0.25 from a €0.10 stack
    _, problems = fmt(hand, monkeypatch)
    assert any("stack" in p for p in problems)


def test_board_dealt_after_everyone_folded_is_flagged(monkeypatch):
    hand = example()
    hand.actions = [
        act("preflop", n, "fold") for n in ("okur", "lightweight5412", "321MeinsTV", "Nkokordelis")
    ]
    hand.winners, hand.board = [], ["Td", "2s", "7c"]  # the previous hand's flop, still on screen
    for p in hand.players:
        p.hole_cards = []
    _, problems = fmt(hand, monkeypatch)
    assert any("board" in p for p in problems)


def test_pot_awarded_to_the_worse_shown_hand_is_flagged(monkeypatch):
    hand = example()
    hand.winners = [Winner(player="Nkokordelis", amount_bb=bb(8.87))]  # a pair beats two pairs
    _, problems = fmt(hand, monkeypatch)
    assert any("Nkokordelis" in p for p in problems)


def test_short_stack_cannot_win_more_than_the_main_pot(monkeypatch):
    hand = example()
    hand.actions[7] = act("flop", "321MeinsTV", "call", 2.75)
    hand.actions.append(act("flop", "321MeinsTV", "call", 5.50))
    # €17.12 in the middle, but lightweight5412's €4.09 can only win the €12.56 main pot
    hand.winners = [Winner(player="lightweight5412", amount_bb=bb(16.50))]
    _, problems = fmt(hand, monkeypatch)
    assert any("lightweight5412" in p for p in problems)


def test_idle_stretch_does_not_starve_the_hand_of_frames():
    rng = np.random.default_rng(0)
    busy = rng.integers(0, 255, (100, 8, 8), dtype=np.uint8)  # a hand: every frame differs
    idle = np.repeat(busy[-1:], 2000, axis=0)  # then the table sits empty for 17 minutes
    picked = plo_hh.keyframes(np.concatenate([busy, idle]), first=10)
    assert len(picked) <= plo_hh.MAX_HAND_FRAMES
    assert picked[0] >= 10 and picked[-1] == 10 + 2099  # counted from `first`; the end is kept
    assert sum(i < 110 for i in picked) >= plo_hh.MAX_HAND_FRAMES - 2  # it used to keep 3


def test_short_hand_keeps_every_changed_frame():
    rng = np.random.default_rng(0)
    grey = rng.integers(0, 255, (30, 8, 8), dtype=np.uint8)
    assert plo_hh.keyframes(grey) == list(range(30))


def test_player_all_in_on_the_blind_owes_nothing_more(monkeypatch):
    hand = example()
    post = next(p for p in hand.posts if p.kind == "big_blind")
    seat = next(p for p in hand.players if p.name == post.player)
    seat.stack_bb = bb(hand.ante_chips) + post.amount_bb  # the ante and the blind are all of it
    hand.actions = [a for a in hand.actions if a.player != seat.name]
    _, problems = fmt(hand, monkeypatch)
    assert not any("neither calls nor folds" in p and seat.name in p for p in problems)


def test_failed_requests_are_sorted_into_stop_the_run_or_skip_the_hand():
    assert isinstance(plo_hh.failure("Invalid API key · Please run /login"), plo_hh.GiveUp)
    assert isinstance(plo_hh.failure("Claude AI usage limit reached|1767139200"), plo_hh.GiveUp)
    assert isinstance(plo_hh.failure("Prompt is too long"), plo_hh.ClaudeError)
    assert isinstance(plo_hh.failure("429 rate_limit_error: rate limit"), plo_hh.ClaudeError)
    assert "carry on" in str(plo_hh.failure("Claude AI usage limit reached"))


def test_hand_start_requests_overlap_by_one_thumbnail():
    frames = plo_hh.TableFrames(folder=None, count=plo_hh.THUMB_EVERY * 150)
    assert plo_hh.start_windows(frames) == [0, 59, 118]
    assert plo_hh.start_windows(plo_hh.TableFrames(folder=None, count=2)) == [0]
