import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from fpl import cli, notify
from fpl.auth import AuthError
from fpl.optimiser import Plan, Week

DEADLINE = datetime(2026, 12, 26, 11, tzinfo=UTC)
NAMES = ["Keeper", "Seller", "Buyer", "Star", "Benched"]


def advice():
    elements = {
        i: {"web_name": n, "element_type": 1 if i == 0 else 3, "news": "Knock" if i == 3 else ""}
        for i, n in enumerate(NAMES)
    }
    week = Week(17, [], [2], [1], 1, "bboost", [0, 2, 3], [4], 3, 2, 51.6)
    best = Plan([week], 0)
    return SimpleNamespace(
        best=best, untouched=best, chipless=best, alternative=best, caution=0, other_caution=0.05,
        active=None, free=0, expected={i: {17: float(i)} for i in elements}, elements=elements,
        ownership={1: 1.75, 3: 1.0}, managers=[{"entry_name": "Secret Rival"}], total=1,
    )  # fmt: skip


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the scheduled command at a time before the deadline; returns what was sent."""
    sent = []
    monkeypatch.setenv("NTFY_TOPIC", "t" * 32)
    monkeypatch.setattr(notify, "publish", lambda config, title, text, urgent=False: sent.append(title))
    monkeypatch.setattr(notify, "next_deadline", lambda client, now: (17, now + run.left))
    monkeypatch.setattr(cli, "sync", lambda *a: None)
    monkeypatch.setattr(cli, "advise", lambda *a: run.advise())

    def run(hours):
        run.left = timedelta(hours=hours)
        def bootstrap(max_age):
            if run.fpl_down:
                raise ConnectionError
            return {"elements": [e | {"id": i} for i, e in run.elements.items()]}

        client = SimpleNamespace(data_dir=tmp_path, bootstrap=bootstrap)
        cli.send(client, 1, None, if_due=True)
        return sent

    run.advise, run.sent, run.elements = advice, sent, advice().elements
    run.fpl_down = False
    return run


def test_sends_once_and_only_near_the_deadline(run):
    assert run(3.1) == []
    assert run(2.9) == ["GW17 plan: 52 points"]
    assert len(run(2)) == 1


def test_late_news_is_sent_once_and_only_for_planned_players(run):
    run(2.9)
    run.elements[1]["news"] = "Sold, so not in the plan"
    assert len(run(2)) == 1
    run.elements[2]["news"] = "Hamstring injury"
    run.elements[3]["news"] = ""
    assert run(1)[1:] == ["GW17 late news: Buyer, Star"]
    assert len(run(0.5)) == 2


def test_a_failed_late_check_warns_once_and_forgets_nothing(run):
    run(2.9)
    run.fpl_down = True
    for hours in (2.4, 1.9):
        with pytest.raises(ConnectionError):
            run(hours)
    assert run.sent[1:] == ["GW17: late news not checked"]
    run.fpl_down = False
    run.elements[2]["news"] = "Hamstring injury"
    assert run(1.4)[2:] == ["GW17 late news: Buyer"]
    run.fpl_down = True
    with pytest.raises(ConnectionError):
        run(0.9)
    assert len(run.sent) == 3


def test_an_interrupted_save_keeps_the_old_record(tmp_path, monkeypatch):
    notify.mark(tmp_path, 17, "sent")

    def power_cut(state, file):
        raise OSError

    monkeypatch.setattr(json, "dump", power_cut)
    with pytest.raises(OSError):
        notify.mark(tmp_path, 17, "failed")
    assert notify.last_result(tmp_path, 17) == "sent"


def test_reads_records_saved_before_warnings_existed(run, tmp_path):
    old = {"17": {"result": "sent", "news": {"2": ["", None]}}}
    (tmp_path / "notified.json").write_text(json.dumps(old))
    run.elements[2]["news"] = "Hamstring injury"
    run(2)
    assert run(1.5) == ["GW17 late news: Buyer"]


def test_late_news_quotes_only_a_new_club_page(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "club_quote", lambda player: "He is out.")
    old = {i: {"web_name": f"P{i}", "news": "", "scout_news_link": "https://a"} for i in (1, 2)}
    notify.mark(tmp_path, 17, "sent", notify.squad_news([1, 2], old))
    new = {i: old[i] | {"news": "Knock", "scout_news_link": link}
           for i, link in ((1, "https://a"), (2, "https://b"))}  # fmt: skip
    (_, text), _ = notify.late_news(tmp_path, 17, DEADLINE, new)
    assert text.startswith('P1: Knock\nhttps://a\n\nP2: Knock\n"He is out."\nhttps://b')


def test_failure_alerts_once_then_recovers(run):
    def broken():
        raise AuthError("team 123")

    run.advise = broken
    for hours in (2.9, 2.4):
        with pytest.raises(AuthError):
            run(hours)
    assert run.sent == ["GW17: no plan yet"]
    run.advise = advice
    assert run(1.9)[1:] == ["GW17 plan: 52 points"]


def test_message_has_the_plan_but_no_private_details():
    title, text = notify.message(advice(), DEADLINE)
    assert title == "GW17 plan: 52 points"
    for part in ("CHIP: bboost", "HITS: -4", "MID: Seller -> Buyer (+1.0", "Captain: Star, vice Buyer",
                 "Star: Knock", "popular with rivals: Seller 175%", "Safer option"):  # fmt: skip
        assert part in text
    assert "Secret Rival" not in text
    assert "123" not in notify.failure(AuthError("team 123"), 17)[1]


def test_rejects_a_guessable_topic(monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "fpl")
    with pytest.raises(RuntimeError, match="random"):
        notify.Config.from_env()


def test_next_deadline_skips_past_ones():
    events = [{"id": 16, "deadline_time": "2026-12-19T11:00:00Z"},
              {"id": 17, "deadline_time": "2026-12-26T11:00:00Z"}]  # fmt: skip
    client = SimpleNamespace(bootstrap=lambda max_age: {"events": events})
    assert notify.next_deadline(client, DEADLINE - timedelta(days=1)) == (17, DEADLINE)
    with pytest.raises(RuntimeError):
        notify.next_deadline(client, DEADLINE)


def test_long_messages_stay_under_the_limit(monkeypatch):
    posts = []
    monkeypatch.setattr(
        notify.requests, "post",
        lambda url, json, timeout: posts.append(json) or SimpleNamespace(raise_for_status=lambda: None),
    )  # fmt: skip
    notify.publish(notify.Config("https://ntfy.example", "t" * 32), "T", "é" * 5000)
    assert len(posts[0]["message"].encode()) <= 4096
