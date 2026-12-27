"""Coco CRM writes on an approval card: the same plain words as the web card (cocoCrmProposal.ts)."""

from __future__ import annotations

import json

import pytest

from coco import cards, crmcard
from coco.output import describe

# All names, ids and values are invented (as in the web test CocoCrmWriteProposal.test.tsx).
DEAL_ID = "33333333-3333-4333-8333-333333333333"
OWNER_ID = "44444444-4444-4444-8444-444444444444"
CONTACT_ID = "55555555-5555-4555-8555-555555555555"
STAGE_ID = "66666666-6666-4666-8666-666666666666"
ROOT = "/api/v1/modules/crm-core"
DEAL_FIELDS = {
    "amount": 72000,
    "close_date": "2026-12-18",
    "company_id": "77777777-7777-4777-8777-777777777777",
    "contact_ids": [CONTACT_ID],
    "currency": "EUR",
    "name": "Example: CRM project",
    "next_step": "Get a decision on the proposal",
    "owner_id": OWNER_ID,
    "pipeline_id": "88888888-8888-4888-8888-888888888888",
    "stage_id": STAGE_ID,
}


def _crm(**overrides) -> dict:
    return {
        "operationId": "11111111-1111-4111-8111-111111111111",
        "mcpId": "22222222-2222-4222-8222-222222222222",
        "operation": "Replace deal fields",
        "method": "PUT",
        "path": f"{ROOT}/deals/{DEAL_ID}",
        "fields": DEAL_FIELDS,
        "environment": "production",
        "fullReplacement": True,
        "omittedFields": ["custom_fields", "probability", "probability_f"],
        **overrides,
    }


def _partial(operation: str, method: str, path: str, fields: dict) -> dict:
    proposal = _crm(operation=operation, method=method, path=path, fields=fields)
    del proposal["fullReplacement"], proposal["omittedFields"]
    return proposal


def _card(crm: dict, task: str = "T1", **extra) -> dict:
    payload = {"type": "mcp_write", "provider": "CRM / Database", "operation": crm.get("operation"),
               "argumentsPreview": {"id": DEAL_ID}, "cocoCrmWrite": crm}
    return {"type": "approval_needed", "taskId": task, "toolName": "coco_crm_update_deal",
            "description": f"Approve {crm.get('operation')} via CRM / Database?", "payload": payload, **extra}


def _shown(crm: dict, capsys, full: bool = False) -> str:
    cards._print(cards._approval_lines(_card(crm), full))
    return capsys.readouterr().out


def _technical_words_absent(shown: str) -> None:
    for word in ("PUT", "/api/", "cocoCrmWrite", "argumentsPreview", "omitted", "via CRM", "Replace deal fields"):
        assert word not in shown


def test_create_contact_names_the_action_the_record_and_the_fields(capsys) -> None:
    crm = _partial("Create contact", "POST", f"{ROOT}/contacts",
                   {"email": "ada@example.test", "first_name": "Ada", "last_name": "Example"})
    shown = _shown(crm, capsys)
    assert shown.splitlines()[:5] == [
        "APPROVAL  coco_crm_update_deal",
        "Create contact: Ada Example",
        "  First name: Ada",
        "  Last name: Example",
        "  Email: ada@example.test",
    ]
    assert "Technical details" not in shown
    _technical_words_absent(shown)


def test_replace_deal_shows_values_in_plain_words_and_warns_about_cleared_fields(capsys) -> None:
    shown = _shown(_crm(), capsys)
    lines = shown.splitlines()
    assert lines[1] == "Update deal: Example: CRM project"
    for row in ("  Name: Example: CRM project", "  Amount: €72,000", "  Close date: 18 December 2026",
                "  Next step: Get a decision on the proposal"):
        assert row in lines
    assert not any(line.startswith("  Currency:") for line in lines)
    assert "Also saved with the deal: company, 1 contact, owner, pipeline, stage." in lines
    assert ("warning: This saves the complete deal. These fields are cleared or set to the CRM default: "
            "probability, custom fields.") in lines
    assert "lose access" not in shown
    assert DEAL_ID not in shown and "_id" not in shown
    _technical_words_absent(shown)


