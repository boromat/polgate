"""Chat, upload and admin flows through the HTTP layer."""

import json
from pathlib import Path

import pytest
from sqlmodel import Session, select

from polgate.auth.passwords import hash_password, verify_password
from polgate.db import get_engine
from polgate.models import (
    Conversation,
    FileAsset,
    FileStatus,
    HilMode,
    Message,
    Policy,
    User,
)

#: What the browser's EventSource sends, and the stream insists on.
STREAM = {"Accept": "text/event-stream"}


def _conversation_id() -> int:
    with Session(get_engine()) as session:
        return session.exec(select(Conversation)).first().id


def test_chat_creates_a_conversation_on_first_visit(admin_client):
    response = admin_client.get("/chat")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/chat/")


def test_conversation_page_renders_the_composer(admin_client):
    admin_client.get("/chat")
    page = admin_client.get(f"/chat/{_conversation_id()}")
    assert page.status_code == 200
    assert 'id="composer-text"' in page.text
    assert "Dane osobowe są maskowane przed wysłaniem do modelu." in page.text


def test_another_users_conversation_is_not_reachable(admin_client):
    admin_client.get("/chat")
    with Session(get_engine()) as session:
        other = User(username="other", password_hash="x")
        session.add(other)
        session.commit()
        session.refresh(other)
        conversation = Conversation(user_id=other.id)
        session.add(conversation)
        session.commit()
        foreign_id = conversation.id
    assert admin_client.get(f"/chat/{foreign_id}").status_code == 404


def test_review_policy_shows_the_mask_before_sending(admin_client):
    with Session(get_engine()) as session:
        policy = session.exec(select(Policy)).first() or Policy()
        policy.hil_chat = HilMode.REVIEW
        session.add(policy)
        session.commit()

    admin_client.get("/chat")
    response = admin_client.post(
        f"/chat/{_conversation_id()}/send", data={"text": "PESEL 50810112354", "extra_terms": ""}
    )
    assert response.status_code == 200
    assert "&lt;PESEL_1&gt;" in response.text
    assert "50810112354" not in response.text.split("<pre>")[1].split("</pre>")[0]
    # The kinds are named as on the policy page, and the message can go back to be corrected.
    assert 'title="PESEL">PESEL &times;1' in response.text
    assert "data-review-edit" in response.text


def test_upload_masks_the_document_before_it_can_be_attached(admin_client):
    admin_client.get("/chat")
    conversation_id = _conversation_id()
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("klient.txt", b"Jan, PESEL 50810112354", "text/plain")},
    )
    assert response.status_code == 200

    with Session(get_engine()) as session:
        asset = session.exec(select(FileAsset)).one()
    assert "50810112354" not in asset.text_sent
    assert "<PESEL_1>" in asset.text_sent
    assert asset.status is FileStatus.PENDING_REVIEW


def test_an_upload_saved_as_utf16_is_masked_like_any_other(admin_client):
    """PowerShell 5.1 and Notepad save text as UTF-16; it reached the provider unmasked."""
    admin_client.get("/chat")
    admin_client.post(
        f"/files/upload?conversation_id={_conversation_id()}",
        files={"file": ("eksport.txt", "Jan, PESEL 50810112354".encode("utf-16"), "text/plain")},
    )

    with Session(get_engine()) as session:
        asset = session.exec(select(FileAsset)).one()
    assert "50810112354" not in asset.text_sent
    assert "<PESEL_1>" in asset.text_sent


def test_an_upload_name_is_kept_masked_at_rest_and_shown_whole_to_its_owner(admin_client):
    """A file name is often the most personal part of an upload, so it is stored like the text."""
    from polgate.vault import store as vault

    admin_client.get("/chat")
    response = admin_client.post(
        f"/files/upload?conversation_id={_conversation_id()}",
        files={"file": ("CV Jan Kowalski.txt", b"Doswiadczenie: 5 lat", "text/plain")},
    )

    with Session(get_engine()) as session:
        asset = session.exec(select(FileAsset)).one()
    assert "Kowalski" not in asset.filename
    assert "<OSOBA_1>" in asset.filename
    assert vault.decrypt(asset.filename_enc) == "CV Jan Kowalski.txt"
    assert "CV Jan Kowalski.txt" in response.text


def test_an_upload_stores_a_surname_written_alone_as_a_person(admin_client):
    """From polanon 0.5.0 "Kowalskiemu" here is <OSOBA_1:nazwisko:celownik>, Jan Kowalski's."""
    from polgate.models import VaultEntry
    from polgate.vault import store as vault

    admin_client.get("/chat")
    admin_client.post(
        f"/files/upload?conversation_id={_conversation_id()}",
        files={
            "file": (
                "urlop.txt",
                "Jan Kowalski prosi o urlop. Przekaż Kowalskiemu dokumenty.".encode(),
                "text/plain",
            )
        },
    )

    with Session(get_engine()) as session:
        rows = session.exec(select(VaultEntry)).all()
        types = {vault.decrypt(row.value_enc): row.entity_type for row in rows}
    assert types["Jan Kowalski"] == types["Kowalskiemu"] == "PERSON"


def test_unsupported_upload_is_reported_to_the_user(admin_client):
    admin_client.get("/chat")
    response = admin_client.post(
        f"/files/upload?conversation_id={_conversation_id()}",
        files={"file": ("a.zip", b"PK\x03\x04", "application/zip")},
    )
    assert response.status_code == 400
    assert "Nieobsługiwany" in response.text


def test_admin_can_change_the_policy(admin_client):
    response = admin_client.post(
        "/admin/policy",
        data={
            "hil_chat": "review",
            "hil_files": "auto",
            "judge_fallback": "block",
            "vault_ttl_days": "7",
            "entities": ["PERSON", "PESEL"],
            "denylist": "ACME",
            "allowlist": "Facebook\nCanva",
        },
    )
    assert response.status_code == 303
    with Session(get_engine()) as session:
        policy = session.exec(select(Policy)).one()
    assert policy.hil_chat is HilMode.REVIEW
    assert policy.judge_enabled is False
    assert policy.vault_ttl_days == 7
    assert policy.enabled_entities == "PERSON,PESEL"
    assert policy.allowlist == "Facebook\nCanva"


def test_the_policy_page_offers_both_name_lists(admin_client):
    page = admin_client.get("/admin/policy").text
    assert 'name="denylist"' in page
    assert 'name="allowlist"' in page
    assert "Facebook" in page


def test_a_new_policy_leaves_the_big_platforms_unmasked(db_session):
    """A marketing team's "zrób post na Facebooku" went out as "zrób post na <FIRMA_1>"."""
    from polgate.web.chat import build_anonymizer

    anonymizer = build_anonymizer(db_session)
    assert anonymizer.allowlist is not None
    assert anonymizer.allowlist.allows("Facebooku")
    assert anonymizer.allowlist.allows("Google Ads")
    assert not anonymizer.allowlist.allows("ACME")


