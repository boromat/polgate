"""Data subject requests: one person found in every shape the hub keeps, exported, erased."""

import json
import re

import httpx
import pytest
from polanon import Anonymizer, PersonNameGuard, RegexGuard
from polanon.policy import ENTITY_TYPES
from sqlmodel import Session, col, select

from polgate import subjects
from polgate.auth.passwords import hash_password
from polgate.config import get_settings
from polgate.db import get_engine
from polgate.llm.router import run_turn
from polgate.models import (
    AuditEvent,
    Conversation,
    FileAsset,
    FileStatus,
    Message,
    MessageRole,
    Policy,
    User,
    VaultEntry,
)
from polgate.subjects import ERASED
from polgate.vault import fingerprints
from polgate.vault import store as vault

PESEL = "50810112354"  # born in 1850: a valid checksum that belongs to nobody


class Provider:
    """Answers every turn with one text, by default naming the person in another case."""

    def __init__(self, answer: str = "Pismo do <OSOBA_1:dopełniacz>.") -> None:
        self.answer = answer

    def handler(self, request: httpx.Request) -> httpx.Response:
        chunk = json.dumps({"choices": [{"delta": {"content": self.answer}}]})
        return httpx.Response(200, content=f"data: {chunk}\n\ndata: [DONE]\n\n".encode())


