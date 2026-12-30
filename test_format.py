"""The formatter must reproduce a known-good GTO Wizard hand history exactly.

uv run --with pytest --with numpy --with pydantic pytest
"""

from datetime import UTC, datetime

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
