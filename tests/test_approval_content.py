"""What an approval card shows: the price, the whole content on request, and no secrets."""

from __future__ import annotations

import pytest

from coco import cards
from coco.output import redact_approval


def _card(payload: dict, task: str = "T1", **extra) -> dict:
    return {"type": "approval_needed", "taskId": task, "toolName": payload.get("type", "x"),
            "description": "Do it?", "payload": payload, **extra}


# The frame of coco-hermes browser_gate.py, as the web fixture browser-session-approval-frame.json.
_BROWSER = {"type": "browser_session", "kind": "browser_session", "host": "example.com",
            "conversationId": "conv-1", "tenantId": "tenant-1", "sessionCostCredits": 25}


def test_browser_session_card_shows_the_site_and_the_price(drive, capsys) -> None:
    drive([_card({**_BROWSER, "sessionCostCredits": 40})], ["n"])
    shown = capsys.readouterr().out
    assert "site: example.com" in shown
    assert "price: 40 credits, charged once per site in this chat" in shown
    assert "[redacted]" not in shown


def _shown(payload: dict, capsys, **extra) -> str:
    cards._print(cards._approval_lines(_card(payload, **extra)))
    return capsys.readouterr().out


@pytest.mark.parametrize("cost", [None, "40", True, float("nan"), float("inf")])
def test_browser_session_price_falls_back_to_the_web_default(capsys, cost) -> None:
    shown = _shown({"type": "browser_session", "sessionCostCredits": cost}, capsys)
    assert "site: this site" in shown
    assert "price: 25 credits, charged once per site in this chat" in shown
    assert "sessionCostCredits" not in shown


def test_internal_ids_and_the_second_kind_line_are_not_printed(capsys) -> None:
    shown = _shown(_BROWSER, capsys)
    for hidden in ("conv-1", "tenant-1", "conversationId", "tenantId", "kind"):
        assert hidden not in shown
    assert "type: browser_session" in shown
    assert "kind: other" in _shown({"type": "mcp_write", "kind": "other"}, capsys)  # new information


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"type": "api_call", "method": "POST", "url": "https://x.io/a", "body": "hi"},
         ["method: POST", "url: https://x.io/a", "body: hi"]),
        ({"type": "hubspot_write", "action": "update", "object_type": "deal", "fields": {"amount": 900}},
         ["action: update", "object_type: deal", '"amount": 900']),
        ({"type": "mcp_write", "provider": "Clay", "toolName": "enrich", "itemCount": 3, "spendsCredits": True,
          "argumentsPreview": {"dataPoints": [{"type": "Email"}, {"type": "Custom", "dataPointName": "Fit"}, "X", 1]}},
         ["price: uses Clay credits, records: 3, data points: Email, Custom Fit, X, unnamed", "toolName: enrich"]),
        ({"type": "strategy_run", "skill_name": "outbound", "input_preview": {"rows": 5}},
         ["skill_name: outbound", '"rows": 5']),
        ({"type": "strategy_step", "tool": "send", "envelope": {"targeting": {"t": "x" * 900}, "budget": {"max_credits": 70}}},
         ["tool: send", "budget: {", '"max_credits": 70', '"targeting"']),
        ({"type": "paid_tool", "tool": "image", "estimated_cost": "$0.04 per image", "cost_note": "Billed by X"},
         ["tool: image", "estimated cost: $0.04 per image", "cost note: Billed by X"]),
        ({"type": "paid_tool", "tool": "image"},
         ["estimated cost: Cost depends on the configured provider."]),
        ({"type": "egress_url", "kind": "egress_url", "urls": ["https://a.io/?q=1", "https://b.io"]},
         ["https://a.io/?q=1", "https://b.io"]),
        (_BROWSER, ["site: example.com", "price: 25 credits"]),
    ],
)
def test_one_card_per_known_type(capsys, payload, expected) -> None:
    shown = _shown(payload, capsys, estimatedCredits=11.2)
    for text in [*expected, "estimate: ~12 credits (final may vary)"]:
        assert text in shown
    assert "[redacted]" not in shown


def test_every_known_type_has_a_card_test() -> None:
    marks = test_one_card_per_known_type.pytestmark
    tested = {case[0]["type"] for mark in marks for case in mark.args[1]}
    assert tested == cards.KNOWN_TYPES


_LONG = "a" * 700 + "b" * 50 + " password=hunter2 \x1b[31mTHE-END"


def test_cut_value_says_so_and_v_shows_it_whole_before_the_answer(drive, capsys) -> None:
    card = _card({"type": "api_call", "body": _LONG})
    _c, frames, prompts, _s = drive([card], ["v", "y"])
    asked = [p for p in prompts if p.startswith("approve?")]
    assert asked == ["approve? [y]es / [n]o (+note) / [v]iew full text: "] * 2
    assert [f["approved"] for f in frames if f["type"] == "approval_response"] == [True]
    shown = capsys.readouterr().out
    first, whole = shown.split("APPROVAL  ")[1:]
    safe = "a" * 700 + "b" * 50 + " password=[redacted] [31mTHE-END"
    assert f"hidden characters: {len(safe) - 700}\n" in first and "THE-END" not in first
    assert safe in whole and "hidden characters" not in whole
    assert "hunter2" not in shown and "\x1b" not in shown