class Echo:
    """Answers every turn with the message as the provider received it, its tokens and all."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)["messages"][-1]["content"]
        chunk = json.dumps({"choices": [{"delta": {"content": sent}}]})
        return httpx.Response(200, content=f"data: {chunk}\n\ndata: [DONE]\n\n".encode())


@pytest.fixture
def people(db_session):
    worker = User(username="worker", password_hash=hash_password("x"))
    db_session.add(worker)
    db_session.commit()
    first = Conversation(user_id=worker.id)
    second = Conversation(user_id=worker.id)
    db_session.add_all([first, second])
    db_session.commit()
    for item in (first, second):
        db_session.refresh(item)
    return worker, first, second


async def _turn(session, user, conversation, text, provider=None):
    anonymizer = Anonymizer([RegexGuard(), PersonNameGuard()], enabled=set(ENTITY_TYPES))
    handler = (provider or Provider()).handler
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return [
            event
            async for event in run_turn(
                session,
                conversation,
                user,
                text,
                policy=Policy(),
                anonymizer=anonymizer,
                settings=get_settings(),
                client=client,
            )
        ]


async def test_a_person_is_found_in_every_spelling_and_conversation(db_session, people):
    worker, first, second = people
    await _turn(db_session, worker, first, "Napisz do Jana Kowalskiego, PESEL 50810112354.")
    await _turn(db_session, worker, second, "Jan Kowalski prosi o urlop.")
    await _turn(db_session, worker, second, "A Anna Nowak też?")

    report = subjects.find(db_session, "Jan Kowalski")

    assert set(report.tokens) == {first.id, second.id}
    assert {"Jana Kowalskiego", "Jan Kowalski"} <= report.forms
    # His two messages and the three answers that name <OSOBA_1>, his token in both; not the
    # question about Anna Nowak.
    assert len(report.messages) == 5
    assert report.counts()["conversations"] == 2


def test_a_value_too_short_to_name_one_person_is_refused(db_session):
    with pytest.raises(ValueError, match="too short"):
        subjects.find(db_session, " Li ")


async def test_the_export_restores_only_the_person_asked_about(db_session, people):
    worker, first, _ = people
    await _turn(db_session, worker, first, "Jan Kowalski i Anna Nowak, PESEL 50810112354.")

    exported = json.loads(subjects.export(db_session, subjects.find(db_session, "Jan Kowalski")))

    texts = [m["text"] for c in exported["conversations"] for m in c["messages"]]
    assert any("Jan Kowalski" in text for text in texts)
    assert not any("Anna Nowak" in text or PESEL in text for text in texts)
    assert exported["conversations"][0]["owner"] == "worker"


async def test_erasing_a_person_leaves_no_spelling_or_token_that_restores(db_session, people):
    worker, first, second = people
    await _turn(db_session, worker, first, "Napisz do Jana Kowalskiego w sprawie umowy.")
    await _turn(db_session, worker, second, "Anna Nowak zostaje.")

    counts = subjects.erase(db_session, subjects.find(db_session, "Jan Kowalski"))

    assert counts["messages"] == 2
    for message in db_session.exec(select(Message)).all():
        original = vault.decrypt(message.content_original_enc)
        assert "Kowalsk" not in original
        assert "Jan" not in original or message.conversation_id != first.id
    tokens = {
        (e.conversation_id, vault.decrypt(e.value_enc)) for e in db_session.exec(select(VaultEntry))
    }
    assert all("Kowalsk" not in value for _, value in tokens)
    assert (second.id, "Anna Nowak") in tokens
    question = db_session.exec(
        select(Message).where(Message.conversation_id == first.id, Message.role == MessageRole.USER)
    ).one()
    assert ERASED in question.content_sent
    assert (
        fingerprints.stale_tokens(question.content_sent, question.token_fingerprints, {}) == set()
    )
    assert subjects.find(db_session, "Jan Kowalski").found is False


def test_erasing_a_person_deletes_the_upload_that_held_them(db_session, people, tmp_path):
    worker, first, _ = people
    stored = tmp_path / "cv.pdf"
    stored.write_bytes(b"%PDF-1.4 Jan Kowalski")
    asset = FileAsset(
        conversation_id=first.id,
        user_id=worker.id,
        filename="CV <OSOBA_1>.pdf",
        filename_enc=vault.encrypt("CV Jan Kowalski.pdf"),
        mime_type="application/pdf",
        size_bytes=20,
        storage_path=str(stored),
        text_original_enc=vault.encrypt("Jan Kowalski, doświadczenie 5 lat"),
        text_sent="<OSOBA_1>, doświadczenie 5 lat",
        status=FileStatus.APPROVED,
    )
    db_session.add(asset)
    vault.save_mapping(db_session, first.id, {"<OSOBA_1>": "Jan Kowalski"}, {}, None)
    db_session.commit()

    counts = subjects.erase(db_session, subjects.find(db_session, "jan kowalski"))

    db_session.refresh(asset)
    assert counts["uploads_deleted"] == 1
    assert not stored.exists()
    assert asset.storage_path == ""
    assert asset.text_sent == f"{ERASED}, doświadczenie 5 lat"
    assert asset.filename == f"CV {ERASED}.pdf"
    assert "Kowalski" not in vault.decrypt(asset.text_original_enc)
    assert "Kowalski" not in vault.decrypt(asset.filename_enc)


def test_a_short_spelling_is_erased_only_as_a_word_of_its_own(db_session, people):
    _worker, first, _ = people
    db_session.add(
        Message(
            conversation_id=first.id,
            role=MessageRole.USER,
            content_original_enc=vault.encrypt("Lista płac: pan Lis"),
            content_sent="Lista płac: pan <OSOBA_1>",
        )
    )
    vault.save_mapping(db_session, first.id, {"<OSOBA_1>": "Lis"}, {}, None)
    db_session.commit()

    subjects.erase(db_session, subjects.find(db_session, "Lis"))

    message = db_session.exec(select(Message)).one()
    assert vault.decrypt(message.content_original_enc) == f"Lista płac: pan {ERASED}"


def _admin_page(client, path, **data):
    return client.post(path, data=data)


def test_the_subject_pages_are_for_administrators_only(app_client):
    with Session(get_engine()) as session:
        session.add(User(username="pracownik", password_hash=hash_password("dlugie-haslo-x")))
        session.commit()
    app_client.post("/login", data={"username": "pracownik", "password": "dlugie-haslo-x"})

    assert app_client.get("/admin/subjects").status_code == 403
    assert _admin_page(app_client, "/admin/subjects", value=PESEL).status_code == 403
    assert (
        _admin_page(app_client, "/admin/subjects/erase", value=PESEL, confirm="yes").status_code
        == 403
    )


@pytest.mark.parametrize(("language", "label"), [("pl", "Wartość"), ("en", "Value")])
def test_the_subject_page_renders_in_both_languages(admin_client, language, label):
    assert label in admin_client.get(f"/admin/subjects?lang={language}").text


def test_a_request_is_found_exported_and_erased_without_the_value_in_the_audit(admin_client):
    conversation = admin_client.post("/chat/new").headers["location"]
    conversation_id = int(conversation.rstrip("/").rsplit("/", 1)[-1])
    with Session(get_engine()) as session:
        session.add(
            Message(
                conversation_id=conversation_id,
                role=MessageRole.USER,
                content_original_enc=vault.encrypt(f"PESEL {PESEL} do akt"),
                content_sent="PESEL <PESEL_1> do akt",
            )
        )
        vault.save_mapping(session, conversation_id, {"<PESEL_1>": PESEL}, {}, None)
        session.commit()

    found = _admin_page(admin_client, "/admin/subjects?lang=en", value=PESEL)
    assert found.status_code == 200
    assert "Erase" in found.text

    exported = _admin_page(admin_client, "/admin/subjects/export", value=PESEL)
    assert exported.headers["content-type"].startswith("application/json")
    assert "attachment" in exported.headers["content-disposition"]
    assert PESEL in exported.text

    unconfirmed = _admin_page(admin_client, "/admin/subjects/erase", value=PESEL)
    assert unconfirmed.status_code == 200
    with Session(get_engine()) as session:
        assert session.exec(select(VaultEntry)).all()

    erased = _admin_page(admin_client, "/admin/subjects/erase", value=PESEL, confirm="yes")
    assert erased.status_code == 200
    with Session(get_engine()) as session:
        assert session.exec(select(VaultEntry)).all() == []
        rows = session.exec(select(AuditEvent).where(AuditEvent.event.startswith("subject_"))).all()
    assert {row.event for row in rows} >= {"subject_found", "subject_exported", "subject_erased"}
    assert all(PESEL not in row.detail for row in rows)


def test_a_value_too_short_is_refused_on_the_page(admin_client):
    response = _admin_page(admin_client, "/admin/subjects", value="ab")
    assert response.status_code == 400


def _knowledge_document(session, admin_id):
    from polgate.knowledge import index

    settings = get_settings()
    anonymizer = Anonymizer([RegexGuard(), PersonNameGuard()], enabled=set(ENTITY_TYPES))
    return index.ingest(
        session,
        anonymizer,
        settings,
        user_id=admin_id,
        filename="regulamin Jan Kowalski.txt",
        text="Regulamin\n\nWnioski zatwierdza Jan Kowalski, a urlopy Anna Nowak.",
        mime_type="text/plain",
        size_bytes=60,
    ).document


def test_a_person_in_the_knowledge_base_is_exported_and_erased_there_too(db_session, people):
    from polgate.knowledge import store
    from polgate.models import KnowledgeToken

    worker, _, _ = people
    document = _knowledge_document(db_session, worker.id)

    report = subjects.find(db_session, "Jana Kowalskiego")
    assert report.knowledge_tokens
    assert report.counts()["knowledge_documents"] == 1

    exported = json.loads(subjects.export(db_session, report))
    passages = " ".join(item["text"] for item in exported["knowledge_base"])
    assert "Jan Kowalski" in passages
    assert "Anna Nowak" not in passages

    subjects.erase(db_session, report)

    db_session.refresh(document)
    stored = " ".join(row.text_sent for row in store.masked_passages(db_session, document.id))
    assert ERASED in stored
    assert ERASED in document.title
    assert "Kowalski" not in vault.decrypt(document.title_enc)
    values = {vault.decrypt(row.value_enc) for row in db_session.exec(select(KnowledgeToken))}
    assert not any("Kowalsk" in value for value in values)
    assert "Anna Nowak" in values


def test_a_queued_message_that_names_the_person_is_deleted(db_session, people):
    from polgate.models import PendingTurn

    worker, first, _ = people
    db_session.add(
        PendingTurn(
            conversation_id=first.id,
            user_id=worker.id,
            text_enc=vault.encrypt(f"PESEL {PESEL} do akt"),
        )
    )
    db_session.commit()

    report = subjects.find(db_session, PESEL)
    assert len(report.pending) == 1
    subjects.erase(db_session, report)

    assert db_session.exec(select(PendingTurn)).all() == []


def test_a_message_whose_mapping_expired_is_found_and_exported_as_typed(db_session, people):
    """No vault row holds the value any more; the original text still names the person."""
    _worker, first, _ = people
    db_session.add(
        Message(
            conversation_id=first.id,
            role=MessageRole.USER,
            content_original_enc=vault.encrypt(f"PESEL {PESEL} do akt"),
            content_sent="PESEL <PESEL_1> do akt",
        )
    )
    db_session.commit()

    exported = json.loads(subjects.export(db_session, subjects.find(db_session, PESEL)))

    (message,) = exported["conversations"][0]["messages"]
    assert message["as_typed"] is True
    assert PESEL in message["text"]


def test_a_file_is_exported_with_only_the_person_restored(db_session, people):
    worker, first, _ = people
    db_session.add(
        FileAsset(
            conversation_id=first.id,
            user_id=worker.id,
            filename="lista.txt",
            mime_type="text/plain",
            size_bytes=10,
            storage_path="",
            text_original_enc=vault.encrypt("Jan Kowalski i Anna Nowak"),
            text_sent="<OSOBA_1> i <OSOBA_2>",
            status=FileStatus.APPROVED,
        )
    )
    vault.save_mapping(
        db_session, first.id, {"<OSOBA_1>": "Jan Kowalski", "<OSOBA_2>": "Anna Nowak"}, {}, None
    )
    db_session.commit()

    exported = json.loads(subjects.export(db_session, subjects.find(db_session, "Jan Kowalski")))

    (item,) = exported["conversations"][0]["files"]
    assert item["text"] == "Jan Kowalski i <OSOBA_2>"


@pytest.mark.parametrize("path", ["/admin/subjects/export", "/admin/subjects/erase"])
def test_a_value_too_short_is_refused_before_export_or_erasure(admin_client, path):
    response = _admin_page(admin_client, path, value="ab", confirm="yes")
    assert response.status_code == 400


def test_a_surname_another_person_bears_too_is_not_erased_with_the_first():
    """Piotr Kowalski keeps the lone "Kowalski" when Jan Kowalski asks to be erased."""
    from polgate.knowledge.index import pseudonyms

    scope = [
        ("<OSOBA_1>", "PERSON", "Jan Kowalski"),
        ("<OSOBA_2>", "PERSON", "Kowalski"),
        ("<OSOBA_3>", "PERSON", "Piotr Kowalski"),
    ]
    assert subjects._matches(pseudonyms(), "Jan Kowalski", scope) == {"<OSOBA_1>": "Jan Kowalski"}
    alone = scope[:2]
    assert set(subjects._matches(pseudonyms(), "Jan Kowalski", alone)) == {"<OSOBA_1>", "<OSOBA_2>"}


def test_a_surname_polanon_wrote_with_the_persons_token_is_theirs_beside_a_namesake():
    """<OSOBA_1:nazwisko> is Jan Kowalski's; a "Kowalski" with a token of its own may be Piotr's."""
    from polgate.knowledge.index import pseudonyms

    scope = [
        ("<OSOBA_1>", "PERSON", "Jan Kowalski"),
        ("<OSOBA_1:nazwisko>", "PERSON", "Kowalski"),
        ("<OSOBA_2>", "PERSON", "Piotr Kowalski"),
        ("<OSOBA_3>", "PERSON", "Kowalski"),
    ]
    assert subjects._matches(pseudonyms(), "Jan Kowalski", scope) == {
        "<OSOBA_1>": "Jan Kowalski",
        "<OSOBA_1:nazwisko>": "Kowalski",
    }


def test_a_surname_polanon_wrote_as_one_persons_is_never_taken_for_anothers():
    """<OSOBA_2:nazwisko> is Anna Nowak's, whose own row expired: Jan Nowak does not take it."""
    from polgate.knowledge.index import pseudonyms

    scope = [("<OSOBA_5>", "PERSON", "Jan Nowak"), ("<OSOBA_2:nazwisko>", "PERSON", "Nowak")]
    assert subjects._matches(pseudonyms(), "Jan Nowak", scope) == {"<OSOBA_5>": "Jan Nowak"}


