"""The masking guards: built once per process and read one text at a time."""

import copy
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


def test_two_messages_mask_with_one_language_model(db_session):
    """Built per request, the guards loaded the spaCy model again for every message."""
    from polgate.web.chat import build_anonymizer

    first = build_anonymizer(db_session).guards[-1]
    second = build_anonymizer(db_session).guards[-1]

    assert first is second
    assert type(first.guard).__name__ == "NerGuard"
