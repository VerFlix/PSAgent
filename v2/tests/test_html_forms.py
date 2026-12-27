"""Die Hilfen aus `tests/html_forms.py`, auf denen andere Tests aufbauen."""

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path

from tests.html_forms import duplicate_ids, form_data

DOUBLE = '<label for="a">A</label><input id="a"><textarea id="a"></textarea><p id="b"></p>'


def double(request: HttpRequest) -> HttpResponse:
    return HttpResponse(DOUBLE)


urlpatterns = [path("doppelt/", double)]


def test_form_data_like_a_browser() -> None:
    html = """
    <form><input name="other" value="x"></form>
    <form>
      <input name="name" value="Gurt &amp; Helm"><input type="hidden" name="empty">
      <input type="checkbox" name="on" checked><input type="checkbox" name="off">
      <input type="radio" name="r" value="1"><input type="radio" name="r" value="2" checked>
      <textarea name="text">
Zeile</textarea><input name="locked" value="x" disabled><input type="file" name="file">
      <select name="size"><option value="S"></option><option value="M" selected></option></select>
      <button type="submit" name="go" value="1">Los</button>
    </form>"""

    assert form_data(html, "name") == {
        "name": ["Gurt & Helm"],
        "empty": [""],
        "on": ["on"],
        "r": ["2"],
        "text": ["Zeile"],
        "size": ["M"],
    }


def test_duplicate_ids_are_found() -> None:
    assert duplicate_ids(DOUBLE) == ["a"]
    assert duplicate_ids('<p id="a"></p><p id="b"></p>') == []


@override_settings(ROOT_URLCONF="tests.test_html_forms")
def test_every_page_in_the_tests_is_checked(client: Client) -> None:
    """Verbotener Fall zur Dauerprüfung in `tests/yubikey_client.py` (#267)."""
    with pytest.raises(AssertionError, match="doppelte id"):
        client.get("/doppelt/")
