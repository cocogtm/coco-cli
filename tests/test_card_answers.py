"""Card answers are the frames that the web app sends (COC-2373). Each test names its web source."""

from __future__ import annotations

import pytest

from coco import cards


def _replies(frames: list[dict]) -> list[dict]:
    return [f for f in frames if f["type"] not in ("chat", "cancel")]


def _draft(**fields) -> dict:
    return {
        "type": "strategy_draft", "taskId": "D1", "strategyId": "ST", "version": 1,
        "draft": {"title": "Outbound", "type": "lead_outbound", "objective": "get meetings", **fields},
    }


def _answer(**fields) -> dict:
    return {"type": "approval_response", "taskId": "D1", **fields}


_WEEKLY = {"monitoring_cadence": "weekly"}
_NOT_NOW = {"approved": False, "cancelAfterResponse": True}


# StrategyDraftCard.tsx handleActivation / handleApprove / handleReject, Coco.tsx onApprove / onReject
@pytest.mark.parametrize(
    ("fields", "typed", "sent"),
    [
        (_WEEKLY, "r", {"approved": True, "activationMode": "run_now"}),
        (_WEEKLY, "m", {"approved": True, "activationMode": "monitor"}),
        (_WEEKLY, "m on Mondays", {"approved": True, "activationMode": "monitor", "responseText": "on Mondays"}),
        (_WEEKLY, "l", {**_NOT_NOW, "activationMode": "not_now"}),
        (_WEEKLY, "l after the launch", {**_NOT_NOW, "activationMode": "not_now", "responseText": "after the launch"}),
        (_WEEKLY, "n", {**_NOT_NOW, "activationMode": "not_now"}),
        ({}, "y", {"approved": True}),
        ({}, "y keep it short", {"approved": True, "responseText": "keep it short"}),
        ({}, "n", _NOT_NOW),
        ({}, "n too broad", {**_NOT_NOW, "responseText": "too broad"}),
        ({}, "l", _NOT_NOW),
    ],
)
def test_strategy_draft_sends_the_frame_of_the_web_app(drive, fields, typed, sent) -> None:
    _c, frames, _p, _s = drive([_draft(**fields)], [typed])
    assert _replies(frames) == [_answer(**sent)]


# hasRecurringActivation in StrategyDraftCard.tsx
@pytest.mark.parametrize(
    ("fields", "recurring"),
    [
        ({}, False),
        ({"monitoring_cadence": "  "}, False),
        ({"monitoring_cadence": None, "triggers": None}, False),
        ({"triggers": [{"type": "manual"}]}, False),
        ({"triggers": [{"type": "manual"}, {"type": "scheduled", "schedule_expr": "0 9 * * 1"}]}, True),
        ({"triggers": [{"type": "event"}]}, True),
        (_WEEKLY, True),
    ],
)
def test_run_now_and_monitor_are_offered_only_for_a_recurring_draft(fields, recurring) -> None:
    prompts: list[str] = []
    answers = iter(["", "x", "m", "n"])  # `m` answers only a recurring draft
    replies = cards.strategy_draft(_draft(**fields), lambda p: prompts.append(p) or next(answers), cards.Turn())
    assert ("onitor" in prompts[0] and "un now" in prompts[0]) is recurring
    assert len(prompts) == (3 if recurring else 4)  # an empty line and an unknown word never answer
    assert replies[0]["approved"] is recurring


def test_without_a_terminal_a_recurring_draft_is_put_away(drive) -> None:
    _c, frames, _p, _s = drive([_draft(**_WEEKLY)], [], interactive=False)
    assert _replies(frames) == [_answer(**_NOT_NOW, activationMode="not_now")]


def test_draft_card_counts_what_it_cuts_and_v_shows_the_whole_text(capsys) -> None:
    step = {"name": "Find leads", "description": "d" * 300 + " password=hunter2 THE-END", "tool": "apollo"}
    draft = _draft(execution_steps=[step], risks=["r" * 250 + "RISK-END"], budget={"total_monthly_credits": 70},
                   approval_gates=[{"before_step": "Send", "reason": "writes"}],
                   triggers=[{"type": "scheduled", "schedule_expr": "0 9 * * 1"}])
    prompts: list[str] = []
    seen: list[str] = []
    answers = iter(["v", "r"])

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        seen.append(capsys.readouterr().out)
        return next(answers)

    replies = cards.strategy_draft(draft, ask, cards.Turn())
    assert [r["approved"] for r in replies] == [True]
    assert all(p.endswith(" / [v]iew full text: ") for p in prompts) and len(prompts) == 2
    short, whole = seen
    assert "Find leads" in short and "before_step: Send; reason: writes" in short
    assert "schedule_expr: 0 9 * * 1" in short
    assert "THE-END" not in short and short.count("hidden characters: ") == 2
    assert "hidden characters: 58\n" in short  # 258 characters, 200 shown
    assert "not shown: budget" in short
    for text in ("THE-END", "RISK-END", "tool: apollo", "total_monthly_credits"):
        assert text in whole
    assert "hidden characters" not in whole and "hunter2" not in short + whole


def test_a_short_draft_has_nothing_to_view(drive) -> None:
    _c, _f, prompts, _s = drive([_draft(risks=["spam"])], ["v", "n"])
    assert [p for p in prompts if p != "> "] == ["approve? [y]es / [n]o (+note): "] * 2


