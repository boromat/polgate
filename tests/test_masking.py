"""The masking guards: built once per process, read one at a time, the arbiter when it can."""

import copy
import logging
import threading
import time

import pytest
from polanon import Guard
from polanon.types import Span

from polgate import masking
from polgate.config import Settings


@pytest.fixture(autouse=True)
def fresh_guards():
    """Every test starts without shared guards and leaves none built by a stand-in behind."""
    masking._built.cache_clear()
    yield
    masking._built.cache_clear()


def _settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


class _Recording(Guard):
    """A guard that counts how many threads are inside it at once."""

    name = "recording"

    def __init__(self) -> None:
        self.inside = 0
        self.most = 0
        self._count = threading.Lock()

    def detect(self, text: str, enabled: set[str]) -> list[Span]:
        with self._count:
            self.inside += 1
            self.most = max(self.most, self.inside)
        time.sleep(0.02)
        with self._count:
            self.inside -= 1
        return []


class _Reviewing(_Recording):
    """A guard with a review step, as the NER guard's ML filter has."""

    def __init__(self) -> None:
        super().__init__()
        self.lock_was_free = None

    def _review(self, text: str, spans: list[Span], others: list[Span]) -> list[Span]:
        free = []
        probe = threading.Thread(target=lambda: free.append(masking._LOCK.acquire(blocking=False)))
        probe.start()
        probe.join()
        if free[0]:
            masking._LOCK.release()
        self.lock_was_free = free[0]
        return spans


def test_the_guards_are_built_once_for_a_policy():
    settings = _settings()

    first = masking.guards(["Projekt Kwiatek"], settings)
    second = masking.guards(["Projekt Kwiatek"], settings)

    assert first is not second
    assert all(a is b for a, b in zip(first, second, strict=True))


def test_a_policy_with_another_denylist_builds_the_guards_again():
    settings = _settings()

    first = masking.guards(["Projekt Kwiatek"], settings)
    second = masking.guards(["Projekt Kwiatek", "Projekt Bratek"], settings)

    assert first[-1] is not second[-1]


def test_a_guard_added_to_one_list_does_not_reach_the_next():
    settings = _settings()

    first = masking.guards([], settings)
    first.append(_Recording())

    assert len(masking.guards([], settings)) == len(first) - 1


def test_two_threads_never_read_with_shared_guards_at_once():
    """The spaCy model is not shared safely between threads, and polanon masks in a thread."""
    inner = _Recording()
    guard = masking.OneAtATime(inner)

    threads = [threading.Thread(target=guard.detect, args=("tekst", set())) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert inner.most == 1


def test_a_guards_review_runs_under_the_lock_too():
    inner = _Reviewing()
    guard = masking.OneAtATime(inner)

    review = getattr(guard, "_review", None)
    assert review is not None
    assert review("tekst", [], []) == []
    assert inner.lock_was_free is False


def test_a_guard_without_a_review_offers_none():
    """polanon asks with getattr(guard, "_review", None); a guard without one must say so."""
    guard = masking.OneAtATime(_Recording())

    assert getattr(guard, "_review", None) is None
    assert guard.name == "recording"
    assert guard.entity_types == frozenset()


def test_a_shared_guard_hands_on_what_else_polanon_reads_from_it():
    inner = _Recording()
    inner.cache_texts = 7

    assert masking.OneAtATime(inner).cache_texts == 7


def test_a_shared_guard_can_be_copied_without_looking_for_itself_forever():
    """A copy is made before its attributes are set, and asks for them on the way."""
    guard = masking.OneAtATime(_Recording())

    assert copy.copy(guard).detect("tekst", set()) == []


def test_the_arbiter_is_not_asked_for_by_default():
    assert masking.arbiter_problem(_settings()) is None


def test_the_arbiter_with_another_spacy_model_is_a_problem():
    settings = _settings(arbiter=True, spacy_model="pl_core_news_lg")

    assert masking.arbiter_problem(settings) == "model"


def test_the_arbiter_without_its_packages_or_export_is_a_problem(monkeypatch):
    monkeypatch.setattr(masking, "arbiter_available", lambda directory: False)

    assert masking.arbiter_problem(_settings(arbiter=True)) == "missing"


def test_the_arbiter_that_can_run_is_no_problem(monkeypatch):
    asked: list[object] = []

    def available(directory):
        asked.append(directory)
        return True

    monkeypatch.setattr(masking, "arbiter_available", available)

    assert masking.arbiter_problem(_settings(arbiter=True, fastpdn_dir="/models/fastpdn")) is None
    assert asked == ["/models/fastpdn"]


def test_the_arbiter_that_can_run_masks_with_the_export_given(monkeypatch):
    built: list[dict] = []

    def fake_guards(**kwargs):
        built.append(kwargs)
        return [_Recording()]

    monkeypatch.setattr(masking, "arbiter_available", lambda directory: True)
    monkeypatch.setattr(masking, "default_guards", fake_guards)

    masking.guards([], _settings(arbiter=True, fastpdn_dir="/models/fastpdn"))

    assert built[0]["arbiter"] is True
    assert built[0]["fastpdn_dir"] == "/models/fastpdn"


def test_an_arbiter_that_cannot_run_leaves_the_spacy_guard_and_says_why(monkeypatch, caplog):
    built: list[dict] = []

    def fake_guards(**kwargs):
        built.append(kwargs)
        return [_Recording()]

    monkeypatch.setattr(masking, "arbiter_available", lambda directory: False)
    monkeypatch.setattr(masking, "default_guards", fake_guards)

    with caplog.at_level(logging.WARNING, logger="polgate.masking"):
        masking.guards(["Projekt Kwiatek"], _settings(arbiter=True))

    assert built[0]["arbiter"] is False
    assert built[0]["with_ner"] is True
    assert built[0]["fastpdn_dir"] is None
    assert "cannot mask (missing)" in caplog.text
    assert "Projekt Kwiatek" not in caplog.text


def test_two_messages_mask_with_one_language_model(db_session):
    """Built per request, the guards loaded the spaCy model again for every message."""
    from polgate.web.chat import build_anonymizer

    first = build_anonymizer(db_session).guards[-1]
    second = build_anonymizer(db_session).guards[-1]

    assert first is second
    assert type(first.guard).__name__ == "NerGuard"


def test_the_dashboard_says_why_the_arbiter_asked_for_does_not_mask(admin_client, monkeypatch):
    from polgate.config import get_settings

    monkeypatch.setattr(get_settings(), "arbiter", True)
    monkeypatch.setattr(masking, "arbiter_available", lambda directory: False)

    page = admin_client.get("/admin").text

    assert "brakuje pakietu polanon[arbiter]" in page
    assert "Arbiter FastPDN: włączony" not in page


def test_the_dashboard_says_when_the_arbiter_masks(admin_client, monkeypatch):
    from polgate.config import get_settings

    monkeypatch.setattr(get_settings(), "arbiter", True)
    monkeypatch.setattr(masking, "arbiter_available", lambda directory: True)

    page = admin_client.get("/admin").text

    assert "Arbiter FastPDN: włączony" in page
    assert "brakuje pakietu" not in page


def test_the_dashboard_says_nothing_of_an_arbiter_nobody_asked_for(admin_client):
    page = admin_client.get("/admin").text

    assert "Arbiter FastPDN" not in page
    assert "ARBITER" not in page
