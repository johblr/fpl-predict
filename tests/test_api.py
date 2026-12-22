import json

import pytest
import requests

from fpl import api


class Response:
    def __init__(self, body, status_code=200):
        self.content, self.status_code = json.dumps(body).encode(), status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return json.loads(self.content)


@pytest.fixture
def client(tmp_path, monkeypatch):
    client = api.Client(tmp_path / "data", "seed")
    client.calls = []
    client.reply = lambda: Response({"n": len(client.calls)})

    def get(url, **kwargs):
        client.calls.append((url, kwargs))
        return client.reply()

    clock = [1_000_000.0]
    client.advance = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    monkeypatch.setattr(client.session, "get", get)
    monkeypatch.setattr(api.time, "time", lambda: clock[0])
    monkeypatch.setattr(api.time, "sleep", lambda _: None)
    monkeypatch.setattr(api, "access_token", lambda data_dir, seed: "access")
    return client


def stored(client, path):
    return client.db.execute("SELECT count(*) FROM responses WHERE path = ?", (path,)).fetchone()[0]


def test_serves_from_cache_until_stale(client):
    assert client.fixtures() == {"n": 1}
    client.advance(api.HOUR - 1)
    assert client.fixtures() == {"n": 1}
    client.advance(1)
    assert client.fixtures() == {"n": 2}


def test_keeps_every_bootstrap_but_only_the_latest_of_the_rest(client):
    for _ in range(3):
        client.bootstrap()
        client.fixtures()
        client.advance(api.HOUR)
    assert stored(client, "bootstrap-static/") == 3
    assert stored(client, "fixtures/") == 1


def test_failed_refresh_raises_and_keeps_the_old_copy(client):
    client.fixtures()
    client.advance(api.HOUR)
    client.reply = lambda: Response({}, 503)
    with pytest.raises(requests.HTTPError):
        client.fixtures()
    assert stored(client, "fixtures/") == 1


def test_my_team_sends_the_token_and_is_never_stored(client):
    client.my_team(7)
    client.my_team(7)
    assert len(client.calls) == 2
    url, kwargs = client.calls[0]
    assert url == "https://fantasy.premierleague.com/api/my-team/7/"
    assert kwargs["headers"] == {"X-API-Authorization": "Bearer access"}
    assert stored(client, "my-team/7/") == 0


def test_my_team_refusal_is_an_auth_error(client):
    client.reply = lambda: Response({}, 403)
    with pytest.raises(api.AuthError):
        client.my_team(7)
