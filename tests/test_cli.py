from fpl.cli import chips_left, default_caution
from fpl.optimiser import CAUTION

CHIPS = [
    {"id": 1, "name": "wildcard", "start_event": 2, "stop_event": 19},
    {"id": 2, "name": "wildcard", "start_event": 20, "stop_event": 38},
    {"id": 3, "name": "3xc", "start_event": 1, "stop_event": 19},
]


def ids(used, gameweek):
    return [c["id"] for c in chips_left(CHIPS, used, gameweek)]


def test_playing_a_first_half_chip_leaves_the_second_half_one():
    assert ids([{"name": "wildcard", "event": 3}], 17) == [2, 3]


def test_unused_first_half_chips_expire_after_gw19():
    assert ids([], 19) == [1, 2, 3]
    assert ids([], 20) == [2]


def test_caution_follows_league_position():
    assert default_caution(941, [{"total": 1023}, {"total": 921}], 5) == 0
    assert default_caution(1030, [{"total": 1023}, {"total": 921}], 5) == CAUTION
    assert default_caution(941, [{"total": 1023}], None) == CAUTION  # no league chosen
