"""Find, export and erase what the hub holds about one person, for a data subject's request.

The hub keeps a person in two shapes. An original value is encrypted: a vault row, a message as
typed, a file's extracted text and name, a queued message, a value of the knowledge base. A token
stands for it in masked text: what the provider received, a file's masked text and its passages,
the knowledge base's passages. A request names the person by a value, a PESEL, an e-mail address
or a name, and :func:`find` looks for it in both shapes.

A value is the person's when it is the same value however it is spelled: polanon's stable token of
it does not depend on the case a name stands in or the groups an identifier is written in, so
"Jana Kowalskiego" in one conversation and "Jan Kowalski" in the request are one person. Every
token that stood for such a value, in its conversation or in the knowledge base, is the person's
too, and so is the surname written alone that polanon gave the person's token,
``<OSOBA_1:nazwisko:celownik>``, and every message or file whose original text holds one of the
spellings found. A name is looked for in every case it has and as a file name joins its words,
"CV_Janem_Wróblem.pdf", in what is stored as typed and in masked text the masking let it into.

:func:`export` writes what was found with only this person restored: other people stay tokens, so
an answer to one person's request does not hand over everybody else in the same conversation.
:func:`erase` replaces each spelling and each token with :data:`ERASED` and deletes the vault rows
and knowledge base values, and the bytes of an upload that held the person, since a PDF cannot be
edited in place. Nothing it touches can be restored afterwards.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from polanon import PseudonymCollisionError, Pseudonyms
from polanon.stream_restore import restored
from sqlmodel import Session, col, delete, select

from polgate.files.extract import SUPPORTED_SUFFIXES
from polgate.knowledge.index import pseudonyms
from polgate.models import (
    AttachmentChunk,
    Conversation,
    FileAsset,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeToken,
    KnowledgeTokenUse,
    Message,
    PendingTurn,
    User,
    VaultEntry,
    utcnow,
)
from polgate.tokens import WRITTEN_TOKEN_RE, base_of, base_token, entity_type_of
from polgate.vault import store as vault

#: What stands where a person's value or token was, once erased.
ERASED = "[dane usunięte / erased data]"
#: A request shorter than this would match too much to be anybody's.
MIN_VALUE_CHARS = 3
#: A letter or a digit, which beside a spelling makes it part of a longer word; "_" does not, for
#: file names join words with it. A mark written after its letter belongs to that letter.
_LETTER = r"[^\W_]"
_MARK = r"[\u0300-\u036f]"
#: A word written with a capital, whatever case the rest of a pattern ignores.
_CAPITALISED = "(?-i:[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż])"
#: What makes an e-mail address the end of a longer one, "a.jan@example.com", or its beginning,
#: "jan@example.com.pl". A full stop before a new sentence or a file's ending does not.
_ADDRESS_BEFORE = rf"(?<!{_LETTER}[._%+\-])"
_ADDRESS_AFTER = (
    rf"(?!(?:-{_LETTER}+)*\.(?!{_CAPITALISED}|"
    rf"(?:{'|'.join(sorted(suffix[1:] for suffix in SUPPORTED_SUFFIXES))})\b){_LETTER})"
)
#: The cases polanon's restore declines a name into, as a token writes them.
_CASES = ("mianownik", "dopełniacz", "celownik", "biernik", "narzędnik", "miejscownik", "wołacz")
#: What stands between two words of a name: spaces, or what a file name has for them.
_WORD_GAP = r"(?:[\s_\-]+|\.)"
#: What may stand between two characters of an identifier, written in groups or in one run.
_DIGIT_GAP = r"[\s.\-]?"
#: A value with this many digits, more than half of it, is an identifier.
_IDENTIFIER_DIGITS = 6
#: The digits of a Polish phone number without its country code.
_PHONE_DIGITS = 9


@dataclass
class SubjectReport:
    """Everything found about one person, in the rows that hold it."""

    #: conversation id -> token -> the value as that conversation wrote it.
    tokens: dict[int, dict[str, str]] = field(default_factory=dict)
    #: Conversations whose title holds the person as written, which masking let through.
    conversations: list[Conversation] = field(default_factory=list)
    vault_entries: list[VaultEntry] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    files: list[FileAsset] = field(default_factory=list)
    pending: list[PendingTurn] = field(default_factory=list)
    #: stable token of the knowledge base -> its value.
    knowledge_tokens: dict[str, str] = field(default_factory=dict)
    knowledge_chunks: list[KnowledgeChunk] = field(default_factory=list)
    knowledge_documents: list[KnowledgeDocument] = field(default_factory=list)
    #: Every spelling of the value found, the request's own included, but a surname another
    #: person bears too, which is erased only where the person's token stood for it.
    forms: set[str] = field(default_factory=set)

    @property
    def found(self) -> bool:
        """Whether anything at all holds the person."""
        return bool(
            self.vault_entries
            or self.messages
            or self.files
            or self.pending
            or self.knowledge_tokens
            or self.knowledge_chunks
            or self.knowledge_documents
            or self.conversations
        )

    def counts(self) -> dict[str, int]:
        """How many rows of each kind hold the person, for the page and the audit trail."""
        return {
            "conversations": len(
                {m.conversation_id for m in self.messages}
                | {f.conversation_id for f in self.files}
                | {c.id for c in self.conversations}
                | set(self.tokens)
            ),
            "messages": len(self.messages),
            "files": len(self.files),
            "vault_entries": len(self.vault_entries),
            "knowledge_documents": len(self.knowledge_documents),
            "knowledge_passages": len(self.knowledge_chunks),
        }


def find(session: Session, value: str) -> SubjectReport:
    """Return every row that holds the person a request names by ``value``.

    Raises:
        ValueError: for a value shorter than :data:`MIN_VALUE_CHARS`, which would match anybody.
    """
    value = value.strip()
    if len(value) < MIN_VALUE_CHARS:
        raise ValueError("the value is too short to name one person")
    stable = pseudonyms()
    report = SubjectReport(forms={value})
    entries = [(e, vault.decrypt(e.value_enc)) for e in session.exec(select(VaultEntry)).all()]
    scopes: dict[int, list[tuple[str, str, str]]] = {}
    for entry, held in entries:
        scopes.setdefault(entry.conversation_id, []).append((entry.token, _type_of(entry), held))
    by_token = {(e.conversation_id, e.token): e for e, _ in entries}
    for conversation_id, scope in scopes.items():
        found = _matches(stable, value, scope)
        shared = _shared(stable, scope, found)
        for token, held in found.items():
            report.vault_entries.append(by_token[(conversation_id, token)])
            report.tokens.setdefault(conversation_id, {})[token] = held
            if token not in shared:
                report.forms.add(held)
    knowledge = [
        (row.token, row.entity_type, vault.decrypt(row.value_enc))
        for row in session.exec(select(KnowledgeToken)).all()
    ]
    report.knowledge_tokens = _matches(stable, value, knowledge)
    report.forms.update(report.knowledge_tokens.values())
    report.forms.update(_every_case(report.forms), _surname_cases(value))
    spelled = _any_of(report.forms)
    _find_conversations(session, report, spelled)
    _find_messages(session, report, spelled)
    _find_files(session, report, spelled)
    _find_pending(session, report, spelled)
    _find_knowledge(session, report, spelled)
    return report


def _type_of(entry: VaultEntry) -> str:
    """Return a vault row's entity type, read from its token where it was stored as unknown.

    The hub stored a surname's key, ``<OSOBA_1:nazwisko:celownik>``, as ``UNKNOWN`` until it read
    the type of such a key itself.
    """
    return entity_type_of(entry.token) if entry.entity_type == "UNKNOWN" else entry.entity_type


def _matches(stable: Pseudonyms, request: str, scope: list[tuple[str, str, str]]) -> dict[str, str]:
    """Return the tokens of one scope, a conversation or the knowledge base, that are the person.

    A token is when its value is the request however spelled, and so is every key polanon wrote
    with such a token before its colon: from polanon 0.5.0 a surname written alone takes its
    person's token, "Kowalskiemu" beside "Jan Kowalski" is ``<OSOBA_1:nazwisko:celownik>``, and is
    the person's whoever else bears the surname. A surname with a token of its own, as polanon
    wrote every one before 0.5.0 and still writes one that two people of the conversation bear, is
    the person's only while no other person of the scope bears it: it may be Piotr Kowalski's as
    well, and erasing it would take Piotr Kowalski's surname with it.
    """
    found = {
        token: held
        for token, entity_type, held in scope
        if _same(stable, request, held, entity_type)
    }
    people = [
        (token, held)
        for token, entity_type, held in scope
        if entity_type == "PERSON" and base_of(token) == token
    ]
    surnames = {held.split()[-1] for token, held in people if token in found and " " in held}
    others = [held.split()[-1] for token, held in people if token not in found and " " in held]
    for token, held in people:
        if token in found or " " in held:
            continue
        if any(_same(stable, s, held, "PERSON") for s in surnames) and not any(
            _same(stable, s, held, "PERSON") for s in others
        ):
            found[token] = held
    # A value that holds the whole name among other words is the person's too: a file name masked
    # as one value, "CV_Janem_Wróblem.pdf", would give the name back.
    names = _every_case({request, *(held for token, held in people if token in found)})
    if names:
        whole = _any_of(names)
        found.update({token: held for token, _, held in scope if whole.search(held)})
    found.update({token: held for token, _, held in scope if base_of(token) in found})
    return found


def _every_case(forms: Iterable[str]) -> set[str]:
    """Return the whole names among ``forms`` in every case polanon declines them into.

    The vault and the knowledge base hold a name in the nominative, and a text stored as typed
    may have it in any case. One word is left out: it may be another person's surname as well. A
    name polanon cannot decline is given as it is.
    """
    names = {" ".join(form.split()) for form in forms if len(form.split()) > 1}
    return {restored(f"<OSOBA_1:{case}>", {"<OSOBA_1>": name}) for name in names for case in _CASES}


def _surname_cases(request: str) -> set[str]:
    """Return a request of one word in every case it has as a surname, "Nowaka" for "Nowak".

    Only the request itself: whoever asks for a surname alone means everybody who bears it.
    polanon leaves some surnames as they are without a first name, so one is put before it.
    """
    if not request.replace("-", "").isalpha():
        return set()
    first = "Anna" if request.endswith("a") else "Jan"
    return {name.split()[-1] for name in _every_case({f"{first} {request}"})}


def _shared(
    stable: Pseudonyms, scope: list[tuple[str, str, str]], found: Mapping[str, str]
) -> set[str]:
    """Return the tokens of ``found`` holding a surname alone another person of the scope bears.

    Such a surname is the person's only where polanon wrote it with their token, so it is erased
    in the texts that hold that token. Looked for as a spelling everywhere, it would find the
    namesake's messages, export them as typed and erase the namesake's surname in them.
    """
    others = [
        held.split()[-1]
        for token, entity_type, held in scope
        if entity_type == "PERSON" and token not in found and " " in held
    ]
    return {
        token
        for token, entity_type, held in scope
        if token in found
        and entity_type == "PERSON"
        and " " not in held
        and any(_same(stable, s, held, "PERSON") for s in others)
    }


def _same(stable: Pseudonyms, request: str, held: str, entity_type: str) -> bool:
    """Whether a stored value is the requested one, spelled the same way or another."""
    if held.casefold() == request.casefold():
        return True
    try:
        return stable.token(held, entity_type) == stable.token(request, entity_type)
    except PseudonymCollisionError:
        return False


def _spelling(form: str) -> str:
    """Return the regex of one spelling, however its words or its digits are set apart.

    A spelling is matched as words of their own: "Jan Nowak" is not the start of "Jan Nowakowski",
    nor the end of "Marjan Nowak". A letter with a mark over it is matched as two characters as
    well, as macOS writes file names.
    """
    form = unicodedata.normalize("NFC", form.strip())
    characters = [c for c in form if c.isalnum()]
    digits = sum(c.isdigit() for c in characters)
    if digits >= _IDENTIFIER_DIGITS and 2 * digits > len(characters) and "@" not in form:
        return _identifier(form)
    words = ["".join(map(_character, word)) for word in form.split()]
    before = f"(?<!{_LETTER})(?<!{_MARK})" if form[0].isalnum() else ""
    after = f"(?!{_LETTER}|{_MARK})" if form[-1].isalnum() else ""
    if "@" in form and len(words) == 1:
        return f"{_ADDRESS_BEFORE}{before}{words[0]}{after}{_ADDRESS_AFTER}"
    if digits == len(characters):
        before, after = r"(?<!\d)", r"(?!\d)"
    # "Jan Nowak-Kowalski" is another person, and "jan-nowak-umowa.pdf" a file of this one.
    spaced = r"\s+".join(words)
    joined = f"|(?!{spaced}){_WORD_GAP.join(words)}" if len(words) > 1 else ""
    return f"{before}(?:{spaced}(?!-{_CAPITALISED}){joined}){after}"


def _identifier(form: str) -> str:
    """Match an identifier in any grouping: as written, "I C 1234/24", in one run or in others.

    A digit beside it makes it part of a longer number, and a letter does not where it begins or
    ends with a digit: "PL1234563218" holds the number asked about. A phone number of nine digits
    is matched after the country code too, "+48601234567".
    """
    characters = [c for c in form if c.isalnum()]
    pattern, between = "", ""
    for character in form:
        if not character.isalnum():
            between += re.escape(character)
            continue
        if not pattern:
            pattern = f"(?:{between})?"
            if len(characters) == _PHONE_DIGITS and "".join(characters).isdigit():
                pattern += r"(?:(?<!\d)|(?<=\+48)|(?<=\b0048))"
            else:
                pattern += r"(?<!\d)" if character.isdigit() else f"(?<!{_LETTER})"
        else:
            pattern += f"(?:{between}|{_DIGIT_GAP})" if between else _DIGIT_GAP
        pattern += character
        between = ""
    end = r"(?!\d)" if characters[-1].isdigit() else f"(?!{_LETTER})"
    return f"{pattern}{end}(?:{between})?"


def _character(character: str) -> str:
    apart = unicodedata.normalize("NFD", character)
    if apart == character:
        return re.escape(character)
    return f"(?:{re.escape(character)}|{re.escape(apart)})"


def _any_of(forms: Iterable[str]) -> re.Pattern[str]:
    """Return a pattern of all the spellings, the longest tried first."""
    longest_first = sorted((form for form in forms if form.strip()), key=len, reverse=True)
    return re.compile("|".join(map(_spelling, longest_first)), re.IGNORECASE)


def _holds_plain(text: str, spelled: re.Pattern[str]) -> bool:
    """Whether a masked text holds a spelling outside its tokens, which masking let through."""
    return any(spelled.search(part) for part in _split(text)[0])


def _split(masked: str) -> tuple[list[str], list[re.Match[str]]]:
    """Return a masked text's parts between its tokens, one more than the tokens, and the tokens."""
    matches = list(WRITTEN_TOKEN_RE.finditer(masked))
    ends = [0, *(match.end() for match in matches)]
    starts = [*(match.start() for match in matches), len(masked)]
    return [masked[end:start] for end, start in zip(ends, starts, strict=True)], matches


