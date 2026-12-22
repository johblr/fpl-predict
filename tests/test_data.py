from datetime import UTC, datetime

from fpl import data

NOW = datetime(2026, 12, 22, tzinfo=UTC)
GWS = [
    {"id": 17, "deadline_time": "2026-12-26T11:00:00Z"},
    {"id": 18, "deadline_time": "2026-12-29T18:00:00Z"},
    {"id": 19, "deadline_time": "2027-01-01T18:30:00Z"},
]


def chances(status, chance, news=""):
    element = {"status": status, "chance_of_playing_next_round": chance, "news": news}
    return [round(c, 3) for c in data.availability(element, GWS, NOW).values()]


def test_availability():
    assert chances("a", None) == [1, 1, 1]
    assert chances("u", 0, "Has joined Juventus permanently") == [0, 0, 0]
    assert chances("d", 50, "Knock - 50% chance of playing") == [0.5, 0.75, 0.875]
    assert chances("i", 0, "Knee injury - Unknown return date") == [0, 0.1, 0.19]


def test_return_date_can_fall_in_the_next_year():
    assert chances("i", 0, "Knock - Expected back 01 Jan") == [0, 0, 1]
    assert chances("s", 0, "Suspended until 28 Dec") == [0, 1, 1]


def test_rows_drop_duplicates_and_work_out_teams():
    def raw(player, home, opponent):
        return {"element": player, "fixture": 5, "round": 1, "was_home": home,
                "opponent_team": opponent} | dict.fromkeys(data.STATS, "0")  # fmt: skip

    rows = data._rows([raw(1, "True", 8), raw(1, "True", 8), raw(2, "False", 7)])
    assert [(r["player"], r["home"], r["team"], r["opponent"]) for r in rows] == [
        (1, True, 7, 8),
        (2, False, 8, 7),
    ]


def test_current_season_ignores_matches_not_yet_played():
    def raw(player, fixture, home, opponent):
        return {"element": player, "fixture": fixture, "round": fixture, "was_home": home,
                "opponent_team": opponent} | dict.fromkeys(data.STATS, 0)  # fmt: skip

    class Client:
        def bootstrap(self):
            return {"elements": [{"id": 1, "element_type": 3, "team": 7},
                                 {"id": 2, "element_type": 4, "team": 8}]}  # fmt: skip

        def fixtures(self):
            return [{"id": 1, "finished_provisional": True}, {"id": 2, "finished_provisional": False}]

        def element_summary(self, player):
            home, opponent = (True, 8) if player == 1 else (False, 7)
            past = [{"season_name": s} | dict.fromkeys(data.STATS, n)
                    for n, s in enumerate(["2024/25", "2025/26"])]  # fmt: skip
            return {"history": [raw(player, 1, home, opponent), raw(player, 2, not home, opponent)],
                    "history_past": past if player == 1 else []}  # fmt: skip

    rows, players, priors = data.current_season(Client())
    assert {r["fixture"] for r in rows} == {1}
    assert players[2] == {"position": "FWD", "team": 8}
    assert priors.keys() == {1} and priors[1]["minutes"] == 1  # last season, not the one before