def test_admin_can_create_and_disable_an_account(admin_client):
    admin_client.post(
        "/admin/users",
        data={
            "username": "nowy",
            "password": "dostatecznie-dlugie",
            "role": "user",
            "language": "pl",
        },
    )
    with Session(get_engine()) as session:
        created = session.exec(select(User).where(User.username == "nowy")).one()
    assert created.is_active

    admin_client.post(f"/admin/users/{created.id}/toggle")
    with Session(get_engine()) as session:
        assert session.get(User, created.id).is_active is False


def test_admin_cannot_create_an_account_with_a_short_password(admin_client):
    response = admin_client.post(
        "/admin/users",
        data={"username": "krotki", "password": "abc", "role": "user", "language": "pl"},
    )
    assert response.status_code == 400
    with Session(get_engine()) as session:
        assert session.exec(select(User).where(User.username == "krotki")).first() is None


def test_admin_can_reset_another_accounts_password(admin_client):
    admin_client.post(
        "/admin/users",
        data={
            "username": "zapominalski",
            "password": "pierwsze-haslo",
            "role": "user",
            "language": "pl",
        },
    )
    with Session(get_engine()) as session:
        target = session.exec(select(User).where(User.username == "zapominalski")).one()

    response = admin_client.post(
        f"/admin/users/{target.id}/password", data={"password": "zupelnie-inne-haslo"}
    )
    assert response.status_code == 303
    with Session(get_engine()) as session:
        refreshed = session.get(User, target.id)
    assert verify_password("zupelnie-inne-haslo", refreshed.password_hash)


def test_admin_cannot_disable_themselves(admin_client):
    with Session(get_engine()) as session:
        admin = session.exec(select(User).where(User.username == "admin")).one()
    assert admin_client.post(f"/admin/users/{admin.id}/toggle").status_code == 400


def test_audit_page_lists_recorded_events(admin_client):
    assert "login" in admin_client.get("/admin/audit").text


def test_queued_message_is_stored_encrypted_until_it_streams(admin_client):
    """The hand-off between sending and streaming must survive a worker restart, encrypted."""
    from polgate.models import PendingTurn
    from polgate.vault import store as vault

    admin_client.get("/chat")
    conversation_id = _conversation_id()
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "PESEL 50810112354", "extra_terms": "", "approved": "1"},
    )
    with Session(get_engine()) as session:
        row = session.exec(select(PendingTurn)).one()
    assert "50810112354" not in row.text_enc
    assert vault.decrypt(row.text_enc) == "PESEL 50810112354"


def test_surrounding_whitespace_is_dropped_before_the_message_is_queued(admin_client):
    """Blank lines left by an Enter pressed in hope of sending used to reach the stored preview."""
    from polgate.models import PendingTurn
    from polgate.vault import store as vault

    admin_client.get("/chat")
    conversation_id = _conversation_id()
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "  co teraz?\n\n\n", "extra_terms": "", "approved": "1"},
    )
    with Session(get_engine()) as session:
        row = session.exec(select(PendingTurn)).one()
    assert vault.decrypt(row.text_enc) == "co teraz?"


def test_a_message_with_nothing_masked_says_so(admin_client):
    """The reported leak went unnoticed because a message with no tokens looked like any other."""
    from polgate.models import MessageRole
    from polgate.vault import store as vault

    admin_client.get("/chat")
    conversation_id = _conversation_id()
    with Session(get_engine()) as session:
        for text, sent, count in (
            ("co to jest SEO?", "co to jest SEO?", 0),
            ("zadzwoń do Jana Kowalskiego", "zadzwoń do <OSOBA_1>", 1),
        ):
            session.add(
                Message(
                    conversation_id=conversation_id,
                    role=MessageRole.USER,
                    content_original_enc=vault.encrypt(text),
                    content_sent=sent,
                    entity_count=count,
                )
            )
        session.commit()

    page = admin_client.get(f"/chat/{conversation_id}").text
    assert page.count("nic nie zamaskowano") == 1
    assert "data-local-time" in page
    assert "+00:00" in page


def test_sending_twice_leaves_only_the_latest_queued_message(admin_client):
    from polgate.models import PendingTurn

    admin_client.get("/chat")
    conversation_id = _conversation_id()
    for text in ("pierwsza", "druga"):
        admin_client.post(
            f"/chat/{conversation_id}/send",
            data={"text": text, "extra_terms": "", "approved": "1"},
        )
    with Session(get_engine()) as session:
        rows = session.exec(select(PendingTurn)).all()
    assert len(rows) == 1


def test_streaming_without_a_queued_message_conflicts(admin_client):
    admin_client.get("/chat")
    response = admin_client.get(f"/chat/{_conversation_id()}/stream", headers=STREAM)
    assert response.status_code == 409


def test_approving_a_file_reports_it_on_the_next_page(admin_client):
    """The redirect carries a whitelisted key, so the chat page can say what happened."""
    admin_client.get("/chat")
    conversation_id = _conversation_id()
    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("notatka.txt", b"Jan Kowalski", "text/plain")},
    )
    with Session(get_engine()) as session:
        file_id = session.exec(select(FileAsset)).one().id

    response = admin_client.post(f"/files/{file_id}/approve")
    assert response.headers["location"].endswith("flash=files.approved_flash")

    page = admin_client.get(f"/chat/{conversation_id}?flash=files.approved_flash")
    assert "Plik dołączony do rozmowy." in page.text


def test_an_unknown_flash_value_is_ignored(admin_client):
    """A crafted link must not be able to put arbitrary text on the page."""
    admin_client.get("/chat")
    page = admin_client.get(f"/chat/{_conversation_id()}?flash=Twoje+konto+wygasło")
    assert "wygasło" not in page.text


def test_chat_page_exposes_a_skip_link_and_a_main_landmark(admin_client):
    admin_client.get("/chat")
    page = admin_client.get(f"/chat/{_conversation_id()}")
    assert 'class="skip-link"' in page.text
    assert 'id="main"' in page.text


def _open_conversation(client) -> int:
    """Create a conversation the way the interface does, and return its id."""
    response = client.get("/chat")
    return int(response.headers["location"].rsplit("/", 1)[1])


def _fake_stream(chunks):
    async def stream_chat(messages, **kwargs):
        _fake_stream.sent = messages
        for chunk in chunks:
            yield chunk

    return stream_chat


def test_streaming_returns_the_preview_then_the_restored_answer(admin_client, monkeypatch):
    """The provider sees tokens; the employee gets the original name back in the answer."""
    from polgate.llm import router

    monkeypatch.setattr(
        router, "stream_chat", _fake_stream(["Dzień dobry <OSO", "BA_1>, faktura gotowa."])
    )
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "Napisz do Jan Kowalski, PESEL 50810112354", "extra_terms": ""},
    )

    body = admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM).text

    assert "<PESEL_1>" in body
    assert "50810112354" not in body
    assert "Jan Kowalski, faktura gotowa." in body
    assert "event: done" in body
    payload = str(_fake_stream.sent)
    assert "50810112354" not in payload
    assert "Jan Kowalski" not in payload