def test_replace_without_owner_warns_about_lost_access(capsys) -> None:
    fields = {k: v for k, v in DEAL_FIELDS.items() if k != "owner_id"}
    shown = _shown(_crm(fields=fields, omittedFields=["custom_fields", "owner_id"]), capsys)
    assert ("warning: This saves the complete deal. These fields are cleared or set to the CRM default: "
            "owner, custom fields.") in shown
    assert "warning: The deal is saved without an owner. You can lose access to this deal." in shown
    unknown = _shown(_crm(fields=fields, omittedFields=None), capsys)
    assert "Fields that are not part of this change are cleared or set to the CRM default." in unknown
    assert "You can lose access to this deal." in unknown
    kept = _shown(_crm(fields={**DEAL_FIELDS, "probability": 60}, omittedFields=[]), capsys)
    assert "  Probability: 60%" in kept and "warning" not in kept and "cleared" not in kept


def test_change_contact_keeps_the_other_fields_and_shows_the_target_id(capsys) -> None:
    crm = _partial("Change contact fields", "PATCH", f"{ROOT}/contacts/{CONTACT_ID}",
                   {"job_title": "CTO", "owner_id": OWNER_ID})
    lines = _shown(crm, capsys).splitlines()
    assert lines[1:5] == ["Update contact", f"  Contact id: {CONTACT_ID}", "  Job title: CTO", f"  Owner id: {OWNER_ID}"]
    assert "The request has the id of the contact, not its current name. Other fields stay the same." in lines


def test_move_deal_stage(capsys) -> None:
    crm = _partial("Move deal to stage", "PUT", f"{ROOT}/deals/{DEAL_ID}/stage", {"stage_id": STAGE_ID})
    lines = _shown(crm, capsys).splitlines()
    assert lines[1:4] == ["Move deal to another stage", f"  Deal id: {DEAL_ID}", f"  New stage id: {STAGE_ID}"]
    assert ("This moves one deal to another stage. The request has only ids, no names. "
            "Technical details show the full request.") in lines
    assert "warning" not in "\n".join(lines)


def test_attach_contacts(capsys) -> None:
    crm = _partial("Attach contacts to deal", "POST", f"{ROOT}/deals/{DEAL_ID}/contacts",
                   {"contact_ids": [CONTACT_ID, OWNER_ID]})
    lines = _shown(crm, capsys).splitlines()
    assert lines[1:4] == ["Add 2 contacts to a deal", f"  Deal id: {DEAL_ID}", f"  Contact ids: {CONTACT_ID}, {OWNER_ID}"]
    assert any(line.startswith("This links 2 contacts to one deal.") for line in lines)


def test_find_or_create_and_other_titles(capsys) -> None:
    upsert = _shown(_partial("Find or create contact by email", "POST", f"{ROOT}/contacts/upsert",
                             {"email": "ada@example.test"}), capsys)
    assert "Find or create contact: ada@example.test" in upsert
    assert "If a contact with this email exists, it stays unchanged." in upsert
    company = _shown(_partial("Create company", "POST", f"{ROOT}/companies", {"name": "Example GmbH", "size": "mid_market"}), capsys)
    assert "Create company: Example GmbH" in company and "  Company size: Mid-market" in company
    other = _shown(_partial("Archive everything", "POST", f"{ROOT}/x", {"name": "X"}), capsys)
    assert "Archive everything" in other.splitlines()[1]


def test_values_are_never_rounded_or_changed(capsys) -> None:
    fields = {**DEAL_FIELDS, "amount": 1234.567, "currency": "euros", "close_date": "2026-02-31",
              "probability": 60, "probability_f": 0.605, "renewal_risk": "high", "is_key_account": True,
              "custom_fields": {"region": "DACH"}, "next_step": "", "tags": ["a", "b"]}
    shown = _shown(_crm(fields=fields), capsys)
    for row in ("  Amount: 1,234.567", "  Currency: euros", "  Close date: 2026-02-31", "  Probability: 60%",
                "  Probability (exact): 60.5%", "  Renewal risk: high", "  Is key account: Yes",
                '  Custom fields: {"region":"DACH"}', "  Next step: (empty)", "  Tags: a, b"):
        assert row in shown.splitlines()
    assert "  Amount: $10.50" in _shown(_crm(fields={"name": "X", "amount": 10.5, "currency": "USD"}), capsys)


