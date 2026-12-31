"""SQLModel tables.

Design notes:
- Message.content_original is stored ENCRYPTED (Fernet, see vault/store.py helpers) so that the
hub keeps full history for the employee while the DB at rest never holds raw PII in plaintext.
- Message.content_sent is what the provider actually received (tokens only) -> safe to store plain.
- VaultEntry maps token -> encrypted original, scoped to a conversation, with expiry from Policy.
- AuditEvent never stores raw values: only entity types, counts and sha256 hashes.
- Policy is a single-row table (single-tenant). Admin edits it from /admin/policy.
"""

from datetime import UTC, datetime
from enum import StrEnum

from polanon import DEFAULT_ENABLED
from polanon.allowlist import WELL_KNOWN_NAMES
from polanon.policy import ENTITY_TYPES
from polanon.types import JudgeFallback
from sqlmodel import Field, SQLModel, UniqueConstraint


def utcnow() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


class Role(StrEnum):
    """Access level of an account."""

    USER = "user"
    ADMIN = "admin"


class User(SQLModel, table=True):
    """An employee or administrator who signs in to the hub."""

    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    password_hash: str
    role: Role = Role.USER
    language: str = "pl"
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    #: Raised to end every session the account has: a new password, an administrator's reset,
    #: disabling or enabling the account, signing out. A session cookie names the epoch it was
    #: issued in and stops working once the account has moved past it.
    session_epoch: int = 0


class Conversation(SQLModel, table=True):
    """A chat thread owned by one user."""

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    #: Empty until the first message; the interface renders a translated placeholder.
    title: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    #: Kept at the top of the employee's list, above the recent ones. Retention still applies.
    pinned: bool = False


class MessageRole(StrEnum):
    """Who produced a message."""

    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class Message(SQLModel, table=True):
    """One message, stored encrypted alongside the tokenized text that was sent."""

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="conversation.id", index=True)
    role: MessageRole
    content_original_enc: str  # Fernet-encrypted plaintext as the employee sees it
    content_sent: str = (
        ""  # tokenized text that left the network (user msgs) / raw provider output (assistant)
    )
    entity_count: int = 0
    judge_hits: int = 0  # how many extra spans stage 2 added on top of stage 1
    # JSON {token: value fingerprint} for the tokens in the text when it was stored; see
    # polgate/vault/fingerprints.py. Empty for rows stored before it existed.
    token_fingerprints: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class FileStatus(StrEnum):
    """Where an upload sits in the review workflow."""

    PENDING_REVIEW = (
        "pending_review"  # extracted + anonymized, waiting for employee approval (per policy)
    )
    APPROVED = "approved"
    REJECTED = "rejected"


class FileAsset(SQLModel, table=True):
    """An uploaded document, its extracted text and its masked counterpart."""

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="conversation.id", index=True)
    user_id: int = Field(foreign_key="user.id")
    filename: str  # masked, as the provider saw it; safe in plaintext
    filename_enc: str = ""  # the name it was uploaded under, encrypted
    mime_type: str
    size_bytes: int
    storage_path: str  # under settings.upload_dir; original bytes, access-controlled
    text_original_enc: str = ""  # extracted text, encrypted
    text_sent: str = ""  # tokenized text attached to the LLM context
    # JSON {token: value fingerprint} for the tokens in the text when it was stored; see
    # polgate/vault/fingerprints.py. Empty for rows stored before it existed.
    token_fingerprints: str = ""
    status: FileStatus = FileStatus.PENDING_REVIEW
    created_at: datetime = Field(default_factory=utcnow)


class AttachmentChunk(SQLModel, table=True):
    """One passage of an approved attachment and its embedding, for searching a long file.

    The text is a slice of `FileAsset.text_sent`, masked like it, and the vector is computed from
    that slice, so neither holds more than the masked text beside it: they are stored in plaintext
    like `text_sent` (docs/THREAT_MODEL.md). A file is indexed once per embedding model, because
    vectors from two models cannot be compared, and the unique key lets two turns that index the
    same file at once insert each passage only once.
    """

    __table_args__ = (UniqueConstraint("file_id", "position", "embedding_model"),)

    id: int | None = Field(default=None, primary_key=True)
    file_id: int = Field(foreign_key="fileasset.id", index=True)
    conversation_id: int = Field(foreign_key="conversation.id", index=True)
    position: int  # order of the passage in the file, from 0
    text_sent: str  # tokenized, like FileAsset.text_sent
    vector: bytes  # float32, unit length
    embedding_model: str
    created_at: datetime = Field(default_factory=utcnow)