#: "Kowalskiemu" here is <OSOBA_1:nazwisko:celownik>.
LEAVE = "Jan Kowalski prosi o urlop. Przekaż Kowalskiemu dokumenty."


async def test_a_turn_stores_a_surname_written_alone_as_a_person(db_session, people):
    worker, first, _ = people
    await _turn(db_session, worker, first, LEAVE)

    rows = db_session.exec(select(VaultEntry)).all()
    assert {vault.decrypt(row.value_enc): row.entity_type for row in rows} == {
        "Jan Kowalski": "PERSON",
        "Kowalskiemu": "PERSON",
    }


async def test_erasing_a_person_takes_their_surname_written_alone(db_session, people):
    worker, first, _ = people
    await _turn(db_session, worker, first, LEAVE, Echo())

    report = subjects.find(db_session, "Jan Kowalski")
    assert "Kowalskiemu" in report.tokens[first.id].values()
    subjects.erase(db_session, report)

    assert db_session.exec(select(VaultEntry)).all() == []
    for message in db_session.exec(select(Message)).all():
        assert "Kowalsk" not in vault.decrypt(message.content_original_enc)
        assert "<OSOBA_" not in message.content_sent
    assert subjects.find(db_session, "Kowalskiemu").found is False


async def test_the_export_writes_a_surname_alone_as_the_message_had_it(db_session, people):
    """Written as its person's value, the surname's token gave "Przekaż Jan Kowalski dokumenty"."""
    worker, first, _ = people
    await _turn(db_session, worker, first, LEAVE, Echo())

    exported = json.loads(subjects.export(db_session, subjects.find(db_session, "Jan Kowalski")))

    messages = exported["conversations"][0]["messages"]
    assert [(m["text"], m["as_typed"]) for m in messages] == [(LEAVE, False)] * 2