def test_a_finished_answer_is_sent_and_shown_again_as_markdown(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["**Gotowe**, ", "<OSOBA_1>."]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send", data={"text": "Napisz do Jan Kowalski", "extra_terms": ""}
    )

    body = admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM).text

    done = next(line for line in body.splitlines() if line.startswith("data:") and "html" in line)
    assert "<strong>Gotowe</strong>, Jan Kowalski." in json.loads(done[5:])["html"]
    page = admin_client.get(f"/chat/{conversation_id}").text
    assert '<div class="bubble prose"><p><strong>Gotowe</strong>, Jan Kowalski.</p>' in page


def test_the_preview_shows_the_original_beside_what_was_sent(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send", data={"text": "PESEL 50810112354", "extra_terms": ""}
    )
    admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM)

    with Session(get_engine()) as session:
        message = session.exec(select(Message).order_by(Message.id)).first()
    body = admin_client.get(f"/chat/{conversation_id}/messages/{message.id}/preview").text
    assert "50810112354" in body
    assert "&lt;PESEL_1&gt;" in body or '<span class="token">' in body


def test_a_conversation_belonging_to_someone_else_is_not_found(admin_client):
    with Session(get_engine()) as session:
        stranger = User(username="obcy", password_hash="x")
        session.add(stranger)
        session.commit()
        session.refresh(stranger)
        other = Conversation(user_id=stranger.id)
        session.add(other)
        session.commit()
        session.refresh(other)
    assert admin_client.get(f"/chat/{other.id}").status_code == 404


def test_extra_terms_from_the_composer_are_masked_too(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "Projekt Wichura rusza w maju", "extra_terms": "Wichura"},
    )
    body = admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM).text
    assert "<FIRMA_1>" in body
    assert "Wichura" not in str(_fake_stream.sent)


def test_rejecting_a_file_deletes_the_stored_bytes(admin_client):
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("notatka.txt", b"Jan Kowalski, PESEL 50810112354", "text/plain")},
    )
    with Session(get_engine()) as session:
        asset = session.exec(select(FileAsset)).one()
    stored = Path(asset.storage_path)
    assert stored.exists()

    response = admin_client.post(f"/files/{asset.id}/reject")

    assert response.headers["location"].endswith("flash=files.rejected_flash")
    assert not stored.exists()
    with Session(get_engine()) as session:
        assert session.get(FileAsset, asset.id).status is FileStatus.REJECTED


def test_an_upload_over_the_size_limit_is_refused(admin_client, monkeypatch):
    from polgate.web import files as files_web

    monkeypatch.setattr(files_web, "MAX_BYTES", 64)
    conversation_id = _open_conversation(admin_client)
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("duzy.txt", b"x" * 512, "text/plain")},
    )
    assert response.status_code == 413
    with Session(get_engine()) as session:
        assert session.exec(select(FileAsset)).all() == []


def test_someone_elses_file_cannot_be_reviewed_or_approved(admin_client):
    with Session(get_engine()) as session:
        stranger = User(username="obca", password_hash="x")
        session.add(stranger)
        session.commit()
        session.refresh(stranger)
        conversation = Conversation(user_id=stranger.id)
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
        asset = FileAsset(
            conversation_id=conversation.id,
            user_id=stranger.id,
            filename="cudze.txt",
            mime_type="text/plain",
            size_bytes=1,
            storage_path="/nie/istnieje",
        )
        session.add(asset)
        session.commit()
        session.refresh(asset)

    assert admin_client.get(f"/files/{asset.id}/review").status_code == 404
    assert admin_client.post(f"/files/{asset.id}/approve").status_code == 404


def test_uploading_into_someone_elses_conversation_is_refused(admin_client):
    with Session(get_engine()) as session:
        stranger = session.exec(select(User).where(User.username == "obca")).first()
        if stranger is None:
            stranger = User(username="obca", password_hash="x")
            session.add(stranger)
            session.commit()
            session.refresh(stranger)
        conversation = Conversation(user_id=stranger.id)
        session.add(conversation)
        session.commit()
        session.refresh(conversation)

    response = admin_client.post(
        f"/files/upload?conversation_id={conversation.id}",
        files={"file": ("notatka.txt", b"tekst", "text/plain")},
    )
    assert response.status_code == 404


def test_the_review_page_shows_the_original_next_to_the_mask(admin_client):
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("cv.txt", b"PESEL 50810112354", "text/plain")},
    )
    with Session(get_engine()) as session:
        asset = session.exec(select(FileAsset).order_by(FileAsset.id.desc())).first()

    body = admin_client.get(f"/files/{asset.id}/review").text
    assert "50810112354" in body
    assert "PESEL_1" in body


def test_the_admin_pages_are_closed_to_ordinary_employees(app_client):
    with Session(get_engine()) as session:
        session.add(User(username="pracownik", password_hash=hash_password("dlugie-haslo-x")))
        session.commit()
    app_client.post("/login", data={"username": "pracownik", "password": "dlugie-haslo-x"})
    assert app_client.get("/admin").status_code == 403
    assert app_client.get("/admin/users").status_code == 403


def test_toggling_or_resetting_an_account_that_does_not_exist_is_a_404(admin_client):
    assert admin_client.post("/admin/users/9999/toggle").status_code == 404
    assert (
        admin_client.post(
            "/admin/users/9999/password", data={"password": "dlugie-haslo"}
        ).status_code
        == 404
    )


def test_the_audit_page_filters_by_event_and_pages(admin_client):
    filtered = admin_client.get("/admin/audit?event=login&page=0")
    assert filtered.status_code == 200
    assert "login" in filtered.text
    assert admin_client.get("/admin/audit?page=-3").status_code == 200


def test_a_duplicate_username_is_refused(admin_client):
    data = {"username": "bliźniak", "password": "dostatecznie-dlugie", "role": "user"}
    assert admin_client.post("/admin/users", data=data).status_code == 303
    assert admin_client.post("/admin/users", data=data).status_code == 409


def test_a_conversation_with_a_file_waiting_for_review_still_renders(admin_client):
    """The list of pending files is rendered from a partial, and it has to get its variable."""
    conversation_id = _open_conversation(admin_client)
    with Session(get_engine()) as session:
        policy = session.exec(select(Policy)).first() or Policy()
        policy.hil_files = HilMode.REVIEW
        session.add(policy)
        session.commit()

    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("umowa.txt", b"PESEL 50810112354", "text/plain")},
    )

    page = admin_client.get(f"/chat/{conversation_id}")
    assert page.status_code == 200
    assert "umowa.txt" in page.text
    assert "/review" in page.text


def test_a_rejected_file_is_still_listed_on_the_chat_page(admin_client):
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("odrzucony.txt", b"PESEL 50810112354", "text/plain")},
    )
    with Session(get_engine()) as session:
        asset = session.exec(select(FileAsset).order_by(FileAsset.id.desc())).first()
    admin_client.post(f"/files/{asset.id}/reject")

    page = admin_client.get(f"/chat/{conversation_id}")
    assert page.status_code == 200
    assert "odrzucony.txt" in page.text