class KnowledgeStatus(StrEnum):
    """Where a document of the company knowledge base sits: reviewed and searched, or not yet."""

    INDEXING = "indexing"  # being masked; neither published nor withdrawn until that ends
    PENDING_REVIEW = "pending_review"  # masked, waiting for an administrator to publish it
    PUBLISHED = "published"  # embedded and searched in every conversation


class KnowledgeDocument(SQLModel, table=True):
    """A document of the company knowledge base, uploaded once by an administrator.

    Every signed-in employee's turns may draw passages from a published document. It is masked
    with stable tokens (polanon's pseudonyms) rather than a conversation's numbering, so the same
    person has the same token in every document; what each token stands for is kept, encrypted,
    in `KnowledgeToken`. Neither the uploaded bytes nor the extracted text are kept: the masked
    passages in `KnowledgeChunk` are all a search needs.
    """

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id")  # the administrator who uploaded it
    title: str = ""  # the file name, masked; safe in plaintext
    title_enc: str = ""  # the name it was uploaded under, encrypted
    mime_type: str = ""
    size_bytes: int = 0
    passages: int = 0
    status: KnowledgeStatus = KnowledgeStatus.PENDING_REVIEW
    created_at: datetime = Field(default_factory=utcnow)
    published_at: datetime | None = None


class KnowledgeChunk(SQLModel, table=True):
    """One masked passage of a knowledge base document, and its embedding under one model.

    The row with an empty `embedding_model` holds the passage as it was masked, before any vector;
    publishing adds one row per passage for the configured model, and a new model gets rows of its
    own from those, so vectors of two models are never compared. Text and vector are in plaintext,
    like `AttachmentChunk`: they hold tokens only.
    """

    __table_args__ = (UniqueConstraint("document_id", "position", "embedding_model"),)

    id: int | None = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="knowledgedocument.id", index=True)
    position: int  # order of the passage in the document, from 0
    text_sent: str  # masked with stable tokens
    vector: bytes = b""  # float32, unit length; empty on the row of the masked passage
    embedding_model: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class KnowledgeToken(SQLModel, table=True):
    """What a stable token of the knowledge base stands for: polanon's `MappingStore`, encrypted.

    Unlike `VaultEntry` it belongs to no conversation and does not expire: it lives as long as a
    document uses it (`KnowledgeTokenUse`). The value is a person's name in the nominative,
    anything else as first written; the fingerprint is polanon's keyed one, which tells two
    values with one token apart and names nothing without the key.
    """

    id: int | None = Field(default=None, primary_key=True)
    token: str = Field(index=True, unique=True)
    entity_type: str
    value_enc: str  # Fernet-encrypted value
    fingerprint: str
    created_at: datetime = Field(default_factory=utcnow)


class KnowledgeTokenUse(SQLModel, table=True):
    """That a document stored a token, so withdrawing the last document that did deletes it."""

    __table_args__ = (UniqueConstraint("document_id", "token"),)

    id: int | None = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="knowledgedocument.id", index=True)
    token: str = Field(index=True)


class PendingTurn(SQLModel, table=True):
    """A message accepted by the send endpoint and waiting for its stream to start.

    Kept in the database rather than in process memory so the hub works with more than one worker,
    and encrypted because it holds the employee's original text for those few seconds.

    The extra terms are encrypted for the same reason and not a weaker one: they are the words the
    employee singled out as the ones that must not leave, which makes them the last thing that
    should sit in a column in the clear.
    """

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="conversation.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    text_enc: str
    extra_terms_enc: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class VaultEntry(SQLModel, table=True):
    """token -> original mapping. One row per (conversation, token)."""

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="conversation.id", index=True)
    token: str = Field(index=True)  # e.g. <OSOBA_1>
    entity_type: str  # PERSON, PESEL, NIP, ORG, SECRET, ...
    value_enc: str  # Fernet-encrypted original
    value_hash: str  # HMAC-SHA256(value) keyed from the vault key, for audit correlation
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime | None = None  # from Policy.vault_ttl_days; None = never


