"""Token highlighting: the one place where the hub deliberately emits markup of its own."""

import os
from datetime import UTC, datetime, timedelta, timezone

import pytest
from markupsafe import Markup

from polgate import rendering
from polgate.rendering import highlight_tokens, iso_utc


def test_a_static_asset_url_changes_when_the_file_does(tmp_path, monkeypatch):
    """A cached app.js outlived an upgrade and Enter stopped sending messages."""
    asset = tmp_path / "app.js"
    asset.write_text("one", encoding="utf-8")
    monkeypatch.setattr(rendering, "STATIC_DIR", tmp_path)
    first = rendering.asset_url("app.js")
    os.utime(asset, ns=(1_000_000_000, 2_000_000_000))
    assert first.startswith("/static/app.js?v=")
    assert rendering.asset_url("app.js") != first


def test_a_zoneless_timestamp_from_the_database_is_marked_as_utc():
    """A browser reads a timestamp without a zone as local time and shows the wrong hour."""
    assert iso_utc(datetime(2026, 9, 10, 15, 23)) == "2026-09-10T15:23:00+00:00"


def test_a_timestamp_that_already_has_a_zone_is_left_as_it_is():
    warsaw = timezone(timedelta(hours=2))
    assert iso_utc(datetime(2026, 9, 10, 17, 23, tzinfo=warsaw)) == "2026-09-10T17:23:00+02:00"
    assert iso_utc(datetime(2026, 9, 10, 15, 23, tzinfo=UTC)).endswith("+00:00")


def test_tokens_are_wrapped_for_display():
    result = str(highlight_tokens("Witaj <OSOBA_1>"))
    assert result == 'Witaj <span class="token">&lt;OSOBA_1&gt;</span>'


def test_a_token_with_a_case_is_wrapped_whole():
    result = str(highlight_tokens("Panie <OSOBA_1:wołacz>!"))
    assert result == 'Panie <span class="token">&lt;OSOBA_1:wołacz&gt;</span>!'


def test_surrounding_text_is_escaped():
    result = str(highlight_tokens("<script>alert(1)</script> <OSOBA_1>"))
    assert "<script>" not in result
    assert "&lt;script&gt;" in result
    assert '<span class="token">' in result


def test_ampersands_and_quotes_are_escaped():
    assert "&amp;" in str(highlight_tokens("Kowalski & Syn"))


def test_text_without_tokens_is_returned_escaped_and_unwrapped():
    assert str(highlight_tokens("zwykły tekst")) == "zwykły tekst"


def test_result_is_markup_so_jinja_does_not_escape_it_again():
    assert isinstance(highlight_tokens("<OSOBA_1>"), Markup)


def test_every_token_in_a_long_text_is_wrapped():
    text = "<OSOBA_1> pisze do <FIRMA_2> w sprawie <PESEL_1>"
    assert str(highlight_tokens(text)).count('class="token"') == 3


def test_the_language_falls_back_through_query_cookie_account_and_default():
    """Four sources, in that order; anything unrecognised is skipped rather than trusted."""
    from types import SimpleNamespace

    from polgate.rendering import resolve_language

    def request(query=None, cookie=None, user_language=None):
        user = SimpleNamespace(language=user_language) if user_language else None
        return SimpleNamespace(
            query_params={"lang": query} if query else {},
            cookies={"lang": cookie} if cookie else {},
            state=SimpleNamespace(user=user),
        )

    assert resolve_language(request(query="en", cookie="pl", user_language="pl")) == "en"
    assert resolve_language(request(cookie="en", user_language="pl")) == "en"
    assert resolve_language(request(user_language="en")) == "en"
    assert resolve_language(request()) == "pl"
    assert resolve_language(request(query="de", cookie="kl")) == "pl"


def test_an_answer_in_markdown_is_rendered_as_markup():
    html = str(
        rendering.markdown("**Następne kroki:**\n- potwierdzić termin\n- przesłać dokumenty")
    )
    assert "<strong>Następne kroki:</strong>" in html
    assert "<li>potwierdzić termin</li>" in html


def test_raw_html_in_an_answer_is_escaped_not_rendered():
    html = str(rendering.markdown('<script>alert(1)</script> <img src="x" onerror="alert(1)">'))
    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;script&gt;" in html


def test_an_answer_cannot_load_a_picture_or_link_to_script():
    """A picture loads unasked, and its address could carry a restored value to its server."""
    html = str(rendering.markdown("![x](https://tracker.example/p?d=Jan) [a](javascript:alert(1))"))
    assert "<img" not in html
    assert 'href="javascript:' not in html