def test_the_terms_an_employee_asks_to_mask_are_stored_encrypted(admin_client):
    """Those words are the ones the employee singled out as sensitive; storing them plainly is worse
    than storing the message."""
    from polgate.models import PendingTurn
    from polgate.vault import store as vault

    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "Projekt rusza w maju", "extra_terms": "Wichura", "approved": "1"},
    )

    with Session(get_engine()) as session:
        row = session.exec(select(PendingTurn)).one()
    assert "Wichura" not in row.extra_terms_enc
    assert vault.decrypt(row.extra_terms_enc) == "Wichura"


def test_the_audit_row_records_which_stage_two_backend_ran(admin_client, monkeypatch):
    """With the remote judge the masked text leaves the network too, so the log has to say so."""
    from polgate.llm import router
    from polgate.models import AuditEvent

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send", data={"text": "PESEL 50810112354", "extra_terms": ""}
    )
    admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM)

    with Session(get_engine()) as session:
        event = session.exec(select(AuditEvent).where(AuditEvent.event == "message_sent")).first()
    assert event.detail == "judge=mock"


def test_a_disabled_judge_is_recorded_as_off(admin_client, monkeypatch):
    from polgate.llm import router
    from polgate.models import AuditEvent

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    with Session(get_engine()) as session:
        policy = session.exec(select(Policy)).first() or Policy()
        policy.judge_enabled = False
        session.add(policy)
        session.commit()

    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send", data={"text": "PESEL 50810112354", "extra_terms": ""}
    )
    admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM)

    with Session(get_engine()) as session:
        events = session.exec(select(AuditEvent).where(AuditEvent.event == "message_sent")).all()
    assert events[-1].detail == "judge=off"


def test_the_audit_page_shows_entity_counts_as_labels(admin_client, monkeypatch):
    """The admin reads which kinds of data went out masked, not a JSON string."""
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send", data={"text": "PESEL 50810112354", "extra_terms": ""}
    )
    admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM)

    page = admin_client.get("/admin/audit?event=message_sent").text
    assert '<span class="code">PESEL</span> 1' in page
    assert "{&#34;PESEL&#34;" not in page
    assert '{"PESEL"' not in page


def _stored_uploads() -> list[Path]:
    from polgate.config import get_settings

    upload_dir = get_settings().upload_dir
    return sorted(upload_dir.iterdir()) if upload_dir.exists() else []


def test_a_damaged_upload_is_reported_and_leaves_nothing_on_disk(admin_client):
    conversation_id = _open_conversation(admin_client)
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("umowa.docx", b"PESEL 50810112354, not a zip", "application/msword")},
    )
    assert response.status_code == 400
    assert "Nie udało się odczytać pliku" in response.text
    assert _stored_uploads() == []
    with Session(get_engine()) as session:
        assert session.exec(select(FileAsset)).all() == []


def test_an_upload_held_by_the_judge_leaves_nothing_on_disk(admin_client, monkeypatch):
    """Under the 'block' fallback a judge that is down stops the file, and the file must go."""
    from polanon import JudgeError

    from polgate.models import AuditEvent
    from polgate.web import files as files_web

    class _Blocked:
        async def anonymize(self, text, mapping):
            raise JudgeError("judge unreachable")

    monkeypatch.setattr(files_web, "build_anonymizer", lambda session: _Blocked())
    conversation_id = _open_conversation(admin_client)
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("klient.txt", b"PESEL 50810112354", "text/plain")},
    )
    assert response.status_code == 503
    assert "Plik nie został zapisany" in response.text
    assert _stored_uploads() == []
    with Session(get_engine()) as session:
        events = [row.event for row in session.exec(select(AuditEvent)).all()]
    assert "file_blocked_judge" in events


def test_an_unexpected_failure_still_removes_the_stored_upload(admin_client, monkeypatch):
    from polgate.web import files as files_web

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(files_web.vault, "save_mapping", broken)
    conversation_id = _open_conversation(admin_client)
    with pytest.raises(RuntimeError, match="disk full"):
        admin_client.post(
            f"/files/upload?conversation_id={conversation_id}",
            files={"file": ("klient.txt", b"PESEL 50810112354", "text/plain")},
        )
    assert _stored_uploads() == []


def test_a_file_the_hub_cannot_read_is_never_written(admin_client, monkeypatch):
    """The stored name used to keep whatever followed the last dot of the employee's file name."""
    from polgate.web import files as files_web

    written = []
    real_store = files_web.store_upload

    def recording_store(payload, suffix):
        written.append(suffix)
        return real_store(payload, suffix)

    monkeypatch.setattr(files_web, "store_upload", recording_store)
    conversation_id = _open_conversation(admin_client)
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("CV.Jan Kowalski", b"x", "text/plain")},
    )
    assert response.status_code == 400
    assert "Nieobsługiwany" in response.text
    assert written == []


def test_a_stored_upload_is_named_by_a_random_id_and_a_known_ending(admin_client):
    import re

    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("Jan Kowalski.TXT", b"notatka", "text/plain")},
    )
    (stored,) = _stored_uploads()
    assert re.fullmatch(r"[0-9a-f]{32}\.txt", stored.name)


def test_a_document_is_read_off_the_event_loop(admin_client, monkeypatch):
    """Parsing a large file on the loop held every other employee's requests until it finished."""
    import asyncio

    from polgate.web import files as files_web

    seen: list[bool] = []

    def recording_extract(path, mime, filename):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen.append(False)
        else:
            seen.append(True)
        return "notatka"

    monkeypatch.setattr(files_web, "extract_text", recording_extract)
    conversation_id = _open_conversation(admin_client)
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("notatka.txt", b"notatka", "text/plain")},
    )
    assert response.status_code == 200
    assert seen == [False]


def _upload_for_review(client) -> int:
    conversation_id = _open_conversation(client)
    with Session(get_engine()) as session:
        policy = session.exec(select(Policy)).first() or Policy()
        policy.hil_files = HilMode.REVIEW
        session.add(policy)
        session.commit()
    client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("tajny.txt", b"Tajny dokument ZXQ-MARKER", "text/plain")},
    )
    with Session(get_engine()) as session:
        return session.exec(select(FileAsset)).one().id


def test_a_rejected_file_cannot_be_approved_again(admin_client):
    """A review tab left open, or the back button, must not attach what was turned down."""
    file_id = _upload_for_review(admin_client)
    admin_client.post(f"/files/{file_id}/reject")

    response = admin_client.post(f"/files/{file_id}/approve")

    assert response.status_code == 409
    with Session(get_engine()) as session:
        assert session.get(FileAsset, file_id).status is FileStatus.REJECTED


def test_rejecting_a_file_drops_its_extracted_text(admin_client):
    file_id = _upload_for_review(admin_client)
    admin_client.post(f"/files/{file_id}/reject")

    with Session(get_engine()) as session:
        asset = session.get(FileAsset, file_id)
    assert asset.text_original_enc == ""
    assert asset.text_sent == ""