class AuditEvent(SQLModel, table=True):
    """One recorded action; holds counts and hashes, never personal data."""

    id: int | None = Field(default=None, primary_key=True)
    user_id: int | None = Field(default=None, foreign_key="user.id")
    conversation_id: int | None = None
    # e.g. login, message_sent, file_uploaded, file_approved, policy_changed, output_sweep_hit
    event: str
    provider: str = ""
    model: str = ""
    entity_counts_json: str = "{}"  # {"PERSON": 2, "PESEL": 1}
    stage2_hits: int = 0
    detail: str = ""  # free text, MUST NOT contain raw PII
    created_at: datetime = Field(default_factory=utcnow)


class HilMode(StrEnum):
    """Whether a channel sends immediately or waits for the employee to approve the mask."""

    AUTO = "auto"  # send immediately, preview available afterwards
    REVIEW = "review"  # show mask, require approval before sending


#: The longest retention a policy accepts, in days: a hundred years, "practically forever". A date
#: that far ahead still fits a datetime; 999,999 days did not, and retention raised on every pass.
MAX_TTL_DAYS = 36_500

#: Entity types a new policy leaves unmasked, the ones polanon leaves off itself: dates, and the
#: numbers of invoices and orders. They are rarely identifying on their own and masking them
#: degrades answers; an admin can switch either on.
OFF_BY_DEFAULT = frozenset(ENTITY_TYPES) - DEFAULT_ENABLED

#: Entity types a new policy masks: every type the library knows except the ones above. Derived
#: rather than listed, so a type added to `polanon.policy.ENTITY_TYPES` is on without a second edit
#: here. With two lists, a hub that reloaded between the edits recorded the new types as offered and
#: left them off.
DEFAULT_ENABLED_ENTITIES = ",".join(name for name in ENTITY_TYPES if name not in OFF_BY_DEFAULT)


class Policy(SQLModel, table=True):
    """Single-row admin policy. Load with policy.get_policy(session)."""

    id: int | None = Field(default=None, primary_key=True)
    hil_chat: HilMode = HilMode.AUTO
    hil_files: HilMode = HilMode.REVIEW
    judge_enabled: bool = True
    judge_fallback: JudgeFallback = JudgeFallback.SEND_STAGE1
    vault_ttl_days: int | None = 30  # None = keep forever
    history_ttl_days: int | None = None
    # Comma-separated entity types enabled for masking; see polanon.policy.ENTITY_TYPES.
    enabled_entities: str = DEFAULT_ENABLED_ENTITIES
    # Comma-separated entity types that existed when this policy was last reconciled with the code,
    # so a type a later release adds can be switched on without undoing what the admin unticked.
    # Empty on a policy saved before the field existed; see policy_loader.get_policy.
    entity_types_known: str = ""
    # newline-separated company names / custom strings always masked as ORG
    denylist: str = ""
    # newline-separated public names (platforms, tools) left unmasked when a guard or the judge
    # flags them as a name; see polanon.allowlist. Identifiers and the denylist are never affected.
    allowlist: str = "\n".join(WELL_KNOWN_NAMES)
    # Newline-separated names of polanon's WELL_KNOWN_NAMES this policy has been offered, so a name
    # a later release adds joins the allowlist without bringing back one the admin removed. Empty on
    # a policy saved before the field existed; see policy_loader.get_policy.
    well_known_names_known: str = ""
    # Search in attachments (polgate/retrieval): a file over the attachment budget sends the
    # passages that match the question instead of its first characters. Works only once
    # EMBEDDING_MODEL is set; this switch lets the administrator keep it off even then.
    attachment_retrieval: bool = True
    # Passages chosen per file and turn, at most; they also have to fit the attachment budget.
    retrieval_top_k: int = 6
    # Company knowledge base (polgate/knowledge): every turn may draw passages from the documents
    # an administrator published. Works only once EMBEDDING_MODEL is set.
    knowledge_base: bool = True
    updated_at: datetime = Field(default_factory=utcnow)
