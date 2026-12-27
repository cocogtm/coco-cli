"""Coco CRM writes on an approval card: the same plain words as the web card (cocoCrmProposal.ts)."""

from __future__ import annotations

import json

from coco import cards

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


# --- the time limit (COC-2436) ---------------------------------------------------------------

LIMIT = "Answer within 45 seconds. After that the request expires and does not run."
TASK = "coco-mcp-write-abc"  # the server gives this prefix to each card with the limit


def _create() -> dict:
    return _partial("Create contact", "POST", f"{ROOT}/contacts", {"name": "Ada"})


def test_a_crm_card_shows_its_time_limit_above_the_question(drive, capsys) -> None:
    _c, frames, prompts, _s = drive([_card(_create(), TASK)], ["v", "y"])
    shown = capsys.readouterr().out
    assert shown.count(LIMIT) == 1  # [v]iew comes later: the limit is not said again as if it were new
    assert shown.index("Create contact: Ada") < shown.index(LIMIT)
    assert sum(prompt.startswith("approve?") for prompt in prompts) == 2
    assert [f["approved"] for f in frames if f["type"] == "approval_response"] == [True]


def test_a_batch_shows_the_time_limit_once(drive, capsys) -> None:
    tasks = [TASK + "1", TASK + "2"]
    drive([*(_card(_create(), task, batchId="B1") for task in tasks),
           {"type": "approval_batch_ready", "batchId": "B1", "taskIds": tasks}], ["n"], replies=2)
    assert capsys.readouterr().out.count(LIMIT) == 1


def test_a_card_with_another_limit_shows_none(drive, capsys) -> None:
    drive([{**_card(_create(), "T1"), "payload": {"type": "api_call", "host": "example.test"}}], ["n"])
    assert "Answer within" not in capsys.readouterr().out


def test_a_card_that_is_rejected_without_a_terminal_shows_no_limit(drive, capsys) -> None:
    drive([_card(_create(), TASK)], [], interactive=False)
    assert "Answer within" not in capsys.readouterr().out