def test_a_surname_stored_without_a_type_goes_with_its_person(db_session, people):
    """The hub stored the key of a surname written alone as UNKNOWN until it read its type."""
    _worker, first, _ = people
    vault.save_mapping(
        db_session,
        first.id,
        {"<OSOBA_1>": "Jan Kowalski", "<OSOBA_1:nazwisko>": "Kowalski"},
        {"<OSOBA_1>": "PERSON", "<OSOBA_1:nazwisko>": "UNKNOWN"},
        None,
    )
    db_session.add(
        Message(
            conversation_id=first.id,
            role=MessageRole.USER,
            content_original_enc=vault.encrypt("Jan Kowalski prosi o urlop. Kowalski wróci jutro."),
            content_sent="<OSOBA_1> prosi o urlop. <OSOBA_1:nazwisko> wróci jutro.",
        )
    )
    db_session.commit()

    report = subjects.find(db_session, "Jan Kowalski")
    subjects.erase(db_session, report)

    assert report.tokens == {
        first.id: {"<OSOBA_1>": "Jan Kowalski", "<OSOBA_1:nazwisko>": "Kowalski"}
    }
    message = db_session.exec(select(Message)).one()
    erased = f"{ERASED} prosi o urlop. {ERASED} wróci jutro."
    assert message.content_sent == erased
    assert vault.decrypt(message.content_original_enc) == erased
    assert db_session.exec(select(VaultEntry)).all() == []


#: A surname alone polanon gives Jan Kowalski, then a namesake who joins the conversation later.
NAMESAKE = [
    "Jan Kowalski prosi o urlop. Kowalski wróci w poniedziałek.",
    "Piotr Kowalski pyta o grafik.",
]


async def test_a_namesake_keeps_their_messages_when_a_person_is_erased(db_session, people):
    """Piotr Kowalski's message holds "Kowalski", which Jan Kowalski's surname is written as too."""
    worker, first, _ = people
    for text in NAMESAKE:
        await _turn(db_session, worker, first, text, Echo())

    report = subjects.find(db_session, "Jan Kowalski")
    exported = subjects.export(db_session, report)
    subjects.erase(db_session, report)

    assert "Piotr" not in exported
    messages = db_session.exec(select(Message).order_by(col(Message.id))).all()
    assert [vault.decrypt(m.content_original_enc) for m in messages[2:]] == [NAMESAKE[1]] * 2
    assert "Piotr Kowalski" in [
        vault.decrypt(e.value_enc) for e in db_session.exec(select(VaultEntry))
    ]


async def test_a_surname_polanon_wrote_as_the_persons_is_erased_where_it_stood(db_session, people):
    """polanon wrote the first "Kowalski" with Jan Kowalski's token: it is erased there only."""
    worker, first, _ = people
    for text in NAMESAKE:
        await _turn(db_session, worker, first, text, Echo())

    subjects.erase(db_session, subjects.find(db_session, "Jan Kowalski"))

    messages = db_session.exec(select(Message).order_by(col(Message.id))).all()
    erased = f"{ERASED} prosi o urlop. {ERASED} wróci w poniedziałek."
    assert [vault.decrypt(m.content_original_enc) for m in messages] == [
        erased,
        erased,
        NAMESAKE[1],
        NAMESAKE[1],
    ]
    assert [vault.decrypt(e.value_enc) for e in db_session.exec(select(VaultEntry))] == [
        "Piotr Kowalski"
    ]


async def test_erasing_a_person_takes_every_case_the_message_wrote_their_name_in(
    db_session, people
):
    """polanon wrote "Jana Kowalskiego" as <OSOBA_1:dopełniacz>, which the mapping does not hold."""
    worker, first, _ = people
    await _turn(
        db_session, worker, first, "Jan Kowalski prosi o urlop. Napisz do Jana Kowalskiego."
    )

    subjects.erase(db_session, subjects.find(db_session, "Jan Kowalski"))

    question = db_session.exec(select(Message).where(Message.role == MessageRole.USER)).one()
    assert vault.decrypt(question.content_original_enc) == (
        f"{ERASED} prosi o urlop. Napisz do {ERASED}."
    )