def _tokens_of(text: str) -> set[str]:
    """Return the tokens of a masked text, each as written and as the token it declines."""
    return {
        token
        for match in WRITTEN_TOKEN_RE.finditer(text)
        for token in (match.group(0), base_token(match))
    }


def _find_conversations(session: Session, report: SubjectReport, spelled: re.Pattern[str]) -> None:
    report.conversations = [
        conversation
        for conversation in session.exec(select(Conversation).order_by(col(Conversation.id))).all()
        if _holds_plain(conversation.title, spelled)
    ]


def _find_messages(session: Session, report: SubjectReport, spelled: re.Pattern[str]) -> None:
    for message in session.exec(select(Message).order_by(col(Message.id))).all():
        tokens = report.tokens.get(message.conversation_id, {})
        if _tokens_of(message.content_sent) & tokens.keys() or spelled.search(
            vault.decrypt(message.content_original_enc)
        ):
            report.messages.append(message)


def _find_files(session: Session, report: SubjectReport, spelled: re.Pattern[str]) -> None:
    for asset in session.exec(select(FileAsset).order_by(col(FileAsset.id))).all():
        tokens = report.tokens.get(asset.conversation_id, {})
        originals = [
            vault.decrypt(text) for text in (asset.text_original_enc, asset.filename_enc) if text
        ]
        # A rejected file keeps its masked name alone.
        if (
            (_tokens_of(asset.text_sent) | _tokens_of(asset.filename)) & tokens.keys()
            or _holds_plain(asset.filename, spelled)
            or any(spelled.search(text) for text in originals)
        ):
            report.files.append(asset)


