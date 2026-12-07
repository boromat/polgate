"""The guards that mask, built once per process and run one text at a time.

A guard with a language model keeps the model it loaded, and what it found in texts it read
before, inside itself. Built for every request, the guards loaded the spaCy model again for every
message, about 0.6 s each, and the leak evaluation took 44 s instead of 7. So the guards are built
once for the policy's denylist and the settings, and a policy saved with another denylist builds
them again.

polanon masks in a worker thread, and the spaCy model is not shared safely between threads, so
every shared guard reads under one lock: one text at a time, as polanon's gateway does with one
worker. Python runs one thread of a process at a time anyway, so the lock costs little throughput.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from typing import Any

from polanon import Guard, default_guards
from polanon.types import Span

from polgate.config import Settings

logger = logging.getLogger(__name__)

#: One text at a time through every shared guard, whichever of polanon's calls reads it.
_LOCK = threading.RLock()
#: Two first requests at once would each build, and each load, a set of guards.
_BUILDING = threading.Lock()


class OneAtATime(Guard):
    """A shared guard that reads under the process-wide lock, with everything polanon asks of it.

    polanon calls a guard's ``detect`` and, when it has one, the method that reviews its spans
    once the other guards have spoken, as the NER guard's ML filter does. Every call is made
    under the lock, so this does not depend on knowing which methods those are.
    """

    def __init__(self, guard: Guard) -> None:
        """Wrap `guard`, keeping the name and the entity types polanon reads from it."""
        self.guard = guard
        self.name = guard.name
        self.entity_types = guard.entity_types

    def detect(self, text: str, enabled: set[str]) -> list[Span]:
        """Return what the wrapped guard finds, read under the lock."""
        with _LOCK:
            return self.guard.detect(text, enabled)

    def __getattr__(self, name: str) -> Any:
        """Hand on any other attribute of the wrapped guard; a method is called under the lock."""
        if name == "guard":
            raise AttributeError(name)
        attribute = getattr(self.guard, name)
        if not callable(attribute):
            return attribute
        return _locked(attribute)


def _locked(method: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(method)
    def call(*args: Any, **kwargs: Any) -> Any:
        with _LOCK:
            return method(*args, **kwargs)

    return call


def guards(denylist: list[str], settings: Settings) -> list[Guard]:
    """Return the guards for a policy's denylist: built on the first call, shared afterwards.

    The list is a new one each time, so a caller may add a guard of its own to it, such as the
    words an employee asked to mask in one message; the guards in it are shared.
    """
    with _BUILDING:
        shared = _built(tuple(denylist), settings.spacy_model)
    return list(shared)


@functools.lru_cache(maxsize=1)
def _built(denylist: tuple[str, ...], spacy_model: str) -> tuple[Guard, ...]:
    """Build the guards once for these settings; one set at a time, the last one asked for."""
    built = default_guards(denylist=list(denylist), with_ner=True, spacy_model=spacy_model)
    logger.info("masking guards built (%d)", len(built))
    return tuple(OneAtATime(guard) for guard in built)
