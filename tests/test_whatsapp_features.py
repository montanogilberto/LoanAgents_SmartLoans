"""The registry of the company agent: tools, menu, actions and evals all come from FEATURES."""
from pathlib import Path

import pytest

from agents.whatsapp_common.feature import menu_options
from agents.whatsapp_reservations.agent import ACTIONS, whatsapp_reservations_agent
from agents.whatsapp_reservations.conversation import MENU
from agents.whatsapp_reservations.features import FEATURES, SECTIONS
from agents.whatsapp_reservations.prompt import build_instruction
from retrieval.contracts import CONTRACTS

# Open chats keep an old menu: a number never changes its meaning and a retired one is never reused.
# Add new options at the end; when one is retired, move it to RETIRED.
MENU_NUMBERS = {1: "reservations", 2: "opening_hours", 3: "promotions", 4: "business_info",
                5: "reward_points", 6: "handoff", 7: "client_qr"}
RETIRED: set[int] = set()


def test_menu_numbers_keep_their_meaning():
    now = {f.menu.number: f.key for f in FEATURES if f.menu}
    assert len(now) == sum(bool(f.menu) for f in FEATURES), "two features share a number"
    assert now == MENU_NUMBERS and not RETIRED & set(now)


def test_menu_and_number_map_come_from_the_same_data():
    text = " ".join(build_instruction(1008).split())
    assert MENU in build_instruction(1008)
    for option in menu_options(FEATURES):
        assert f"{option.number}\ufe0f\u20e3 {option.label}" in MENU
        assert f"{option.number} {option.hint}" in text
    assert "a bare number 1–7 (" in text


def test_every_feature_is_in_the_prompt_once():
    assert len({f.key for f in FEATURES}) == len(FEATURES)
    assert {f.key for f in SECTIONS} == {f.key for f in FEATURES if f.section}
    text = build_instruction(1008)
    for f in FEATURES:
        assert f.facts or f.section, f.key
        for part in (f.summary and f"\n- {f.summary}", f.facts, f.section):
            assert not part or text.count(part) == 1, f.key
    assert "<<" not in text


def test_tools_and_actions_come_from_the_features():
    names = [t.name for t in whatsapp_reservations_agent.tools]
    assert names == [t.__name__ for f in FEATURES for t in f.tools] + ["propose_action"]
    assert ACTIONS == {"CREATE_RESERVATION", "REQUEST_HUMAN", "SEND_CLIENT_QR"}   # a new one is a decision
    assert ACTIONS <= set(CONTRACTS)


@pytest.mark.parametrize("key", [f.key for f in FEATURES])
def test_every_feature_has_evals(key):
    assert (Path(__file__).parent.parent / "evals" / "whatsapp" / f"{key}.yaml").exists()