def _find_pending(session: Session, report: SubjectReport, spelled: re.Pattern[str]) -> None:
    for turn in session.exec(select(PendingTurn)).all():
        typed = [vault.decrypt(text) for text in (turn.text_enc, turn.extra_terms_enc) if text]
        if any(spelled.search(text) for text in typed):
            report.pending.append(turn)


def _find_knowledge(session: Session, report: SubjectReport, spelled: re.Pattern[str]) -> None:
    """Find the passages and the documents of the knowledge base that hold the person.

    A title is read as it was typed as well: an erasure before this one may have taken its token
    and left the name in the original.
    """
    own = report.knowledge_tokens.keys()
    named: set[int] = set()
    for chunk in session.exec(select(KnowledgeChunk).order_by(col(KnowledgeChunk.id))).all():
        if _tokens_of(chunk.text_sent) & own or _holds_plain(chunk.text_sent, spelled):
            report.knowledge_chunks.append(chunk)
            named.add(chunk.document_id)
    report.knowledge_documents = [
        document
        for document in session.exec(
            select(KnowledgeDocument).order_by(col(KnowledgeDocument.id))
        ).all()
        if document.id in named
        or _tokens_of(document.title) & own
        or _holds_plain(document.title, spelled)
        or (document.title_enc and spelled.search(vault.decrypt(document.title_enc)))
    ]