def test_rejecting_a_file_drops_the_passages_indexed_from_it(admin_client):
    from polgate.models import AttachmentChunk, AuditEvent

    file_id = _upload_for_review(admin_client)
    with Session(get_engine()) as session:
        asset = session.get(FileAsset, file_id)
        session.add(
            AttachmentChunk(
                file_id=file_id,
                conversation_id=asset.conversation_id,
                position=0,
                text_sent="fragment",
                vector=bytes(4),
                embedding_model="bge-m3",
            )
        )
        session.commit()

    admin_client.post(f"/files/{file_id}/reject")

    with Session(get_engine()) as session:
        assert session.exec(select(AttachmentChunk)).all() == []
        event = session.exec(select(AuditEvent).where(AuditEvent.event == "file_rejected")).one()
    assert event.detail == f"file_id={file_id} passages=1"


def test_the_review_page_of_a_rejected_file_offers_nothing_to_approve(admin_client):
    file_id = _upload_for_review(admin_client)
    admin_client.post(f"/files/{file_id}/reject")

    page = admin_client.get(f"/files/{file_id}/review")

    assert page.status_code == 200
    assert "Plik odrzucony i usunięty." in page.text
    assert f"/files/{file_id}/approve" not in page.text
    assert "ZXQ-MARKER" not in page.text


def test_an_approved_file_can_be_reviewed_but_offers_no_second_approval(admin_client):
    file_id = _upload_for_review(admin_client)
    admin_client.post(f"/files/{file_id}/approve")

    page = admin_client.get(f"/files/{file_id}/review")

    assert "ZXQ-MARKER" in page.text
    assert f"/files/{file_id}/approve" not in page.text


def test_an_account_with_a_role_the_form_never_offers_is_refused(admin_client):
    response = admin_client.post(
        "/admin/users",
        data={"username": "nowy", "password": "dlugie-haslo-123", "role": "superuser"},
        headers={"Accept": "text/html"},
    )
    assert response.status_code == 400
    with Session(get_engine()) as session:
        assert session.exec(select(User).where(User.username == "nowy")).first() is None


@pytest.mark.parametrize("field", ["hil_chat", "hil_files", "judge_fallback"])
def test_a_policy_value_the_form_never_offers_changes_nothing(admin_client, field):
    admin_client.get("/admin/policy")
    with Session(get_engine()) as session:
        before = session.exec(select(Policy)).one().model_dump()

    response = admin_client.post(
        "/admin/policy",
        data={field: "bogus", "denylist": "Projekt Wichura"},
        headers={"Accept": "text/html"},
    )

    assert response.status_code == 400
    with Session(get_engine()) as session:
        assert session.exec(select(Policy)).one().model_dump() == before


def test_a_link_to_the_creation_address_creates_nothing(admin_client):
    """Lax cookies travel with a link from another site, so a GET must not change anything."""
    conversation_id = _open_conversation(admin_client)

    response = admin_client.get("/chat/new", headers={"Sec-Fetch-Site": "cross-site"})

    assert response.headers["location"] == "/chat"
    with Session(get_engine()) as session:
        assert [c.id for c in session.exec(select(Conversation)).all()] == [conversation_id]


def test_the_sidebar_creates_a_conversation_with_a_post(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    first = _open_conversation(admin_client)
    admin_client.post(f"/chat/{first}/send", data={"text": "Cześć", "extra_terms": ""})
    response = admin_client.post("/chat/new", headers={"Sec-Fetch-Site": "same-origin"})
    assert response.headers["location"] != f"/chat/{first}"
    page = admin_client.get(response.headers["location"]).text
    assert 'method="post" action="/chat/new"' in page


def test_a_link_from_another_site_cannot_start_a_queued_turn(admin_client):
    """The stream sends the queued message to the provider, so it is checked like a post."""
    from polgate.models import PendingTurn

    conversation_id = _open_conversation(admin_client)
    admin_client.post(f"/chat/{conversation_id}/send", data={"text": "Jan Kowalski"})

    response = admin_client.get(
        f"/chat/{conversation_id}/stream", headers={**STREAM, "Sec-Fetch-Site": "cross-site"}
    )

    assert response.status_code == 403
    with Session(get_engine()) as session:
        assert len(session.exec(select(PendingTurn)).all()) == 1


def test_an_office_file_that_unpacks_too_far_is_refused_with_a_reason(admin_client, monkeypatch):
    import io

    from docx import Document

    from polgate.files import extract

    monkeypatch.setattr(extract, "MAX_PARSED_XML_BYTES", 1_000)
    document = Document()
    document.add_paragraph("PESEL 50810112354 " * 200)
    buffer = io.BytesIO()
    document.save(buffer)
    conversation_id = _open_conversation(admin_client)
    response = admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("umowa.docx", buffer.getvalue(), "application/msword")},
    )
    assert response.status_code == 400
    assert "Po rozpakowaniu ten plik jest zbyt duży" in response.text
    assert _stored_uploads() == []


async def test_a_cancelled_upload_is_removed_once_its_reader_lets_go(admin_client, monkeypatch):
    """A browser that goes away cancels the request, not the thread still reading the file."""
    import asyncio
    import contextlib
    import threading

    import httpx

    from polgate.web import files as files_web

    started, release = threading.Event(), threading.Event()

    def slow_extract(path, mime, filename):
        with open(path, "rb"):  # held open, as pypdf and openpyxl do while they read
            started.set()
            release.wait(5)
        return "notatka"

    monkeypatch.setattr(files_web, "extract_text", slow_extract)
    conversation_id = _open_conversation(admin_client)
    transport = httpx.ASGITransport(app=admin_client.app)
    # The cookies go over as plain values: once httpx2 is installed, Starlette's test client keeps
    # them in httpx2's jar, which httpx's client cannot read.
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", cookies=dict(admin_client.cookies)
    ) as client:
        request = asyncio.create_task(
            client.post(
                f"/files/upload?conversation_id={conversation_id}",
                files={"file": ("notatka.txt", b"PESEL 50810112354", "text/plain")},
            )
        )
        assert await asyncio.to_thread(started.wait, 5)
        request.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await request
        release.set()
        for _ in range(100):
            if not _stored_uploads():
                break
            await asyncio.sleep(0.02)

    assert _stored_uploads() == []
    with Session(get_engine()) as session:
        assert session.exec(select(FileAsset)).all() == []


def test_a_clean_up_that_fails_does_not_hide_the_original_error(admin_client, monkeypatch):
    from polgate.web import files as files_web

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    def locked(self, missing_ok=False):
        raise PermissionError("in use")

    monkeypatch.setattr(files_web.vault, "save_mapping", broken)
    monkeypatch.setattr(Path, "unlink", locked)
    conversation_id = _open_conversation(admin_client)
    with pytest.raises(RuntimeError, match="disk full"):
        admin_client.post(
            f"/files/upload?conversation_id={conversation_id}",
            files={"file": ("klient.txt", b"PESEL 50810112354", "text/plain")},
        )


