"""Tokens as a model writes them: ``<OSOBA_1>``, or a person's with a case, ``<OSOBA_1:wołacz>``.

The system prompt asks the model to write the case a person stands in after the token, and
polanon's restore gives the name back declined. A stored answer therefore holds cased tokens, and
everything that reads a stored text for its tokens has to see them: the fingerprints that catch a
token whose number went to somebody else, the last check before sending and the preview. The
pattern is the one polanon's restore reads, so the hub finds exactly the tokens that get restored.
"""

from __future__ import annotations

import re

from polanon.policy import LABEL_TO_ENTITY, TOKEN_PATTERN
from polanon.stream_restore import RESTORED_TOKEN_PATTERN

#: A token, with the case a model may write after a colon.
WRITTEN_TOKEN_RE = re.compile(RESTORED_TOKEN_PATTERN)


def _unnamed(pattern: str) -> str:
    """Return `pattern` with its named groups made plain, so that a regex can hold it twice."""
    return re.sub(r"\(\?P<\w+>", "(?:", pattern)


#: A token as a title draws it: a written token, or a token whose colon holds another one.
#: polanon masks a name typed after a token's colon, ``<OSOBA_1:Kubiak>``, as
#: ``<OSOBA_1:<OSOBA_2>>``; read as a token inside text, a title showed ``OSOBA_1:`` and ``>``
#: beside the bar, and one that opened with it lost its ``<``. Only for drawing: the check, the
#: fingerprints and the restore read :data:`WRITTEN_TOKEN_RE`, as polanon does.
DRAWN_TOKEN_RE = re.compile(
    _unnamed(TOKEN_PATTERN).removesuffix(">")
    + ":"
    + _unnamed(RESTORED_TOKEN_PATTERN)
    + ">|"
    + _unnamed(RESTORED_TOKEN_PATTERN)
)


def base_token(match: re.Match[str]) -> str:
    """Return the token a match of :data:`WRITTEN_TOKEN_RE` declines, as the mapping holds it."""
    return f"<{match['label']}_{match['n']}>"


def base_of(key: str) -> str:
    """Return the token a key of a mapping belongs to, or the key itself when it is no token.

    From polanon 0.5.0 a mapping holds a person's surname written alone under the person's token,
    with ``nazwisko`` and the surname's case after it: ``<OSOBA_1:nazwisko:celownik>`` holds
    "Kowalskiemu", the surname of ``<OSOBA_1>``, "Jan Kowalski".
    """
    match = WRITTEN_TOKEN_RE.fullmatch(key)
    return key if match is None else base_token(match)


def entity_type_of(key: str) -> str:
    """Return the entity type a key of a mapping stands for, or ``UNKNOWN``.

    polanon's ``entity_type_for_token`` reads a token without a colon, so before 0.5.0 it gives
    ``UNKNOWN`` for a surname's key, ``<OSOBA_1:nazwisko:celownik>``, which holds a ``PERSON``.
    """
    match = WRITTEN_TOKEN_RE.fullmatch(key)
    return "UNKNOWN" if match is None else LABEL_TO_ENTITY.get(match["label"], "UNKNOWN")