def export(session: Session, report: SubjectReport) -> str:
    """Return what the hub holds about the person as JSON, with only this person restored.

    Each message and file is given as the provider received it, with the person's tokens written
    out and everybody else's left as tokens. A message found only by its original text, whose
    tokens expired from the vault, is given as typed, and marked so: it may name others.
    """
    owners = {user.id: user.username for user in session.exec(select(User)).all()}
    conversations: dict[int, dict[str, object]] = {}

    def conversation(conversation_id: int) -> dict[str, object]:
        if conversation_id not in conversations:
            row = session.get(Conversation, conversation_id)
            conversations[conversation_id] = {
                "id": conversation_id,
                "owner": owners.get(row.user_id, "") if row is not None else "",
                "messages": [],
                "files": [],
            }
        return conversations[conversation_id]

    for message in report.messages:
        text, by_token = _written_out(message.content_sent, report.tokens, message.conversation_id)
        item: dict[str, object] = {
            "id": message.id,
            "role": message.role.value,
            "created_at": message.created_at.isoformat(),
            "text": text if by_token else vault.decrypt(message.content_original_enc),
            "as_typed": not by_token,
        }
        messages = conversation(message.conversation_id)["messages"]
        if isinstance(messages, list):
            messages.append(item)
    for asset in report.files:
        text, by_token = _written_out(asset.text_sent, report.tokens, asset.conversation_id)
        name, name_by_token = _written_out(asset.filename, report.tokens, asset.conversation_id)
        if not name_by_token and asset.filename_enc:
            typed_name = vault.decrypt(asset.filename_enc)
            name = typed_name if _any_of(report.forms).search(typed_name) else name
        file_item: dict[str, object] = {
            "id": asset.id,
            "filename": name,
            "created_at": asset.created_at.isoformat(),
            "text": text if by_token else vault.decrypt(asset.text_original_enc),
            "as_typed": not by_token,
        }
        files = conversation(asset.conversation_id)["files"]
        if isinstance(files, list):
            files.append(file_item)
    passages = [
        {
            "document_id": chunk.document_id,
            "position": chunk.position,
            "text": _replace_tokens(chunk.text_sent, report.knowledge_tokens),
        }
        for chunk in report.knowledge_chunks
        if not chunk.embedding_model
    ]
    titles = [
        {"document_id": document.id, "title": _title_written_out(document, report)}
        for document in report.knowledge_documents
    ]
    return json.dumps(
        {
            "generated_at": utcnow().isoformat(),
            "counts": report.counts(),
            "conversations": list(conversations.values()),
            "knowledge_documents": titles,
            "knowledge_base": passages,
        },
        ensure_ascii=False,
        indent=2,
    )