def test_a_rejected_file_keeps_only_its_masked_name(admin_client):
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/files/upload?conversation_id={conversation_id}",
        files={"file": ("CV Jan Kowalski.txt", b"Doswiadczenie: 5 lat", "text/plain")},
    )
    with Session(get_engine()) as session:
        file_id = session.exec(select(FileAsset)).one().id

    admin_client.post(f"/files/{file_id}/reject")

    with Session(get_engine()) as session:
        assert session.get(FileAsset, file_id).filename_enc == ""
    for page in (f"/chat/{conversation_id}", f"/files/{file_id}/review"):
        text = admin_client.get(page).text
        assert "Kowalski" not in text, page
        assert "&lt;OSOBA_1&gt;" in text, page


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Accept": "text/html,application/xhtml+xml", "Upgrade-Insecure-Requests": "1"},
        {"Accept": "*/*"},
    ],
    ids=["nothing", "a page", "anything"],
)
def test_the_stream_answers_only_an_event_source(admin_client, headers):
    """Over plain HTTP a link from another site sends neither Fetch Metadata nor an Origin."""
    from polgate.models import PendingTurn

    conversation_id = _open_conversation(admin_client)
    admin_client.post(f"/chat/{conversation_id}/send", data={"text": "Jan Kowalski"})

    response = admin_client.get(f"/chat/{conversation_id}/stream", headers=headers)

    assert response.status_code == 403
    with Session(get_engine()) as session:
        assert len(session.exec(select(PendingTurn)).all()) == 1


def test_a_refused_policy_form_sets_no_field_even_in_memory(admin_client, monkeypatch):
    """Every choice is read before any field is set, so nothing half-applied can be committed."""
    from polgate.web import admin as admin_web

    loaded = []
    real_get_policy = admin_web.get_policy

    def keeping(session):
        policy = real_get_policy(session)
        loaded.append(policy)
        return policy

    monkeypatch.setattr(admin_web, "get_policy", keeping)
    response = admin_client.post(
        "/admin/policy", data={"hil_chat": "review", "judge_fallback": "bogus"}
    )

    assert response.status_code == 400
    assert loaded[-1].hil_chat is HilMode.AUTO


def test_the_review_step_says_so_when_the_judge_is_down_and_the_policy_blocks(
    admin_client, monkeypatch
):
    """It ended in a server error, with nothing in the audit trail and nothing said to the user."""
    from polanon import JudgeError

    from polgate.models import AuditEvent
    from polgate.web import chat as chat_web

    with Session(get_engine()) as session:
        policy = session.exec(select(Policy)).first() or Policy()
        policy.hil_chat = HilMode.REVIEW
        session.add(policy)
        session.commit()

    class _JudgeDown:
        guards: tuple = ()

        async def anonymize(self, text, mapping):
            raise JudgeError("judge unreachable")

    monkeypatch.setattr(chat_web, "build_anonymizer", lambda session: _JudgeDown())
    admin_client.get("/chat")
    response = admin_client.post(
        f"/chat/{_conversation_id()}/send",
        data={"text": "Jan Kowalski, PESEL 50810112354", "extra_terms": ""},
    )

    assert response.status_code == 503
    assert "Nic nie zostało wysłane" in response.text
    with Session(get_engine()) as session:
        events = session.exec(
            select(AuditEvent).where(AuditEvent.event == "turn_blocked_judge")
        ).all()
    assert len(events) == 1
    assert "50810112354" not in events[0].detail


def _post_ttls(client, vault_ttl: str, history_ttl: str = "") -> Policy:
    client.post(
        "/admin/policy",
        data={
            "hil_chat": "auto",
            "hil_files": "review",
            "entities": ["PERSON", "PESEL"],
            "vault_ttl_days": vault_ttl,
            "history_ttl_days": history_ttl,
        },
    )
    with Session(get_engine()) as session:
        return session.exec(select(Policy)).one()


@pytest.mark.parametrize("typed", ["3o", "0", "-5", "dużo"])
def test_a_mistyped_retention_keeps_what_was_set_rather_than_keeping_forever(admin_client, typed):
    assert _post_ttls(admin_client, "30", "90").vault_ttl_days == 30
    policy = _post_ttls(admin_client, typed, typed)
    assert (policy.vault_ttl_days, policy.history_ttl_days) == (30, 90)


def test_an_empty_retention_still_means_forever_and_a_huge_one_is_capped(admin_client):
    from polgate.models import MAX_TTL_DAYS

    assert _post_ttls(admin_client, "30").vault_ttl_days == 30
    assert _post_ttls(admin_client, "").vault_ttl_days is None
    policy = _post_ttls(admin_client, "999999", "999999")
    assert (policy.vault_ttl_days, policy.history_ttl_days) == (MAX_TTL_DAYS, MAX_TTL_DAYS)


def test_a_shorter_mapping_retention_applies_to_mappings_stored_before(admin_client):
    """Expiry was fixed per row when stored: switching forever to 30 days kept old rows forever."""
    from datetime import timedelta

    from polgate.models import VaultEntry, utcnow
    from polgate.vault import store as vault

    admin_client.get("/chat")
    conversation_id = _conversation_id()
    _post_ttls(admin_client, "")
    with Session(get_engine()) as session:
        for token, age in (("<OSOBA_1>", 90), ("<OSOBA_2>", 1)):
            session.add(
                VaultEntry(
                    conversation_id=conversation_id,
                    token=token,
                    entity_type="PERSON",
                    value_enc=vault.encrypt("Jan Kowalski"),
                    value_hash=vault.value_hash("Jan Kowalski"),
                    created_at=utcnow() - timedelta(days=age),
                )
            )
        session.commit()

    _post_ttls(admin_client, "30")

    with Session(get_engine()) as session:
        assert list(vault.load_mapping(session, conversation_id)) == ["<OSOBA_2>"]
        assert vault.purge_expired(session) == 1

    _post_ttls(admin_client, "")
    with Session(get_engine()) as session:
        assert all(row.expires_at is None for row in session.exec(select(VaultEntry)).all())


def test_signing_in_gives_a_new_account_its_first_conversation(app_client):
    with Session(get_engine()) as session:
        session.add(User(username="nowy", password_hash=hash_password("dlugie-haslo-x")))
        session.commit()
    response = app_client.post(
        "/login", data={"username": "nowy", "password": "dlugie-haslo-x", "next": "/chat"}
    )
    assert response.status_code == 303
    with Session(get_engine()) as session:
        owner = session.exec(select(User).where(User.username == "nowy")).one()
        assert (
            len(session.exec(select(Conversation).where(Conversation.user_id == owner.id)).all())
            == 1
        )
    assert app_client.get("/chat").status_code == 303