async def test_erasing_a_person_takes_the_cases_their_name_was_restored_in(db_session, people):
    """An answer restored "Janowi Kowalskiemu", and from polanon 0.5.0 "Kowalskiego" alone."""
    worker, first, _ = people
    answer = Provider("Wyślij to <OSOBA_1:celownik>, a kopię <OSOBA_1:nazwisko:dopełniacz>.")
    await _turn(db_session, worker, first, "Napisz do Jana Kowalskiego w sprawie umowy.", answer)

    subjects.erase(db_session, subjects.find(db_session, "Jan Kowalski"))

    stored = db_session.exec(select(Message).where(Message.role == MessageRole.ASSISTANT)).one()
    assert "Kowalsk" not in vault.decrypt(stored.content_original_enc)


#: A name first met in another case: "<OSOBA_1:narzędnik>", kept as "Piotr Wiśniewski".
FIRST_IN_ANOTHER_CASE = "Umowa zawarta z Piotrem Wiśniewskim."


async def test_the_export_writes_a_name_in_the_case_the_message_had(db_session, people):
    """Written as the mapping holds it, the token gave "Umowa zawarta z Piotr Wiśniewski"."""
    worker, first, _ = people
    await _turn(db_session, worker, first, FIRST_IN_ANOTHER_CASE, Echo())

    exported = json.loads(
        subjects.export(db_session, subjects.find(db_session, "Piotr Wiśniewski"))
    )

    messages = exported["conversations"][0]["messages"]
    assert [(m["text"], m["as_typed"]) for m in messages] == [(FIRST_IN_ANOTHER_CASE, False)] * 2


async def test_a_case_written_in_one_conversation_finds_texts_with_no_token(db_session, people):
    """A queued message has no masked text and an expired one no mapping: a spelling finds them.

    The mapping keeps the nominative, so the case the name was written in is read from the masked
    texts that hold the person's token.
    """
    from polgate.models import PendingTurn

    worker, first, second = people
    await _turn(db_session, worker, first, FIRST_IN_ANOTHER_CASE)
    db_session.add_all(
        [
            Message(
                conversation_id=second.id,
                role=MessageRole.USER,
                content_original_enc=vault.encrypt("Aneks z Piotrem Wiśniewskim."),
                content_sent="Aneks z <OSOBA_1:narzędnik>.",
            ),
            PendingTurn(
                conversation_id=second.id,
                user_id=worker.id,
                text_enc=vault.encrypt("Spotkanie z Piotrem Wiśniewskim."),
            ),
        ]
    )
    db_session.commit()

    report = subjects.find(db_session, "Piotr Wiśniewski")
    assert len(report.pending) == 1
    subjects.erase(db_session, report)

    assert db_session.exec(select(PendingTurn)).all() == []
    for message in db_session.exec(select(Message)).all():
        assert "Wiśniewsk" not in vault.decrypt(message.content_original_enc)


def test_a_case_written_in_a_file_finds_the_queued_message_too(db_session, people):
    from polgate.models import PendingTurn

    worker, first, _ = people
    db_session.add_all(
        [
            FileAsset(
                conversation_id=first.id,
                user_id=worker.id,
                filename="umowa.txt",
                mime_type="text/plain",
                size_bytes=10,
                storage_path="",
                text_original_enc=vault.encrypt(FIRST_IN_ANOTHER_CASE),
                text_sent="Umowa zawarta z <OSOBA_1:narzędnik>.",
                status=FileStatus.APPROVED,
            ),
            PendingTurn(
                conversation_id=first.id,
                user_id=worker.id,
                text_enc=vault.encrypt("Spotkanie z Piotrem Wiśniewskim."),
            ),
        ]
    )
    vault.save_mapping(db_session, first.id, {"<OSOBA_1>": "Piotr Wiśniewski"}, {}, None)
    db_session.commit()

    assert len(subjects.find(db_session, "Piotr Wiśniewski").pending) == 1


def _named_document(session, admin_id, filename, text="Wnioski zatwierdza kierownik działu."):
    from polgate.knowledge import index

    anonymizer = Anonymizer([RegexGuard(), PersonNameGuard()], enabled=set(ENTITY_TYPES))
    return index.ingest(
        session,
        anonymizer,
        get_settings(),
        user_id=admin_id,
        filename=filename,
        text=text,
        mime_type="text/plain",
        size_bytes=60,
    ).document


@pytest.mark.parametrize(
    "filename",
    [
        "regulamin Janem Wróblem.txt",
        "regulamin Jana Wróbla.txt",
        "regulamin Jan-Wróbel.txt",
        "regulamin_Janowi_Wróblowi.txt",
        "regulamin Janem Wro\u0301blem.txt",
        "regulamin JANEM WRÓBLEM.txt",
    ],
)
def test_a_document_title_is_found_exported_and_erased_in_every_case(db_session, people, filename):
    """The base holds the nominative and its tokens carry no case: the title kept the name."""
    worker, _, _ = people
    document = _named_document(db_session, worker.id, filename)

    report = subjects.find(db_session, "Jan Wróbel")
    exported = json.loads(subjects.export(db_session, report))
    subjects.erase(db_session, report)

    assert report.counts()["knowledge_documents"] == 1
    assert [item["document_id"] for item in exported["knowledge_documents"]] == [document.id]
    db_session.refresh(document)
    for title in (document.title, vault.decrypt(document.title_enc)):
        assert ERASED in title
        assert not re.search(r"jan|wr[oó]", title, re.IGNORECASE)
    assert subjects.find(db_session, "Jan Wróbel").found is False