def _title_written_out(document: KnowledgeDocument, report: SubjectReport) -> str:
    """Return a document's title with only the person restored, or as typed if only that has it."""
    if document.title_enc and not _tokens_of(document.title) & report.knowledge_tokens.keys():
        typed = vault.decrypt(document.title_enc)
        if _any_of(report.forms).search(typed):
            return typed
    return _replace_tokens(document.title, report.knowledge_tokens)


def _written_out(
    text: str, tokens: Mapping[int, Mapping[str, str]], conversation_id: int
) -> tuple[str, bool]:
    """Write the person's tokens of one conversation out in a masked text, and say if any was.

    Each is restored as polanon restores it, in the case after its colon, so the text reads as it
    was typed: "zawarta z Piotrem Wiśniewskim" for ``zawarta z <OSOBA_1:narzędnik>``.
    """
    own = tokens.get(conversation_id, {})
    if not _tokens_of(text) & own.keys():
        return text, False
    return restored(text, own), True


def _replace_tokens(text: str, replacements: Mapping[str, str]) -> str:
    """Replace each token a mapping key is written as, or else the token it declines.

    A surname's token, ``<OSOBA_1:nazwisko:celownik>``, is a key of its own that holds the surname
    as written; read as ``<OSOBA_1>`` it would give the person's whole name in its place.
    """

    def replace(match: re.Match[str]) -> str:
        written = match.group(0)
        return replacements.get(written, replacements.get(base_token(match), written))

    return WRITTEN_TOKEN_RE.sub(replace, text)


