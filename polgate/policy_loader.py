"""Access to the single admin policy row."""

from __future__ import annotations

from polanon.allowlist import WELL_KNOWN_NAMES
from polanon.policy import ENTITY_TYPES
from polanon.policy import enabled_entities as parse_entities
from sqlmodel import Session, select

from polgate import audit
from polgate.models import OFF_BY_DEFAULT, Policy

#: The entity types a policy saved before `Policy.entity_types_known` existed had been offered.
#: It describes the past, so it stays as it is when a release adds a type.
TYPES_BEFORE_TRACKING = frozenset(
    {
        "PERSON",
        "ORG",
        "LOCATION",
        "PESEL",
        "NIP",
        "REGON",
        "KRS",
        "PL_ID",
        "PL_PASSPORT",
        "IBAN",
        "CREDIT_CARD",
        "EMAIL",
        "PHONE",
        "POSTAL_CODE",
        "SECRET",
        "IP_ADDRESS",
        "MAC_ADDRESS",
        "ADDRESS",
        "PLATE",
        "VIN",
        "DATE",
        "OTHER",
    }
)


#: The well-known names a policy saved before `Policy.well_known_names_known` existed had been
#: offered: polanon's list from 0.2.0, the oldest release the hub has required, to 0.3.2. Like the
#: types above it describes the past, so a release that adds a name leaves it as it is. One string
#: split on "|", because the list literal ruff asks for takes a line per name.
NAMES_BEFORE_TRACKING = frozenset(
    (  # noqa: SIM905
        "Adobe|Ahrefs|AliExpress|Allegro|Amazon|Android|Anthropic|Apple|Asana|Bing|Brevo|"
        "Calendly|Canva|CapCut|Ceneo|ChatGPT|Chrome|ClickUp|Confluence|Copilot|DALL-E|DeepL|"
        "Discord|Dropbox|eBay|Excel|Facebook|Figma|Gemini|GetResponse|Gmail|Google|Google Ads|"
        "Google Analytics|Google Business Profile|Google Docs|Google Drive|Google Maps|"
        "Google Meet|Google Merchant Center|Google Search Console|Google Sheets|"
        "Google Tag Manager|Hotjar|HubSpot|Instagram|iPhone|Jira|Lightroom|LinkedIn|"
        "Looker Studio|Mailchimp|Messenger|Meta|Meta Ads|Meta Business Suite|Microsoft|"
        "Microsoft Ads|Microsoft Teams|Midjourney|Monday.com|Notion|OLX|OneDrive|OpenAI|Outlook|"
        "Perplexity|Photoshop|Pinterest|Pipedrive|PowerPoint|Premiere Pro|PrestaShop|Reddit|"
        "Salesforce|Search Console|Semrush|Senuto|SharePoint|Shopify|Slack|Snapchat|Squarespace|"
        "Stable Diffusion|Telegram|Temu|Threads|TikTok|Trello|Twitter|WhatsApp|Windows|Wix|"
        "WooCommerce|WordPress|YouTube|Zapier|Zoom"
    ).split("|")
)


def enabled_entities(policy_csv: str) -> set[str]:
    """Return the entity types a stored policy masks, the empty set when it names none polanon has.

    polanon raises for a list that names only types it does not know. Raised here, that stopped
    the chat and every admin page, the policy page that could put it right among them; the empty
    set is masking switched off, which those pages say.
    """
    try:
        return parse_entities(policy_csv)
    except ValueError:
        return set()


def masking_is_off(policy: Policy) -> bool:
    """Return whether this policy leaves nothing to mask.

    An administrator who clears every entity type turns the hub into a plain proxy: text reaches the
    provider exactly as it was typed. That is a legitimate choice and a catastrophic accident, and
    the two look identical in the database, so every screen that implies protection asks this first.
    """
    return not enabled_entities(policy.enabled_entities)


def get_policy(session: Session) -> Policy:
    """Return the policy, creating the default row on first use.

    Entity types added by a release since the policy was last reconciled are switched on on the way,
    see :func:`switch_on_new_entity_types`, and well-known names it added join the allowlist, see
    :func:`allow_new_well_known_names`.
    """
    policy = session.exec(select(Policy)).first()
    if policy is None:
        policy = Policy()
        session.add(policy)
        session.commit()
        session.refresh(policy)
    switch_on_new_entity_types(session, policy)
    allow_new_well_known_names(session, policy)
    return policy


def switch_on_new_entity_types(session: Session, policy: Policy) -> set[str]:
    """Enable the entity types the code gained after this policy was last reconciled.

    The policy stores the types that are on, so a detector a release adds would otherwise stay off
    on every installation that already has a policy row, with nothing on screen to say so. A new
    type joins the enabled set when a new policy would have it on. Two choices are respected: a type
    the administrator has already been offered and unticked stays off, because it is recorded in
    `entity_types_known`, and a policy with masking switched off is left that way.

    Args:
        session: open database session; this function commits when it changes anything.
        policy: the policy row to reconcile.

    Returns:
        The entity types that were switched on, usually none.
    """
    known = {name for name in policy.entity_types_known.split(",") if name}
    added_to_code = set(ENTITY_TYPES) - (known or TYPES_BEFORE_TRACKING)
    if not added_to_code:
        return set()

    enabled = enabled_entities(policy.enabled_entities)
    switched_on: set[str] = set()
    if enabled:
        switched_on = added_to_code - OFF_BY_DEFAULT - enabled
    if switched_on:
        policy.enabled_entities = ",".join(sorted(enabled | switched_on))
    policy.entity_types_known = ",".join(sorted(ENTITY_TYPES))
    session.add(policy)
    session.commit()
    session.refresh(policy)

    if switched_on:
        audit.log(
            session,
            event="policy_changed",
            detail=f"fields=enabled_entities new_entity_types={','.join(sorted(switched_on))}",
        )
    return switched_on


def allow_new_well_known_names(session: Session, policy: Policy) -> set[str]:
    """Add the well-known names the library gained after this policy was last reconciled.

    A new policy starts with polanon's `WELL_KNOWN_NAMES` as its allowlist, so a name a release
    adds, such as "ZUS", would otherwise reach new installations only and stay masked on every
    existing one. A name the administrator has been offered and deleted stays deleted, because it is
    recorded in `well_known_names_known`, and a name already on the allowlist is not added twice.

    Args:
        session: open database session; this function commits when it changes anything.
        policy: the policy row to reconcile.

    Returns:
        The names added to the allowlist, usually none.
    """
    known = {name for name in policy.well_known_names_known.splitlines() if name}
    added_to_code = set(WELL_KNOWN_NAMES) - (known or NAMES_BEFORE_TRACKING)
    if not added_to_code:
        return set()

    allowlist = [line for line in policy.allowlist.splitlines() if line.strip()]
    present = {line.strip().casefold() for line in allowlist}
    added = {name for name in added_to_code if name.casefold() not in present}
    if added:
        policy.allowlist = "\n".join([*allowlist, *sorted(added, key=str.casefold)])
    policy.well_known_names_known = "\n".join(sorted(WELL_KNOWN_NAMES, key=str.casefold))
    session.add(policy)
    session.commit()
    session.refresh(policy)

    if added:
        # Public names, not personal data, but the count is all the audit trail needs: the
        # allowlist itself shows which.
        audit.log(
            session,
            event="policy_changed",
            detail=f"fields=allowlist new_well_known_names={len(added)}",
        )
    return added