def test_a_title_an_earlier_erasure_left_is_found_again(db_session, people):
    """Its token was erased, the original title was not: no token leads to it any more."""
    from polgate.models import KnowledgeDocument

    worker, _, _ = people
    document = KnowledgeDocument(
        user_id=worker.id,
        title=f"regulamin {ERASED}.txt",
        title_enc=vault.encrypt("regulamin Janem Wróblem.txt"),
    )
    db_session.add(document)
    db_session.commit()

    report = subjects.find(db_session, "Jan Wróbel")
    assert report.found
    exported = json.loads(subjects.export(db_session, report))
    assert exported["knowledge_documents"][0]["title"] == "regulamin Janem Wróblem.txt"
    subjects.erase(db_session, report)

    db_session.refresh(document)
    assert vault.decrypt(document.title_enc) == f"regulamin {ERASED}.txt"


def test_a_surname_alone_in_a_title_goes_with_its_token(db_session, people):
    """No list of spellings has "Wróblem" alone; what stood under the token does."""
    worker, _, _ = people
    document = _named_document(
        db_session, worker.id, "regulamin z Wróblem.txt", "Urlopy zatwierdza Jan Wróbel."
    )

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    db_session.refresh(document)
    assert vault.decrypt(document.title_enc) == f"regulamin z {ERASED}.txt"


def test_another_person_in_a_title_stays(db_session, people):
    worker, _, _ = people
    document = _named_document(db_session, worker.id, "umowa Janem Wróblem i Anną Nowak.txt")

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    db_session.refresh(document)
    assert vault.decrypt(document.title_enc) == f"umowa {ERASED} i Anną Nowak.txt"


@pytest.mark.parametrize(
    ("original", "parts", "expected"),
    [
        ("CV Jan Wróbel.pdf", ["CV ", ".pdf"], ["Jan Wróbel"]),
        ("a X i Y.txt", ["a ", " i ", ".txt"], ["X", "Y"]),
        ("Jan Wróbel Anna Nowak", ["", " ", ""], None),
        ("XY", ["", "", ""], ["X", "Y"]),
        ("XYZ", ["", "", ""], None),
        ("CV.pdf", ["CV", ".pdf"], None),
        ("list.txt", ["CV ", ".pdf"], None),
        ("a X.txt", ["a ", " i ", ".txt"], None),
        ("a X i .txt", ["a ", " i ", ".txt"], None),
    ],
)
def test_what_a_token_stands_for_is_read_only_where_it_is_certain(original, parts, expected):
    spans = subjects._under_tokens(original, parts)
    assert (spans and [original[start:end] for start, end in spans]) == expected


def test_a_name_beside_another_token_leaves_the_masked_name(db_session, people):
    """Which words were whose cannot be told, so none of the original is kept."""
    masked = "<OSOBA_1> <OSOBA_2>.txt"
    encrypted = vault.encrypt("Jan Wróbel Anna Nowak.txt")

    left, title = subjects._erased_name(encrypted, masked, {"<OSOBA_1>": ERASED}, {"Jan Wróbel"})

    assert vault.decrypt(left) == title == f"{ERASED} <OSOBA_2>.txt"


def test_a_file_name_masked_in_part_is_erased_from_the_masked_text_too(db_session, people):
    """The rules alone mask "Janem" in "CV_Janem_Wróblem.txt" and leave the surname beside it."""
    from polgate.models import AttachmentChunk

    worker, first, _ = people
    masked = "CV_<OSOBA_1>_Wróblem i <OSOBA_2>.txt"
    asset = FileAsset(
        conversation_id=first.id,
        user_id=worker.id,
        filename=masked,
        filename_enc=vault.encrypt("CV_Janem_Wróblem i Anną Nowak.txt"),
        mime_type="text/plain",
        size_bytes=20,
        storage_path="",
        text_original_enc=vault.encrypt("Doświadczenie: 5 lat"),
        text_sent=f"{masked}\n\nDoświadczenie: 5 lat",
        status=FileStatus.APPROVED,
    )
    db_session.add(asset)
    vault.save_mapping(
        db_session, first.id, {"<OSOBA_1>": "Janem", "<OSOBA_2>": "Anna Nowak"}, {}, None
    )
    db_session.commit()
    chunk = AttachmentChunk(
        file_id=asset.id,
        conversation_id=first.id,
        position=0,
        text_sent=masked,
        vector=b"",
        embedding_model="test",
    )
    db_session.add(chunk)
    db_session.commit()

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    db_session.refresh(asset)
    db_session.refresh(chunk)
    name = f"CV_{ERASED} i <OSOBA_2>.txt"
    assert (asset.filename, chunk.text_sent) == (name, name)
    assert asset.text_sent == f"{name}\n\nDoświadczenie: 5 lat"
    assert vault.decrypt(asset.filename_enc) == f"CV_{ERASED} i Anną Nowak.txt"


@pytest.mark.parametrize("value", ["CV_Janem_Wróblem.pdf", "CV-Jan-Wróbel.pdf"])
def test_a_file_name_masked_as_one_value_is_erased_with_its_vault_row(db_session, people, value):
    """The language model reads a file name joined with "_" as one name, extension and all."""
    worker, first, _ = people
    asset = FileAsset(
        conversation_id=first.id,
        user_id=worker.id,
        filename="<OSOBA_1>",
        filename_enc=vault.encrypt(value),
        mime_type="application/pdf",
        size_bytes=20,
        storage_path="",
        text_original_enc=vault.encrypt("Doświadczenie: 5 lat"),
        text_sent="<OSOBA_1>\nDoświadczenie: 5 lat",
        status=FileStatus.APPROVED,
    )
    db_session.add(asset)
    vault.save_mapping(db_session, first.id, {"<OSOBA_1>": value}, {"<OSOBA_1>": "PERSON"}, None)
    db_session.commit()

    report = subjects.find(db_session, "Jan Wróbel")
    (item,) = json.loads(subjects.export(db_session, report))["conversations"][0]["files"]
    subjects.erase(db_session, report)

    assert item["filename"] == value
    db_session.refresh(asset)
    assert asset.filename == ERASED
    assert "Wr" not in vault.decrypt(asset.filename_enc)
    assert db_session.exec(select(VaultEntry)).all() == []


