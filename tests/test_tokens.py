"""The keys of a mapping, read for the type and the token they stand for."""

import pytest

from polgate.tokens import base_of, entity_type_of


@pytest.mark.parametrize(
    ("key", "entity_type"),
    [
        ("<OSOBA_1>", "PERSON"),
        ("<OSOBA_1:nazwisko>", "PERSON"),
        ("<PESEL_2>", "PESEL"),
        ("<OSOBA_123456789012>", "PERSON"),
        ("<KLIENT_1>", "UNKNOWN"),
        ("Kowalski", "UNKNOWN"),
    ],
)
def test_a_key_has_the_type_of_its_token_whatever_follows_its_colon(key, entity_type):
    assert entity_type_of(key) == entity_type


@pytest.mark.parametrize(
    ("key", "base"),
    [
        ("<OSOBA_1>", "<OSOBA_1>"),
        ("<OSOBA_1:nazwisko>", "<OSOBA_1>"),
        ("<OSOBA_123456789012>", "<OSOBA_123456789012>"),
        ("Kowalski", "Kowalski"),
    ],
)
def test_a_key_belongs_to_the_token_before_its_colon_and_any_other_to_itself(key, base):
    assert base_of(key) == base