def test_opening_the_chat_creates_nothing(admin_client):
    """A GET carries the session cookie from a link on any site, so it must not change state."""
    with Session(get_engine()) as session:
        for conversation in session.exec(select(Conversation)).all():
            session.delete(conversation)
        session.commit()

    response = admin_client.get("/chat")

    assert response.status_code == 200
    assert "Nie masz jeszcze rozmów" in response.text
    assert 'action="/chat/new"' in response.text
    with Session(get_engine()) as session:
        assert session.exec(select(Conversation)).all() == []


def test_a_conversation_is_deleted_with_its_files_and_mapping(admin_client, monkeypatch):
    from polgate.llm import router
    from polgate.models import AuditEvent, FileAsset, VaultEntry

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    keep = _open_conversation(admin_client)
    admin_client.post(f"/chat/{keep}/send", data={"text": "Cześć", "extra_terms": ""})
    admin_client.get(f"/chat/{keep}/stream", headers=STREAM)
    gone = int(admin_client.post("/chat/new").headers["location"].rsplit("/", 1)[1])
    admin_client.post(f"/chat/{gone}/send", data={"text": "PESEL 50810112354", "extra_terms": ""})
    admin_client.get(f"/chat/{gone}/stream", headers=STREAM)
    admin_client.post(
        f"/files/upload?conversation_id={gone}",
        files={"file": ("lista.txt", b"Jan Kowalski", "text/plain")},
    )
    with Session(get_engine()) as session:
        stored = Path(session.exec(select(FileAsset)).one().storage_path)
    assert stored.exists()

    response = admin_client.post(f"/chat/{gone}/delete")

    assert response.status_code == 303
    assert response.headers["location"] == f"/chat/{keep}?flash=chat.deleted_flash"
    assert not stored.exists()
    with Session(get_engine()) as session:
        assert session.get(Conversation, gone) is None
        assert session.exec(select(Message).where(Message.conversation_id == gone)).all() == []
        assert (
            session.exec(select(VaultEntry).where(VaultEntry.conversation_id == gone)).all() == []
        )
        assert session.exec(select(FileAsset)).all() == []
        events = session.exec(
            select(AuditEvent).where(AuditEvent.event == "conversation_deleted")
        ).all()
    assert [row.detail for row in events] == ["messages=2"]
    assert "Rozmowa została usunięta." in admin_client.get(response.headers["location"]).text


def test_nobody_deletes_a_conversation_that_is_not_theirs(admin_client):
    conversation_id = _open_conversation(admin_client)
    with Session(get_engine()) as session:
        session.add(User(username="pracownik", password_hash=hash_password("dlugie-haslo-x")))
        session.commit()
    admin_client.post("/logout")
    admin_client.post("/login", data={"username": "pracownik", "password": "dlugie-haslo-x"})

    assert admin_client.post(f"/chat/{conversation_id}/delete").status_code == 404
    with Session(get_engine()) as session:
        assert session.get(Conversation, conversation_id) is not None


def test_the_first_answer_names_the_conversation_without_a_reload(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "Odpisz Jan Kowalski, że umowa jest gotowa.", "extra_terms": ""},
    )

    body = admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM).text

    done = json.loads(next(line for line in body.splitlines() if '"title"' in line)[5:])
    assert (
        done["title"]
        == 'Odpisz <span class="redacted" aria-hidden="true"></span>, że umowa jest gotowa'
    )
    assert done["title_text"] == "Odpisz \u25ae, że umowa jest gotowa"
    assert "Kowalski" not in body.split("event: done")[1]


def test_the_preview_counts_a_name_in_another_case_as_a_reload_does(admin_client, monkeypatch):
    """The badge under a sent message counted the tokens of the masked text with a pattern that
    missed <OSOBA_1:celownik>, so it said 1 where the same message said 2 after a reload."""
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(
        f"/chat/{conversation_id}/send",
        data={"text": "Jan Kowalski prosi o zwrot. Odpisz Janowi Kowalskiemu.", "extra_terms": ""},
    )

    body = admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM).text

    lines = body.splitlines()
    preview = json.loads(lines[lines.index("event: preview") + 1][5:])
    assert "<OSOBA_1:celownik>" in preview["text"]
    with Session(get_engine()) as session:
        stored = session.get(Message, int(preview["detail"]))
        assert stored is not None
        assert preview["count"] == stored.entity_count == 2


def test_an_answer_offers_to_copy_itself(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["Gotowe."]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(f"/chat/{conversation_id}/send", data={"text": "Cześć", "extra_terms": ""})
    admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM)

    page = admin_client.get(f"/chat/{conversation_id}").text
    assert "data-copy" in page
    assert "Kopiuj" in page


def test_the_user_list_names_roles_and_what_the_switch_does(admin_client):
    with Session(get_engine()) as session:
        session.add(User(username="pracownik", password_hash=hash_password("dlugie-haslo-x")))
        session.commit()

    page = admin_client.get("/admin/users").text

    assert "Administrator" in page
    assert "Pracownik" in page
    assert "Wyłącz" in page


def test_the_user_list_offers_no_switch_for_the_administrator_reading_it(admin_client):
    """The server refuses it with a 400; the page should not offer it in the first place."""
    with Session(get_engine()) as session:
        admin_id = session.exec(select(User).where(User.username == "admin")).one().id

    page = admin_client.get("/admin/users").text

    assert f"/admin/users/{admin_id}/toggle" not in page


def test_a_new_conversation_reuses_the_empty_one_the_list_already_has(admin_client):
    """Each click added another empty "New conversation" to the list."""
    first = _open_conversation(admin_client)

    again = admin_client.post("/chat/new").headers["location"]

    assert again == f"/chat/{first}"
    with Session(get_engine()) as session:
        assert len(session.exec(select(Conversation)).all()) == 1


def test_the_chat_keeps_the_account_in_its_sidebar_and_opens_it_as_a_drawer(admin_client):
    """The chat has no top bar: the sidebar holds the name, the account and the drawer's button."""
    conversation_id = _open_conversation(admin_client)

    page = admin_client.get(f"/chat/{conversation_id}").text

    assert 'class="topbar' not in page
    assert 'class="account-menu up"' in page
    assert 'method="post" action="/logout"' in page
    assert 'href="/admin"' in page
    assert "data-toggle-conversations" in page
    assert 'aria-controls="conversation-list"' in page


def test_the_chat_says_masking_happens_without_telling_people_what_to_write(admin_client):
    """One plain line, that personal data is masked: no invitation to write names, no rule."""
    page = admin_client.get(f"/chat/{_open_conversation(admin_client)}").text

    assert "Dane osobowe są maskowane przed wysłaniem do modelu.</p>" in page
    assert "z nazwiskami i numerami" not in page
    assert "Podawaj tylko" not in page


def _pinned(conversation_id: int) -> bool:
    with Session(get_engine()) as session:
        return session.get(Conversation, conversation_id).pinned


