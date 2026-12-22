import json
import stat

import pytest
import requests

from fpl import auth


class Response:
    def __init__(self, status_code, body):
        self.status_code, self.body = status_code, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.body


@pytest.fixture
def exchange(monkeypatch):
    """A fake token endpoint that, like FPL's, accepts each refresh token once."""
    sent = []

    def post(url, data, timeout):
        token = data["refresh_token"]
        if token in sent or token == "dead":
            return Response(400, {"error": "invalid_grant"})
        sent.append(token)
        n = len(sent)
        return Response(
            200, {"access_token": f"access{n}", "refresh_token": f"refresh{n}", "expires_in": 3600}
        )

    monkeypatch.setattr(auth.requests, "post", post)
    return sent


def expire(tmp_path):
    path = tmp_path / "token.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"expires_at": 0}))


def test_reuses_access_token_until_it_expires(tmp_path, exchange):
    assert auth.access_token(tmp_path, "seed") == "access1"
    assert auth.access_token(tmp_path, "seed") == "access1"
    assert exchange == ["seed"]


def test_spends_the_replacement_token_next(tmp_path, exchange):
    auth.access_token(tmp_path, "seed")
    expire(tmp_path)
    assert auth.access_token(tmp_path, "seed") == "access2"
    assert exchange == ["seed", "refresh1"]


def test_new_token_in_env_replaces_the_saved_login(tmp_path, exchange):
    auth.access_token(tmp_path, "seed")
    assert auth.access_token(tmp_path, "new-seed") == "access2"
    assert exchange == ["seed", "new-seed"]


def test_rejected_token_keeps_saved_login_and_stays_secret(tmp_path, exchange):
    auth.access_token(tmp_path, "seed")
    before = (tmp_path / "token.json").read_text()
    with pytest.raises(auth.AuthError) as error:
        auth.access_token(tmp_path, "dead")
    assert "dead" not in str(error.value)
    assert (tmp_path / "token.json").read_text() == before


def test_token_file_is_private(tmp_path, exchange):
    auth.access_token(tmp_path, "seed")
    assert stat.S_IMODE((tmp_path / "token.json").stat().st_mode) == 0o600