def erase(session: Session, report: SubjectReport) -> dict[str, int]:
    """Erase the person from every row the report found, and commit.

    Returns:
        The counts of :meth:`SubjectReport.counts`, plus the uploads deleted from disk.
    """
    counts = report.counts()
    erased_tokens = {
        conversation_id: dict.fromkeys(tokens, ERASED)
        for conversation_id, tokens in report.tokens.items()
    }
    spelled = _any_of(report.forms)
    for conversation in report.conversations:
        conversation.title = _erased_masked(conversation.title, {}, spelled)
        session.add(conversation)
    for message in report.messages:
        own = erased_tokens.get(message.conversation_id, {})
        forms = _forms_in(report, message.conversation_id, message.content_sent)
        message.content_sent = _erased_masked(message.content_sent, own, _any_of(forms))
        message.content_original_enc = _erased(message.content_original_enc, forms)
        message.token_fingerprints = _without(message.token_fingerprints, own)
        session.add(message)
    counts["uploads_deleted"] = _erase_files(session, report, erased_tokens)
    for turn in report.pending:
        session.delete(turn)
    for entry in report.vault_entries:
        session.delete(entry)
    _erase_knowledge(session, report)
    session.commit()
    return counts


def _erase_files(
    session: Session, report: SubjectReport, erased_tokens: Mapping[int, Mapping[str, str]]
) -> int:
    deleted = 0
    for asset in report.files:
        own = erased_tokens.get(asset.conversation_id, {})
        forms = _forms_in(report, asset.conversation_id, asset.text_sent)
        spelled = _any_of(forms)
        masked = asset.filename
        asset.filename = _erased_masked(masked, own, spelled)
        if asset.filename_enc:
            asset.filename_enc, asset.filename = _erased_name(
                asset.filename_enc, masked, own, forms
            )
        if asset.text_original_enc:
            asset.text_original_enc = _erased(asset.text_original_enc, forms)
        # The masked text, and so its first passage, begins with the masked file name.
        text = asset.text_sent.removeprefix(masked)
        name = asset.filename if text != asset.text_sent else ""
        asset.text_sent = name + _erased_masked(text, own, spelled)
        asset.token_fingerprints = _without(asset.token_fingerprints, own)
        if asset.storage_path:
            # The bytes as uploaded hold the person and cannot be edited in place.
            Path(asset.storage_path).unlink(missing_ok=True)
            asset.storage_path = ""
            deleted += 1
        session.add(asset)
        for chunk in session.exec(
            select(AttachmentChunk).where(col(AttachmentChunk.file_id) == asset.id)
        ).all():
            text = chunk.text_sent.removeprefix(masked)
            name = asset.filename if text != chunk.text_sent else ""
            chunk.text_sent = name + _erased_masked(text, own, spelled)
            session.add(chunk)
    return deleted