def test_v_shows_the_exact_request_and_the_answer_frame_is_unchanged(drive, capsys) -> None:
    _c, frames, prompts, _s = drive([_card(_crm())], ["v", "y looks right"])
    asked = [p for p in prompts if p.startswith("approve?")]
    assert asked == ["approve? [y]es / [n]o (+note) / [v]iew full text: "] * 2
    replies = [f for f in frames if f["type"] == "approval_response"]
    assert replies == [{"type": "approval_response", "taskId": "T1", "approved": True, "responseText": "looks right"}]
    first, whole = capsys.readouterr().out.split("APPROVAL  ")[1:]
    assert "Technical details" not in first and "Technical details" in whole
    assert f"PUT {ROOT}/deals/{DEAL_ID}" in whole and "Replace deal fields · production" in whole
    assert "Fields not sent: custom_fields, probability, probability_f" in whole
    assert json.dumps(DEAL_FIELDS, indent=2).replace("\n", "\n    ") in whole
    assert "Your approval is only for these fields and this record." in whole


def test_secrets_are_redacted_and_long_values_say_they_are_cut(capsys) -> None:
    long = "a" * 700 + "b" * 50 + " password=hunter2 \x1b[31mEND"
    fields = {"name": "X", "next_step": long, "api_key": "sk-live-123", "note": "token: abc123"}
    shown = _shown(_crm(fields=fields), capsys)
    assert "hunter2" not in shown and "sk-live-123" not in shown and "abc123" not in shown
    assert "\x1b" not in shown
    assert "  Api key: [redacted]" in shown
    assert "    ... cut here, hidden characters: " in shown and "END" not in shown.split("Technical")[0]
    whole = _shown(_crm(fields=fields), capsys, full=True)
    assert "password=[redacted] [31mEND" in whole and "hunter2" not in whole


def test_unreadable_fields_show_the_technical_details_at_once(capsys) -> None:
    shown = _shown(_crm(fields="unexpected"), capsys)
    assert "Technical details" in shown and "unexpected" in shown
    moved = _shown(_partial("Move deal to stage", "PUT", "/unexpected", {"stage_id": STAGE_ID}), capsys)
    assert "Technical details" in moved and "PUT /unexpected" in moved


def test_batch_member_uses_the_crm_view(capsys) -> None:
    st = cards.Turn()
    st.pending = {"A": _card(_crm(), "A"), "B": _card(_crm(), "B")}
    replies = cards.approval_batch_ready({"taskIds": ["A", "B"]}, lambda _p: "n", st)
    assert [r["approved"] for r in replies] == [False, False]
    shown = capsys.readouterr().out
    assert shown.count("Update deal: Example: CRM project") == 2
    assert "Replace deal fields via CRM" not in shown


def test_card_without_coco_crm_write_keeps_the_generic_view(capsys) -> None:
    payload = {"type": "mcp_write", "provider": "Clay", "operation": "enrich", "argumentsPreview": {"rows": 2}}
    card = {"type": "approval_needed", "taskId": "T1", "toolName": "clay_enrich", "description": "Do it?",
            "payload": payload}
    assert cards._approval_lines(card) == [
        "APPROVAL  clay_enrich", "Do it?", "type: mcp_write", "  provider: Clay", "  operation: enrich",
        '  argumentsPreview: {\n      "rows": 2\n    }',
    ]


# --- the result line of a write (COC-2432) ---------------------------------------------------

OPERATION_ID = "11111111-1111-4111-8111-111111111111"
ADA = {"email": "ada@example.test", "first_name": "Ada", "last_name": "Example"}