def test_v_is_not_an_answer_when_nothing_is_cut(drive) -> None:
    _c, frames, prompts, _s = drive([_card(_BROWSER)], ["v", "n"])
    assert [p for p in prompts if p.startswith("approve?")] == ["approve? [y]es / [n]o (+note): "] * 2
    assert [f["approved"] for f in frames if f["type"] == "approval_response"] == [False]


def test_cut_notice_survives_a_header_at_the_cut(capsys) -> None:
    body = "x" * 692 + "\nToken:\n" + "y" * 40
    assert "hidden characters: " in _shown({"type": "api_call", "body": body}, capsys)


def test_unknown_type_can_be_viewed_but_only_rejected(capsys) -> None:
    prompts: list[str] = []
    answers = iter(["v", "y", "n"])
    ask = lambda p: prompts.append(p) or next(answers)
    replies = cards.approval_needed(_card({"type": "new", "body": _LONG}), ask, cards.Turn())
    assert [r["approved"] for r in replies] == [False]
    assert prompts == ["reject? [n]o / [v]iew full text: "] * 3
    assert capsys.readouterr().out.count("THE-END") == 1


def test_batch_uses_the_same_rules(capsys) -> None:
    st = cards.Turn()
    st.pending = {
        "A": _card(_BROWSER, "A"),
        "B": _card({"type": "api_call", "body": _LONG}, "B", estimatedCredits=2),
        "C": _card({"type": "api_call", "body": "short"}, "C", estimatedCredits=3.5),
    }
    prompts: list[str] = []
    seen: list[str] = []
    answers = iter(["v", "y"])

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        seen.append(capsys.readouterr().out)
        return next(answers)

    replies = cards.approval_batch_ready({"taskIds": ["A", "B", "C"]}, ask, st)
    assert [r["approved"] for r in replies] == [True, True, True]
    assert prompts == ["approve all 3 listed actions in this batch? [y]es / [n]o / [v]iew full text: "] * 2
    assert "price: 25 credits, charged once per site in this chat" in seen[0]
    assert "hidden characters: " in seen[0] and "THE-END" not in seen[0]
    assert "estimates together: ~6 credits (final may vary)" in seen[0]
    assert "conv-1" not in seen[0] and "tenant-1" not in seen[0]
    assert "[2/3]" in seen[1] and "THE-END" in seen[1] and "hunter2" not in seen[1]
    assert "[1/3]" not in seen[1] and "[3/3]" not in seen[1]  # only the cut action is repeated


def test_without_a_terminal_a_cut_write_card_is_still_refused(drive, capsys) -> None:
    card = _card({"type": "api_call", "body": _LONG})
    _c, frames, prompts, _s = drive([card], [], interactive=False)
    assert [f for f in frames if f["type"] == "approval_response"] == [
        {"type": "approval_response", "taskId": "T1", "approved": False, "cancelAfterResponse": True}
    ]
    assert not any(p.startswith("approve?") for p in prompts)
    assert "interactive terminal" in capsys.readouterr().out


def test_harmless_numbers_and_flags_are_shown(capsys) -> None:
    fields = {"sessionCostCredits": 25, "input_tokens": 1200, "inputTokens": 7, "tokenBudget": 0.5,
              "max_sessions": 3, "session_count": 6, "credits_per_token": 2, "pricePerSession": 4, "has_token": True,
              "sessionActive": False}
    assert redact_approval(fields) == fields
    assert redact_approval({"usage": [{"maxTokens": 9}]}) == {"usage": [{"maxTokens": 9}]}
    shown = _shown({"type": "mcp_write", **fields, "nested": fields}, capsys)
    assert "[redacted]" not in shown
    assert "inputTokens: 7\n" in shown and '"inputTokens": 7' in shown and "has_token: true" in shown


def test_secrets_stay_hidden(capsys) -> None:
    secrets = {"session": "S1x", "sessionCostCredits": "S2x", "input_tokens": "S3x", "api_token": "S4x",
               "token": 918273, "access_token": 918273, "session_id": 918273, "sessionId": 918273,
               "token_value": 918273, "sessionid": 918273,
               "token_2fa": 918273, "session_identifier": 918273, "session_token_v2": 918273, "password": 918273, "secret_tokens": 918273,
               "code": 918273, "tokens": ["S5x"], "session_data": {"n": "S6x"}}
    assert set(redact_approval(secrets).values()) == {"[redacted]"}
    payload = {"type": "mcp_write", **secrets, "deep": [{"more": secrets}],
               "args": '{"token": "S7x", "n": {"cookie": "S8x"}}',
               "text": "use session_token=S9x then\nAuthorization: Bearer SAx", "split": "pass\x00word=SBx",
               "password=SCx": 5}
    for full in (False, True):
        cards._print(cards._approval_lines(_card(payload), full=full))
    shown = capsys.readouterr().out
    for number in "123456789ABC":
        assert f"S{number}x" not in shown
    assert "918273" not in shown