def _erase_knowledge(session: Session, report: SubjectReport) -> None:
    erased = dict.fromkeys(report.knowledge_tokens, ERASED)
    spelled = _any_of(report.forms)
    for chunk in report.knowledge_chunks:
        chunk.text_sent = _erased_masked(chunk.text_sent, erased, spelled)
        session.add(chunk)
    for document in report.knowledge_documents:
        if document.title_enc:
            document.title_enc, document.title = _erased_name(
                document.title_enc, document.title, erased, report.forms
            )
        else:
            document.title = _erased_masked(document.title, erased, spelled)
        session.add(document)
    tokens = list(report.knowledge_tokens)
    session.exec(delete(KnowledgeTokenUse).where(col(KnowledgeTokenUse.token).in_(tokens)))
    session.exec(delete(KnowledgeToken).where(col(KnowledgeToken.token).in_(tokens)))


def _forms_in(report: SubjectReport, conversation_id: int, masked: str) -> set[str]:
    """Return the spellings to erase from the original of one masked text.

    Every spelling found, and each of the person's tokens in the text restored as its original
    has it. A token with a case is no key of the mapping: polanon wrote "Jana Kowalskiego" after
    "Jan Kowalski" as ``<OSOBA_1:dopełniacz>``, and an answer's ``<OSOBA_1:celownik>`` or
    ``<OSOBA_1:nazwisko:biernik>`` was restored declined. A surname another person bears too is
    no spelling of the person's everywhere, but it is where polanon wrote it with their token.
    """
    own = report.tokens.get(conversation_id, {})
    written = {
        restored(match.group(0), own)
        for match in WRITTEN_TOKEN_RE.finditer(masked)
        if match.group(0) in own or base_token(match) in own
    }
    return report.forms | {form for form in written if form}