def _written(**overrides) -> str:
    """What the write tools return (A1WriteOperationResponse), as the MCP server wraps it."""
    done = {"id": OPERATION_ID, "state": "succeeded", "approvalExpiresAt": "2026-12-27T10:00:00+00:00",
            "transportDisabled": False, "errorClass": None, "errorStatusCode": None, "nextAction": "none",
            "resultType": "contact", "resultReference": CONTACT_ID, "canRetry": False, **overrides}
    return json.dumps({"result": json.dumps(done, indent=2)})


def _result(tool: str, result: str, done: dict[str, str] | None = None) -> str | None:
    frame = {"type": "tool_result", "toolName": f"mcp_coco_crm_coco_crm_{tool}", "result": result}
    return describe(frame, names=done or {})


@pytest.mark.parametrize(
    ("operation", "tool", "fields", "line"),
    [  # the result has the id of the record, with its type
        ("Create contact", "create_contact", ADA, "created contact Ada Example"),
        ("Find or create contact by email", "upsert_contact_by_email", {"email": "ada@example.test"},
         "found or created contact ada@example.test"),
        ("Create company", "create_company", {"name": "Example\nLtd"}, "created company Example Ltd"),
        ("Replace deal fields", "update_deal", DEAL_FIELDS, "updated deal Example: CRM project"),
        # the card has only the new name or an id, so the line has the id of the record
        ("Change contact fields", "patch_contact", {"first_name": "Ada"}, f"updated contact {CONTACT_ID}"),
        ("Move deal to stage", "move_deal_stage", {"stage_id": STAGE_ID}, f"moved deal {CONTACT_ID}"),
        ("Attach contacts to deal", "attach_deal_contacts", {"contact_ids": [CONTACT_ID]},
         "added contacts to deal"),
    ],
)
def test_a_finished_write_says_what_it_did(operation, tool, fields, line) -> None:
    done = crmcard.names(_card(_partial(operation, "POST", f"{ROOT}/contacts", fields)))
    kind = "attachment" if tool.startswith("attach") else line.split(CONTACT_ID)[0].split()[-1]
    assert _result(tool, _written(resultType=kind), done) == line


def test_a_write_with_no_card_or_no_reference_still_says_what_it_did() -> None:
    assert _result("create_contact", _written()) == f"created contact {CONTACT_ID}"  # autonomous: no card
    assert _result("create_contact", _written(resultReference=None)) == "created contact"
    other = {"22222222-2222-4222-8222-222222222222": "Bob"}
    assert _result("create_contact", _written(), other) == f"created contact {CONTACT_ID}"


@pytest.mark.parametrize("state", ["pending", "approved", "dispatching", "ambiguous", "denied"])
def test_a_write_that_did_not_succeed_is_never_called_done(state) -> None:
    line = _result("create_contact", _written(state=state), {OPERATION_ID: "Ada Example"})
    assert line is not None and "created" not in line and f"state: {state}" in line
    failed = _result("create_contact", _written(state=state, errorClass="approval_denied"))
    assert failed is not None and failed.startswith("failed ")


def test_the_name_of_a_record_is_redacted() -> None:
    crm = _partial("Create company", "POST", f"{ROOT}/companies", {"name": "password=hunter2xyz"})
    line = _result("create_company", _written(), crmcard.names(_card(crm)))
    assert line == "created company password=[redacted]"


def test_the_chat_shows_the_name_from_each_card_of_a_batch(drive, capsys) -> None:
    second = "99999999-9999-4999-8999-999999999999"
    ada = _partial("Create contact", "POST", f"{ROOT}/contacts", ADA)
    bob = {**_partial("Create contact", "POST", f"{ROOT}/contacts", {"name": "Bob"}), "operationId": second}
    tool = "mcp_coco_crm_coco_crm_create_contact"
    drive(
        [
            _card(ada, "T1", batchId="B1"),
            _card(bob, "T2", batchId="B1"),
            {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T2"]},
            {"type": "tool_result", "toolName": tool, "result": _written(id=second)},
            {"type": "tool_result", "toolName": tool, "result": _written()},
        ],
        ["y"],
        replies=2,
    )
    shown = capsys.readouterr().err
    assert shown.index("created contact Bob") < shown.index("created contact Ada Example")
    assert "succeeded" not in shown and "{" not in shown