def test_a_name_that_left_in_the_clear_is_erased_from_the_masked_columns(db_session, people):
    """With masking off, what was sent and the title are the text as typed, stored unencrypted."""
    from polgate.models import AttachmentChunk

    worker, first, second = people
    typed = "Umowa z Janem Wróblem, a kopia dla <OSOBA_1>."
    first.title = "Umowa z Janem Wróblem"
    asset = FileAsset(
        conversation_id=first.id,
        user_id=worker.id,
        filename="umowa Janem Wróblem.txt",
        mime_type="text/plain",
        size_bytes=20,
        storage_path="",
        text_original_enc=vault.encrypt(typed),
        text_sent=typed,
        status=FileStatus.APPROVED,
    )
    message = Message(
        conversation_id=first.id,
        role=MessageRole.USER,
        content_original_enc=vault.encrypt(typed),
        content_sent=typed,
    )
    second.title = "Anna Nowak pyta o urlop"
    db_session.add_all([first, second, asset, message])
    db_session.commit()
    chunk = AttachmentChunk(
        file_id=asset.id,
        conversation_id=first.id,
        position=0,
        text_sent=typed,
        vector=b"",
        embedding_model="test",
    )
    db_session.add(chunk)
    db_session.commit()

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    for row in (first, second, asset, message, chunk):
        db_session.refresh(row)
    erased = f"Umowa z {ERASED}, a kopia dla <OSOBA_1>."
    assert (message.content_sent, asset.text_sent, chunk.text_sent) == (erased, erased, erased)
    assert first.title == f"Umowa z {ERASED}"
    assert asset.filename == f"umowa {ERASED}.txt"
    assert second.title == "Anna Nowak pyta o urlop"


def test_a_passage_the_masking_let_a_name_into_is_found_and_erased(db_session, people):
    from polgate.models import KnowledgeChunk

    worker, _, _ = people
    document = _named_document(db_session, worker.id, "regulamin.txt")
    chunk = KnowledgeChunk(
        document_id=document.id, position=9, text_sent="Zgody: Jan-Wróbel, <OSOBA_123456789012>."
    )
    db_session.add(chunk)
    db_session.commit()

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    db_session.refresh(chunk)
    assert chunk.text_sent == f"Zgody: {ERASED}, <OSOBA_123456789012>."


def test_a_rejected_file_is_found_by_its_masked_name(db_session, people):
    """Rejecting a file removes its text and its original name; the masked name stays."""
    worker, first, _ = people
    asset = FileAsset(
        conversation_id=first.id,
        user_id=worker.id,
        filename="CV <OSOBA_1>.pdf",
        mime_type="application/pdf",
        size_bytes=20,
        storage_path="",
        status=FileStatus.REJECTED,
    )
    db_session.add(asset)
    vault.save_mapping(db_session, first.id, {"<OSOBA_1>": "Jan Wróbel"}, {}, None)
    db_session.commit()

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    db_session.refresh(asset)
    assert asset.filename == f"CV {ERASED}.pdf"


@pytest.mark.parametrize(
    ("text", "terms"),
    [("Spotkanie z Janem Wróblem", ""), ("Spotkanie o ósmej", "Janem Wróblem")],
)
def test_a_queued_message_is_found_by_a_case_written_nowhere_else(db_session, people, text, terms):
    from polgate.models import PendingTurn

    worker, first, _ = people
    db_session.add(
        PendingTurn(
            conversation_id=first.id,
            user_id=worker.id,
            text_enc=vault.encrypt(text),
            extra_terms_enc=vault.encrypt(terms) if terms else "",
        )
    )
    db_session.commit()

    subjects.erase(db_session, subjects.find(db_session, "Jan Wróbel"))

    assert db_session.exec(select(PendingTurn)).all() == []


@pytest.mark.parametrize(
    ("form", "text"),
    [
        (PESEL, "PESEL 508 101 123 54 do akt"),
        ("508-101-123-54", f"PESEL {PESEL} do akt"),
        ("I C 1234/24", "PESEL I C 1234/24 do akt"),
    ],
)
def test_an_identifier_is_matched_however_it_is_grouped(form, text):
    assert subjects._any_of({form}).sub(ERASED, text) == f"PESEL {ERASED} do akt"


def _spread(session, worker, conversation, name):
    """Store one person's name as typed in a title, a message, a file, a passage and a document."""
    from polgate.models import KnowledgeChunk, KnowledgeDocument

    document = KnowledgeDocument(
        user_id=worker.id,
        title=f"regulamin {name}.txt",
        title_enc=vault.encrypt(f"regulamin {name}.txt"),
    )
    conversation.title = f"Umowa, {name}"
    message = Message(
        conversation_id=conversation.id,
        role=MessageRole.USER,
        content_original_enc=vault.encrypt(f"Umowa, {name}, do podpisu."),
        content_sent=f"Umowa, {name}, do podpisu.",
    )
    asset = FileAsset(
        conversation_id=conversation.id,
        user_id=worker.id,
        filename=f"CV {name}.txt",
        filename_enc=vault.encrypt(f"CV {name}.txt"),
        mime_type="text/plain",
        size_bytes=20,
        storage_path="",
        text_original_enc=vault.encrypt(f"Kandydat: {name}"),
        text_sent=f"CV {name}.txt\n\nKandydat: {name}",
        status=FileStatus.APPROVED,
    )
    session.add_all([conversation, message, asset, document])
    session.commit()
    chunk = KnowledgeChunk(document_id=document.id, position=0, text_sent=f"Zatwierdza {name}.")
    session.add(chunk)
    session.commit()

    def texts():
        for row in (conversation, message, asset, document, chunk):
            session.refresh(row)
        return [
            conversation.title,
            message.content_sent,
            vault.decrypt(message.content_original_enc),
            asset.filename,
            vault.decrypt(asset.filename_enc),
            asset.text_sent,
            vault.decrypt(asset.text_original_enc),
            document.title,
            vault.decrypt(document.title_enc),
            chunk.text_sent,
        ]

    return texts