def _erased(encrypted: str, forms: Iterable[str]) -> str:
    """Decrypt, replace every spelling of the person, longest first, and encrypt again."""
    return vault.encrypt(_any_of(forms).sub(ERASED, vault.decrypt(encrypted)))


def _erased_masked(masked: str, erased: Mapping[str, str], spelled: re.Pattern[str]) -> str:
    """Replace the person's tokens in a masked text, and every spelling masking let through."""
    parts, matches = _split(masked)
    texts = [spelled.sub(ERASED, part) for part in parts]
    tokens = [_replace_tokens(match.group(0), erased) for match in matches]
    return texts[0] + "".join(t + text for t, text in zip(tokens, texts[1:], strict=True))


def _erased_name(
    encrypted: str, masked: str, erased: Mapping[str, str], forms: Iterable[str]
) -> tuple[str, str]:
    """Erase the person from the name a file was uploaded under and from the same name masked.

    What stood under each of the person's tokens goes whatever its spelling, "Wróblem" alone among
    them, which no list of spellings has. So does a name masked in part, "_Wróblem" beside the
    token of "Janem", from both. Where the masked name does not tell what stood under a token, as
    between two side by side, the masked name takes the place of the original.

    Returns:
        The original, encrypted again, and the masked name.
    """
    original = vault.decrypt(encrypted)
    spelled = _any_of(forms)
    parts, matches = _split(masked)
    own = [match.group(0) in erased or base_token(match) in erased for match in matches]
    under = _under_tokens(original, parts) if matches else None
    if under is None:
        cleaned = _erased_masked(masked, erased, spelled)
        return vault.encrypt(cleaned if any(own) else spelled.sub(ERASED, original)), cleaned
    spans = [match.span() for match in spelled.finditer(original)]
    spans += [span for span, is_own in zip(under, own, strict=True) if is_own]
    tokens = [(span, match.group(0)) for span, match in zip(under, matches, strict=True)]
    return vault.encrypt(_cut(original, spans, [])), _cut(original, spans, tokens)


def _cut(
    original: str, spans: list[tuple[int, int]], tokens: list[tuple[tuple[int, int], str]]
) -> str:
    """Write ``original`` with every span erased, and with a token over what no span touches."""
    kept = [
        (span, token)
        for span, token in tokens
        if not any(start < span[1] and span[0] < end for start, end in spans)
    ]
    written, at = "", 0
    for (start, end), text in sorted([*((span, ERASED) for span in spans), *kept]):
        if start >= at:
            written += original[at:start] + text
        at = max(at, end)
    return written + original[at:]


def _under_tokens(original: str, parts: list[str]) -> list[tuple[int, int]] | None:
    """Return where in the original each token of its masked text stands, or None if not certain.

    ``parts`` are the masked text's own words around its tokens. They are looked for from the left
    and from the right, and only one way to place them is an answer.
    """
    first, *middle, last = parts
    if not original.startswith(first) or not original.endswith(last):
        return None
    begin, end = len(first), len(original) - len(last)
    leftmost, at = [], begin
    for part in middle:
        at = original.find(part, at + 1, end)
        if at < 0:
            return None
        leftmost.append(at)
        at += len(part)
    if at >= end:
        return None
    rightmost, at = [], end
    for part in reversed(middle):
        at = original.rfind(part, begin, at - 1)
        rightmost.append(at)
    if leftmost != rightmost[::-1]:
        return None
    starts = [begin, *(at + len(part) for at, part in zip(leftmost, middle, strict=True))]
    return list(zip(starts, [*leftmost, end], strict=True))


def _without(recorded: str, tokens: Mapping[str, str]) -> str:
    """Drop the erased tokens from a text's recorded fingerprints."""
    if not recorded:
        return recorded
    kept = {t: v for t, v in json.loads(recorded).items() if t not in tokens}
    return json.dumps(kept)