def test_a_pinned_conversation_heads_the_list_until_it_is_unpinned(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    first = _open_conversation(admin_client)
    admin_client.post(f"/chat/{first}/send", data={"text": "Pierwsza", "extra_terms": ""})
    admin_client.get(f"/chat/{first}/stream", headers=STREAM)
    second = int(admin_client.post("/chat/new").headers["location"].rsplit("/", 1)[1])

    response = admin_client.post(f"/chat/{first}/pin", data={"pinned": "true", "back": second})

    assert response.status_code == 303
    assert response.headers["location"] == f"/chat/{second}"
    assert _pinned(first)
    page = admin_client.get(f"/chat/{second}").text
    pinned_section = page.split("Przypięte", 1)[1].split("Ostatnie", 1)[0]
    assert f'href="/chat/{first}"' in pinned_section
    assert f'href="/chat/{second}"' not in pinned_section

    admin_client.post(f"/chat/{first}/pin", data={"pinned": "false"})

    assert not _pinned(first)
    assert "Przypięte" not in admin_client.get(f"/chat/{first}").text


def test_pinning_twice_leaves_a_conversation_pinned(admin_client):
    """The form says what it wants, so a double click does not flip the pin back."""
    conversation_id = _open_conversation(admin_client)
    for _ in range(2):
        admin_client.post(f"/chat/{conversation_id}/pin", data={"pinned": "true"})
    assert _pinned(conversation_id)


def test_a_conversation_menu_offers_to_pin_or_unpin_it(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    conversation_id = _open_conversation(admin_client)
    admin_client.post(f"/chat/{conversation_id}/send", data={"text": "Cześć", "extra_terms": ""})
    admin_client.get(f"/chat/{conversation_id}/stream", headers=STREAM)
    assert (
        '<button type="submit">Przypnij</button>'
        in admin_client.get(f"/chat/{conversation_id}").text
    )

    admin_client.post(f"/chat/{conversation_id}/pin", data={"pinned": "true"})

    assert (
        '<button type="submit">Odepnij</button>'
        in admin_client.get(f"/chat/{conversation_id}").text
    )


def test_nobody_pins_a_conversation_that_is_not_theirs(admin_client):
    conversation_id = _open_conversation(admin_client)
    with Session(get_engine()) as session:
        session.add(User(username="pracownik", password_hash=hash_password("dlugie-haslo-x")))
        session.commit()
    admin_client.post("/logout")
    admin_client.post("/login", data={"username": "pracownik", "password": "dlugie-haslo-x"})

    response = admin_client.post(f"/chat/{conversation_id}/pin", data={"pinned": "true"})

    assert response.status_code == 404
    assert not _pinned(conversation_id)


def test_the_list_leaves_out_empty_conversations_but_the_open_one(admin_client, monkeypatch):
    from polgate.llm import router

    monkeypatch.setattr(router, "stream_chat", _fake_stream(["ok"]))
    empty = _open_conversation(admin_client)
    with Session(get_engine()) as session:
        user_id = session.exec(select(User)).first().id
        other = Conversation(user_id=user_id)
        session.add(other)
        session.commit()
        session.refresh(other)
        written = other.id
    admin_client.post(f"/chat/{written}/send", data={"text": "Cześć", "extra_terms": ""})
    admin_client.get(f"/chat/{written}/stream", headers=STREAM)

    page = admin_client.get(f"/chat/{written}").text

    assert f'href="/chat/{empty}"' not in page
    assert f'href="/chat/{written}"' in page
    assert f'href="/chat/{empty}"' in admin_client.get(f"/chat/{empty}").text


def test_every_admin_page_has_a_title_of_its_own(admin_client):
    for path, title in (
        ("/admin", "Administracja"),
        ("/admin/users", "Użytkownicy"),
        ("/admin/policy", "Polityka"),
        ("/admin/audit", "Dziennik audytu"),
    ):
        assert f"<title>{title} · PolGate</title>" in admin_client.get(path).text


def test_a_message_sent_live_reads_like_one_reloaded(admin_client):
    """Badge, preview and then the time under the message; a time under the answer once it ends."""
    conversation_id = _open_conversation(admin_client)

    pair = admin_client.post(
        f"/chat/{conversation_id}/send", data={"text": "Cześć", "extra_terms": ""}
    ).text

    assert pair.index("data-preview-button") < pair.index("<time data-local-time></time>")
    assert "data-answer-time" in pair


def test_an_empty_conversation_carries_its_menu_for_the_first_message(admin_client):
    """The menu is hidden by the stylesheet until a message is on the page, without a reload."""
    page = admin_client.get(f"/chat/{_open_conversation(admin_client)}").text

    assert 'class="more no-print" data-menu' in page
    assert 'class="composer-details" data-menu' in page
    assert 'class="account-menu up" data-menu' in page


def test_saving_the_policy_says_it_saved(admin_client):
    response = admin_client.post("/admin/policy", data={"hil_chat": "auto", "hil_files": "review"})

    assert response.headers["location"] == "/admin/policy?flash=policy.saved_flash"
    assert "Polityka zapisana." in admin_client.get(response.headers["location"]).text


def test_a_refused_account_comes_back_with_its_reason_and_its_fields(admin_client):
    """A taken name or a short password used to end on a bare error page, the form lost."""
    data = {"username": "bliźniak", "password": "dostatecznie-dlugie", "role": "admin"}
    admin_client.post("/admin/users", data=data)

    taken = admin_client.post("/admin/users", data=data)
    short = admin_client.post("/admin/users", data={**data, "username": "nowy", "password": "abc"})

    assert taken.status_code == 409
    assert "Konto o tej nazwie już istnieje." in taken.text
    assert 'value="bliźniak"' in taken.text
    assert '<option value="admin" selected>' in taken.text
    assert short.status_code == 400
    assert "Nowe hasło jest za krótkie." in short.text


def test_setting_a_password_for_someone_says_it_is_set(admin_client):
    data = {"username": "zapominalski", "password": "dostatecznie-dlugie", "role": "user"}
    admin_client.post("/admin/users", data=data)
    with Session(get_engine()) as session:
        target = session.exec(select(User).where(User.username == "zapominalski")).one().id

    url = f"/admin/users/{target}/password"
    done = admin_client.post(url, data={"password": "zupelnie-nowe-1"})
    weak = admin_client.post(url, data={"password": "abc"})

    assert done.headers["location"] == "/admin/users?flash=admin.password_set_flash"
    assert "Nowe hasło jest ustawione" in admin_client.get(done.headers["location"]).text
    assert weak.status_code == 400
    assert "Nowe hasło jest za krótkie." in weak.text


def test_the_audit_log_marks_its_times_for_the_reader_s_time_zone(admin_client):
    """The table printed UTC while the chat showed local time: 20:58 beside 21:58 for one moment."""
    page = admin_client.get("/admin/audit").text

    assert 'data-local-time="date">' in page
    assert 'datetime="20' in page


def test_the_audit_table_becomes_blocks_on_a_phone_without_empty_columns(admin_client):
    """Six columns scrolled sideways on a phone; each row is a block and an empty cell is marked."""
    page = admin_client.get("/admin/audit").text

    assert 'class="grid stacked"' in page
    assert 'data-label="Użytkownik"' in page
    assert 'data-label="Wykrycia etapu 2" class="empty"' in page