@pytest.mark.parametrize(
    ("asked", "written", "other"),
    [
        ("Jan Nowak", "Jan Nowak", "Jan Nowakowski"),
        ("Jan Nowak", "Janem Nowakiem", "Jana Nowakowskiego"),
        ("Jan Nowak", "JAN_NOWAK", "JAN_NOWAKOWSKI"),
        ("Jan Nowakowski", "Janem Nowakowskim", "Jan Nowak"),
        ("Jan Nowak", "Jan-Nowak", "Jan Nowaḱ"),
        ("Jan Nowak", "Jana Nowaka", "Jana Nowaka2"),
        ("Anna Nowak", "Anną Nowak", "Marianna Nowak"),
        ("Anna Nowak", "Anny Nowak", "Anny Nowak-Kowalskiej"),
        ("Nowak", "Nowakiem", "Nowakowskiego"),
        ("Kowalska", "Kowalską", "Kowalskaja"),
    ],
)
def test_a_longer_surname_is_another_person(db_session, people, asked, written, other):
    """A request for Jan Nowak exported Jan Nowakowski's texts and left "[...]owski" in them."""
    worker, first, second = people
    theirs = _spread(db_session, worker, first, written)
    others = _spread(db_session, worker, second, other)
    before = others()

    report = subjects.find(db_session, asked)
    exported = subjects.export(db_session, report)
    counts = subjects.erase(db_session, report)

    assert others() == before
    assert other not in exported
    assert [counts[key] for key in ("conversations", "messages", "files")] == [1, 1, 1]
    assert counts["knowledge_documents"] == counts["knowledge_passages"] == 1
    assert all(ERASED in text and written not in text for text in theirs())


async def test_a_longer_surname_keeps_its_vault_row_and_its_token(db_session, people):
    worker, first, second = people
    for conversation, name in ((first, "Janem Nowakiem"), (second, "Janem Nowakiem-Kowalskim")):
        await _turn(db_session, worker, conversation, f"Umowa z {name}.")
    query = select(Message).where(Message.conversation_id == second.id)
    kept = [vault.decrypt(m.content_original_enc) for m in db_session.exec(query)]

    report = subjects.find(db_session, "Jan Nowak")
    subjects.erase(db_session, report)

    assert set(report.tokens) == {first.id}
    assert [vault.decrypt(m.content_original_enc) for m in db_session.exec(query)] == kept
    rows = db_session.exec(select(VaultEntry)).all()
    assert [vault.decrypt(row.value_enc) for row in rows] == ["Jan Nowak-Kowalski"]


@pytest.mark.parametrize(
    ("asked", "text"),
    [
        ("50810112354", "nr 150810112354"),
        ("50810112354", "nr 508101123549"),
        ("50810112354", "nr 508-101-123-549"),
        ("601234567", "tel. 48601234567"),
        ("601234567", "nr 9900486012345678"),
        ("I C 1234/24", "XI C 1234/24"),
        ("I C 1234/24", "I C 1234/245"),
        ("12345", "nr 123456"),
        ("jan@example.com", "xjan@example.com"),
        ("jan@example.com", "anna.jan@example.com"),
        ("jan@example.com", "anna-jan@example.com"),
        ("jan@example.com", "jan@example.com.pl"),
        ("jan@example.com", "jan@example.community"),
        ("jan@example.com", "jan@example.com-sklep.pl"),
        ("601234567@example.com", "601234567@example.com.pl"),
        ("ul. Lipowa 5", "ul. Lipowa 55"),
        ("ul. Lipowa 5", "ul. Lipowa 5a"),
    ],
)
def test_a_value_inside_a_longer_one_is_not_the_one_asked_about(asked, text):
    assert subjects._any_of({asked}).search(text) is None


@pytest.mark.parametrize(
    ("asked", "text"),
    [
        ("Jan Nowak", "CV_{}.pdf"),
        ("Jan Nowak", "2024_{}_2.pdf"),
        ("Jan Nowak", "({}, {})"),
        ("50810112354", "PESEL{}r."),
        ("50810112354", "{}_2024.pdf"),
        ("1234563218", "PL{}"),
        ("601234567", "+48{}, 0048{}, +48 {}"),
        ("12345", "ID{}"),
        ("jan@example.com", "mailto:{}."),
        ("jan@example.com", "Adres: {}.Proszę pisać"),
        ("jan@example.com", "{}.pdf"),
        ("jan@example.com", "<{}>, {}-Anna"),
        ("(Jan Nowak)", "x{}x"),
    ],
)
def test_a_value_beside_other_words_is_found(asked, text):
    filled = text.replace("{}", asked)
    assert subjects._any_of({asked}).sub(ERASED, filled) == text.replace("{}", ERASED)


@pytest.mark.parametrize("text", ["JAN NOWAK-umowa", "umowa-jan-nowak-Lublin.pdf", "Jan.Nowak.pdf"])
def test_a_name_is_found_in_capitals_and_joined(text):
    assert ERASED in subjects._any_of({"Jan Nowak"}).sub(ERASED, text)