def test_draft_text_hides_a_secret_that_is_split_by_a_control_character(capsys) -> None:
    draft = _draft(risks=["pass\x00word=S1x"], execution_steps=[{"name": "a", "api_key": "S2x"}],
                   fallback_path="pass\x00word=S3x")
    answers = iter(["v", "n"])
    cards.strategy_draft(draft, lambda _p: next(answers), cards.Turn())
    shown = capsys.readouterr().out
    assert not any(secret in shown for secret in ("S1x", "S2x", "S3x"))


def _choice(qid: str = "Q1", **meta) -> dict:
    return {
        "type": "choice_card", "cardId": "K1",
        "question": {"id": qid, "ask": "Pick one", "choices": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
                     "responseShape": {"metadata": meta}},
    }


def _pick(**fields) -> dict:
    return {"type": "choice_response", "cardId": "K1", "questionId": "Q1", **fields}


# ChoiceCard.tsx renderedChoices, customAnswerHandler, pickChoice
@pytest.mark.parametrize(
    ("meta", "typed", "sent"),
    [
        ({"visibleChoiceIds": []}, ["2"], {"choiceId": "b"}),
        ({"visibleChoiceIds": ["b"]}, ["1"], {"choiceId": "b"}),
        ({}, ["0", "", "mine"], {"choiceId": "__custom__", "customAnswer": "mine"}),
        ({"allowCustomAnswer": False}, ["0", "1"], {"choiceId": "a"}),
        ({"optionOnly": True}, ["0", "1"], {"choiceId": "a"}),
        ({"activeTaxonomy": True}, ["0", "1"], {"choiceId": "a"}),
        ({"allowDetailText": True}, ["1"], {"choiceId": "a"}),
        ({"detail_required_for": ["a"]}, ["2"], {"choiceId": "b"}),
        ({"detail_required_for": ["a"]}, ["1", "", "why"], {"choiceId": "a", "detailText": "why"}),
        ({"optional_detail_for": ["a"]}, ["1", ""], {"choiceId": "a"}),
        ({"optional_detail_for": ["a"], "allowDetailText": False}, ["1"], {"choiceId": "a"}),
        ({"detail_required_for": ["a"], "optionOnly": True}, ["1"], {"choiceId": "a"}),
    ],
)
def test_choice_card_answers_like_the_web_app(meta, typed, sent) -> None:
    answers = iter(typed)
    replies = cards.choice_card(_choice(**meta), lambda _p: next(answers), cards.Turn())
    assert replies == [_pick(**sent)]
    assert list(answers) == []  # every typed line was asked for, and nothing more


def test_an_onboarding_question_with_fixed_choices_offers_no_free_answer(capsys) -> None:
    for qid in ("q_crm_setup", "q_company_stage"):  # the web shows only the choices for these
        cards.choice_card(_choice(qid), lambda _p: "1", cards.Turn())
    assert "other" not in capsys.readouterr().out


def _question(choices: list | None = None) -> dict:
    return {"type": "approval_needed", "taskId": "T9", "toolName": "clarify", "description": "Which list?",
            **({} if choices is None else {"toolArgs": {"choices": choices}})}


def _said(text: str) -> dict:
    return {"type": "approval_response", "taskId": "T9", "approved": True, "responseText": text}


def test_a_question_has_the_title_question(drive, capsys) -> None:
    drive([_question(["a", "b"])], ["1"])
    shown = capsys.readouterr().out
    assert "QUESTION\nWhich list?\n" in shown
    assert "APPROVAL" not in shown and "clarify" not in shown


# ApprovalCard.tsx normalizedChoices, handleClarificationChoice
def test_a_number_that_is_not_in_the_list_is_asked_again(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_question([" a ", "", "b", "c"])], ["9", "0", "9" * 5000, "", "3"])
    assert _replies(frames) == [_said("c")]
    assert capsys.readouterr().out.count("not in the list") == 3


def test_a_number_is_an_answer_when_it_is_a_choice_or_there_is_no_list() -> None:
    assert cards._clarify(_question(["10", "50"]), lambda _p: "50") == _said("50")
    assert cards._clarify(_question(), lambda _p: "9") == _said("9")


# Coco.tsx onReject and ChatContext.tsx sendApprovalBatch: no cancelAfterResponse on a tool card
def test_a_refused_tool_card_ends_only_its_action(drive) -> None:
    card = {"type": "approval_needed", "taskId": "T1", "toolName": "x", "description": "d",
            "payload": {"type": "hubspot_write"}}
    refused = {"type": "approval_response", "approved": False}
    _c, frames, _p, _s = drive([card], ["n too risky"])
    assert _replies(frames) == [{**refused, "taskId": "T1", "responseText": "too risky"}]
    _c, frames, _p, _s = drive([{**card, "payload": {"type": "new"}}], ["n"])
    assert _replies(frames) == [{**refused, "taskId": "T1"}]
    members = [{**card, "taskId": t, "batchId": "B"} for t in ("T1", "T2")]
    ready = {"type": "approval_batch_ready", "batchId": "B", "taskIds": ["T1", "T2"]}
    _c, frames, _p, _s = drive([*members, ready], ["n"], replies=2)
    assert _replies(frames) == [{**refused, "taskId": "T1"}, {**refused, "taskId": "T2"}]