def test_a_link_in_an_answer_sends_no_referrer():
    html = str(rendering.markdown("[polityka](https://example.com/polityka)"))
    assert 'href="https://example.com/polityka"' in html
    assert 'rel="noopener noreferrer"' in html


def test_a_title_draws_its_tokens_as_bars_and_escapes_the_rest():
    html = str(rendering.redacted("Pismo <b> dla <OSOBA_1:wołacz>"))
    assert html == 'Pismo &lt;b&gt; dla <span class="redacted" aria-hidden="true"></span>'
    assert rendering.redacted_plain("Dla <OSOBA_1>") == "Dla \u25ae"


def test_a_title_draws_a_token_holding_a_masked_name_as_one_bar():
    """polanon masks a name typed after a token's colon as <OSOBA_1:<OSOBA_2>>."""
    bar = '<span class="redacted" aria-hidden="true"></span>'

    html = str(rendering.redacted("Dla <OSOBA_1:<OSOBA_2>> i <OSOBA_3:<OSOBA_4:celownik>>"))

    assert html == f"Dla {bar} i {bar}"
    assert rendering.redacted_plain("<OSOBA_1:<OSOBA_2>>, pilne") == "\u25ae, pilne"


def test_a_preview_still_shows_the_frame_of_a_token_holding_a_masked_name():
    """The preview shows what the provider receives, so the frame around a token stays text."""
    html = str(rendering.highlight_tokens("Dla <OSOBA_1:<OSOBA_2>>"))
    assert html == 'Dla &lt;OSOBA_1:<span class="token">&lt;OSOBA_2&gt;</span>&gt;'


def test_every_entity_type_lands_in_exactly_one_group():
    from polanon.policy import ENTITY_TYPES

    groups = rendering.group_entities(list(ENTITY_TYPES))
    placed = [e for _, members in groups for e in members]
    assert sorted(placed) == sorted(ENTITY_TYPES)
    assert len(placed) == len(set(placed))


def test_a_type_no_group_names_goes_to_the_last_group_and_empty_groups_are_left_out():
    groups = rendering.group_entities(["PESEL", "NOWY_TYP"])
    assert groups == [
        ("entity_group.documents", ["PESEL"]),
        ("entity_group.other", ["NOWY_TYP"]),
    ]


#: The types polanon 0.5.0 adds, masked by default.
ADDED_IN_POLANON_0_5 = [
    "LAND_REGISTER",
    "PARCEL",
    "CASE_NUMBER",
    "COORDINATES",
    "KSEF",
    "CASE_REFERENCE",
]


@pytest.mark.parametrize("language", ["pl", "en"])
def test_the_types_polanon_0_5_adds_are_named_in_both_languages(language):
    from polgate.i18n import translator

    t = translator(language)
    names = [t(rendering.ENTITY_LABELS[e]) for e in ADDED_IN_POLANON_0_5]
    assert all(not name.startswith("entity.") for name in names)
    assert len(set(names)) == len(names)


def test_the_types_polanon_0_5_adds_sit_in_groups_of_their_kind():
    assert rendering.group_entities(ADDED_IN_POLANON_0_5) == [
        ("entity_group.people", ["COORDINATES"]),
        ("entity_group.cases", ["CASE_NUMBER", "CASE_REFERENCE", "LAND_REGISTER", "PARCEL"]),
        ("entity_group.money", ["KSEF"]),
    ]


#: The types polanon 0.6.0 adds; it masks the first three by default.
ADDED_IN_POLANON_0_6 = [
    "CONTRACT_NUMBER",
    "CUSTOMER_NUMBER",
    "DOCUMENT_NUMBER",
    "BUSINESS_DOCUMENT",
]


@pytest.mark.parametrize("language", ["pl", "en"])
def test_every_type_polanon_has_is_named_in_both_languages(language):
    from polanon.policy import ENTITY_TYPES

    from polgate.i18n import translator

    t = translator(language)
    names = [t(rendering.ENTITY_LABELS[e]) for e in ENTITY_TYPES]
    assert all(not name.startswith("entity.") for name in names)
    assert len(set(names)) == len(names)


def test_the_types_polanon_0_6_adds_sit_in_groups_of_their_kind():
    assert rendering.group_entities(ADDED_IN_POLANON_0_6) == [
        ("entity_group.documents", ["DOCUMENT_NUMBER", "CUSTOMER_NUMBER", "CONTRACT_NUMBER"]),
        ("entity_group.money", ["BUSINESS_DOCUMENT"]),
    ]
