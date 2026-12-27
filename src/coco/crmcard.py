"""Plain words for one Coco CRM write proposal (`payload.cocoCrmWrite`) on an approval card.

A port of describeCocoCrmProposal in the web app (cocoai-interface-main/src/lib/cocoCrmProposal.ts):
the same titles, row labels, notes and warnings. Display only: the answer and its frame do not change.
The caller redacts the proposal before it comes here, and cleans and cuts each line it prints.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

# Keyed by the server-owned label in WRITE_TOOLS (coco_crm_chat_writes.py).
OPERATIONS: dict[str, tuple[str, str]] = {
    "Create contact": ("create", "contact"),
    "Replace contact fields": ("replace", "contact"),
    "Change contact fields": ("change", "contact"),
    "Find or create contact by email": ("upsert", "contact"),
    "Create company": ("create", "company"),
    "Replace company fields": ("replace", "company"),
    "Change company fields": ("change", "company"),
    "Create deal": ("create", "deal"),
    "Replace deal fields": ("replace", "deal"),
    "Move deal to stage": ("move", "deal"),
    "Attach contacts to deal": ("attach", "deal"),
}

# Also the display order. Fields that are not here follow in sent order.
LABELS: dict[str, str] = {
    "name": "Name",
    "first_name": "First name",
    "last_name": "Last name",
    "email": "Email",
    "phone": "Phone",
    "title": "Title",
    "job_title": "Job title",
    "domain": "Website",
    "industry": "Industry",
    "size": "Company size",
    "country": "Country",
    "amount": "Amount",
    "currency": "Currency",
    "close_date": "Close date",
    "probability": "Probability",
    "probability_f": "Probability (exact)",
    "next_step": "Next step",
    "tags": "Tags",
    "company_id": "Company",
    "contact_ids": "Contacts",
    "owner_id": "Owner",
    "pipeline_id": "Pipeline",
    "stage_id": "Stage",
}
_ORDER = list(LABELS)
LINKS = ("company_id", "contact_ids", "owner_id", "pipeline_id", "stage_id")
# The record in the request path, for example /deals/<id>/stage.
_TARGET_ID = re.compile(
    r"/(?:contacts|companies|deals)/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:/|$)", re.IGNORECASE
)
_DAY = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:T00:00:00(?:\.0+)?Z)?$")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")
COMPANY_SIZES = {
    "startup": "Startup",
    "smb": "Small or medium business",
    "mid_market": "Mid-market",
    "enterprise": "Enterprise",
}
# Intl.NumberFormat('en-US', {style: 'currency'}) symbols; other codes print as `CHF 5`.
_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CAD": "CA$", "AUD": "A$", "NZD": "NZ$",
            "HKD": "HK$", "MXN": "MX$", "BRL": "R$", "INR": "₹", "CNY": "CN¥", "KRW": "₩", "ILS": "₪",
            "TWD": "NT$", "VND": "₫", "PHP": "₱"}
_CURRENCY = re.compile(r"^[A-Za-z]{3}$")

# The write tools (WRITE_TOOLS on the server): what a finished one did, and the type of its record.
_DONE: dict[str, tuple[str, str]] = {
    "create_contact": ("created contact", "contact"),
    "update_contact": ("updated contact", "contact"),
    "patch_contact": ("updated contact", "contact"),
    "upsert_contact_by_email": ("found or created contact", "contact"),
    "create_company": ("created company", "company"),
    "update_company": ("updated company", "company"),
    "patch_company": ("updated company", "company"),
    "create_deal": ("created deal", "deal"),
    "update_deal": ("updated deal", "deal"),
    "move_deal_stage": ("moved deal", "deal"),
    "attach_deal_contacts": ("added contacts to deal", "deal"),
}


@dataclass
class View:
    title: str
    rows: list[tuple[str, str]] = field(default_factory=list)  # (label, value)
    notes: list[str] = field(default_factory=list)
    replacement: list[str] = field(default_factory=list)  # full-replacement warning, then the owner warning
    readable: bool = True  # False: show the exact request at once


def field_label(key: str) -> str:
    if key in LABELS:
        return LABELS[key]
    words = " ".join(re.split(r"[_\s]+", key)).strip()
    return words[:1].upper() + words[1:] if words else key


def _display_order(keys: list[str]) -> list[str]:
    return sorted(keys, key=lambda k: _ORDER.index(k) if k in LABELS else len(_ORDER))


def _empty(value: object) -> bool:
    return value is None or value == "" or value == []


def _number(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def format_number(value: float) -> str:
    """Grouped, never rounded: the card must show what is sent."""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("-∞" if value < 0 else "∞")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return format(Decimal(repr(value)), ",f")


def _money(amount: object, currency: object) -> str | None:
    if not _number(amount) or not isinstance(currency, str) or not _CURRENCY.match(currency):
        return None  # not a currency code: amount and currency get their own rows
    if not math.isfinite(amount):
        return None
    code = currency.upper()
    number = format_number(abs(amount))
    if "." in number and len(number.split(".")[1]) == 1:
        number += "0"  # a fraction has at least 2 digits, as minimumFractionDigits: 2 in the web app
    sign = "-" if amount < 0 else ""
    return f"{sign}{_SYMBOLS[code]}{number}" if code in _SYMBOLS else f"{sign}{code} {number}"


def _date(value: str) -> str:
    found = _DAY.match(value)
    if not found:
        return value
    try:
        day = date.fromisoformat(found.group(1))  # rejects days that do not exist, for example 31 February
    except ValueError:
        return value
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def format_value(key: str, value: object) -> str:
    if _empty(value):
        return "(empty)"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if _number(value):
        if key == "probability":
            return f"{format_number(value)}%"
        if key == "probability_f" and math.isfinite(value):
            # the precision removes float noise of the multiplication (0.07 * 100)
            return f"{format_number(float(f'{value * 100:.15g}'))}%"
        return format_number(value)
    if isinstance(value, str):
        if key == "close_date":
            return _date(value)
        if key == "size" and value in COMPANY_SIZES:
            return COMPANY_SIZES[value]
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ", ".join(value)
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


def _contacts(value: object) -> str:
    count = len(value) if isinstance(value, list) else 1
    return f"{count} contact{'' if count == 1 else 's'}"


def _record_name(fields: dict) -> str:
    def text(key: str) -> str:
        return fields[key].strip() if isinstance(fields.get(key), str) else ""

    return text("name") or " ".join(part for part in (text("first_name"), text("last_name")) if part)


def names(frame: dict) -> dict[str, str]:
    """{operation id: name of the record} of a CRM write card; the result of the write has only the id."""
    payload = frame.get("payload")
    proposal = payload.get("cocoCrmWrite") if isinstance(payload, dict) else None
    if not isinstance(proposal, dict):
        return {}
    operation, fields = proposal.get("operation"), proposal.get("fields")
    action = OPERATIONS.get(operation, ("", ""))[0] if isinstance(operation, str) else ""
    key = proposal.get("operationId")
    # the other actions have a part of the new name at most
    if action not in ("create", "replace", "upsert") or not isinstance(fields, dict) or not isinstance(key, str):
        return {}
    email = fields.get("email") if action == "upsert" and isinstance(fields.get("email"), str) else ""
    name = _record_name(fields) or email
    return {key: name} if name else {}


def finished(tool: str, result: object, known: dict[str, str]) -> tuple[str, str] | None:
    """(what a write did, name or id of the record); None when it is no CRM write or did not succeed."""
    done = _DONE.get(tool.rpartition("coco_crm_")[2]) if "coco_crm_" in tool else None
    if done is None or not isinstance(result, dict) or result.get("state") != "succeeded":
        return None
    said, kind = done
    key, record = result.get("id"), result.get("resultReference")
    name = known.get(key, "") if isinstance(key, str) else ""
    if not name and result.get("resultType") == kind and isinstance(record, str):  # else: the id of a link
        name = record
    return said, name


def _omitted_labels(omitted: list[str]) -> str:
    keys = [k for k in _display_order(omitted) if k != "probability_f" or "probability" not in omitted]
    return ", ".join(field_label(k).lower() for k in keys)


def describe(proposal: dict) -> View:
    operation = proposal.get("operation") if isinstance(proposal.get("operation"), str) else ""
    action, kind = OPERATIONS.get(operation, (None, "record"))
    readable = isinstance(proposal.get("fields"), dict)
    fields: dict = proposal["fields"] if readable else {}

    keys = _display_order([str(k) for k in fields])
    # An emptied link is a real change, so it gets a row and not only a word.
    links = [k for k in keys if k in LINKS and not _empty(fields[k])]
    money = _money(fields.get("amount"), fields.get("currency"))
    rows = [
        (field_label(k), money if money and k == "amount" else format_value(k, fields[k]))
        for k in keys
        if k not in links and not (money and k == "currency")
    ]

    only_ids = readable and not rows
    unnamed_target = action in ("change", "move", "attach")
    path = proposal.get("path")
    found = _TARGET_ID.search(path) if isinstance(path, str) else None
    target_id = found.group(1) if found else None
    if unnamed_target or action is None or only_ids:
        if target_id:
            rows.insert(0, (f"{field_label(kind)} id", target_id))
        for k in links:
            label = "Contact ids" if k == "contact_ids" else f"{LABELS[k]} id"
            rows.append((f"New {label.lower()}" if action == "move" else label, format_value(k, fields[k])))

    name = _record_name(fields)
    contacts = _contacts(fields.get("contact_ids"))

    def named(verb: str, subject: str = name) -> str:
        return f"{verb} {kind}: {subject}" if subject else f"{verb} {kind}"

    email = fields.get("email") if isinstance(fields.get("email"), str) else ""
    title = {
        "create": lambda: named("Create"),
        "replace": lambda: named("Update"),
        # A partial change holds the new name, not the name of the record today.
        "change": lambda: f"Update {kind}",
        "upsert": lambda: named("Find or create", name or email),
        "move": lambda: "Move deal to another stage",
        "attach": lambda: f"Add {contacts} to a deal",
    }.get(action, lambda: operation or "Change a CRM record")()

    link_words = ", ".join(contacts if k == "contact_ids" else LABELS[k].lower() for k in links)
    notes: list[str] = []
    if action == "move":
        notes.append("This moves one deal to another stage.")
    elif action == "attach":
        notes.append(f"This links {contacts} to one deal.")
    elif link_words and only_ids:
        notes.append(f"This {'sets' if action == 'create' else 'changes'} the {link_words} of one {kind}.")
    elif link_words and not unnamed_target and action is not None:
        notes.append(f"Also saved with the {kind}: {link_words}.")
    if only_ids:
        notes.append("The request has only ids, no names. Technical details show the full request.")
    elif action == "change":
        notes.append(f"The request has the id of the {kind}, not its current name.")
    if action == "change":
        notes.append("Other fields stay the same.")
    if action == "upsert":
        notes.append("If a contact with this email exists, it stays unchanged.")

    replacement: list[str] = []
    if proposal.get("fullReplacement") is True:
        given = proposal.get("omittedFields")
        omitted = [str(k) for k in given] if isinstance(given, list) else None
        owner_missing = "owner_id" in omitted if omitted is not None else "owner_id" not in fields
        # An empty list means that the request holds every current value: nothing is cleared.
        if omitted != []:
            cleared = "These fields" if omitted is not None else "Fields that are not part of this change"
            listed = f": {_omitted_labels(omitted)}" if omitted is not None else ""
            replacement.append(
                f"This saves the complete {kind}. {cleared} are cleared or set to the CRM default{listed}."
            )
            if owner_missing:
                replacement.append(f"The {kind} is saved without an owner. You can lose access to this {kind}.")
    return View(title, rows, notes, replacement, readable and not (unnamed_target and not target_id))
