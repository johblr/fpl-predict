from types import SimpleNamespace

import pytest
import requests

from fpl import quotes

ENZO = {"web_name": "Enzo", "first_name": "Enzo", "second_name": "Fernández", "scout_news_link": "https://club/n"}


def player(web_name, first="", second=""):
    return {"web_name": web_name, "first_name": first, "second_name": second}


@pytest.mark.parametrize(
    "page, who, expected",
    [
        ("<p>We won.</p><p>Gittens is a doubt. He ran.</p>", player("Gittens"), "Gittens is a doubt."),
        ("<p>Toth &amp; Eze have injuries.</p>", player("Tóth.A"), "Toth & Eze have injuries."),
        ("<p>Bruno Guimarães is fit.</p>", player("Bruno G.", "Bruno", "Guimarães"), "Bruno Guimarães is fit."),
        ("<head><title>Enzo injury news</title></head><h1>Enzo fit?</h1><p>Enzo is ill.</p>", ENZO, "Enzo is ill."),
        ("<p>Enzo Maresca says nobody is injured.</p>", ENZO, None),
        ("<p>Enzo Maresca says Enzo is injured.</p>", ENZO, "Enzo Maresca says Enzo is injured."),
        ("<p>Nico O’Reilly is fit.</p>", player("O'Reilly"), "Nico O’Reilly is fit."),
        ("<p>Jan Paul van Hecke is fit.</p>", player("Van Hecke"), "Jan Paul van Hecke is fit."),
        ("<p>Enzo scored.</p><script>Enzo injured.</script>", ENZO, None),
    ],
)  # fmt: skip
def test_finds_the_sentence_about_the_player(page, who, expected):
    assert quotes.find(page, who) == expected


def test_a_long_sentence_is_cut_around_the_name():
    quote = quotes.find("<p>" + "word " * 100 + "Enzo is injured" + " word" * 100 + "</p>", ENZO)
    assert "Enzo is injured" in quote and len(quote) < 320


def site(monkeypatch, robots, status=200):
    def get(url, headers, timeout):
        text = robots if url.endswith("robots.txt") else "<p>Enzo is injured.</p>"
        code = status if url.endswith("robots.txt") else 200
        response = requests.Response()
        response.status_code, response.url, response._content = code, url, text.encode()
        return response

    monkeypatch.setattr(quotes, "requests", SimpleNamespace(get=get, RequestException=requests.RequestException, Response=requests.Response))


def test_obeys_the_site_rules(monkeypatch):
    site(monkeypatch, "User-agent: *\nDisallow: /")
    assert quotes.club_quote(ENZO) is None
    site(monkeypatch, "", 404)
    assert quotes.club_quote(ENZO) == "Enzo is injured."
    site(monkeypatch, "", 503)
    assert quotes.club_quote(ENZO) is None
