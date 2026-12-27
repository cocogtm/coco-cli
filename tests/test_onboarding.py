"""COC-2420: the whole onboarding of a new user in the terminal, with the frames of the web app.

Sources: MultiSelectCard.tsx, CompositeCard.tsx, CrmStepCard.tsx, CompanySetup.tsx, ScrapeConfirm.tsx,
companyWebsite.ts and the send code in ChatContext.tsx; backend onboarding/orchestration.py and ws/handler.py.
"""

from __future__ import annotations

import base64
import json
import time

import pytest
from test_ask import _answer, _sent, ask  # noqa: F401 - a fixture
from test_mode import backend  # noqa: F401 - a fixture
from test_pty import one_origin  # noqa: F401 - a fixture

from coco import cards
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import save
from coco.repl import Repl

_RESPONSES = ("choice_response", "multi_select_response", "composite_response", "text_response", "strategy_pick")


def _replies(frames: list[dict]) -> list[dict]:
    return [f for f in frames if f["type"] not in ("chat", "cancel")]


def _multi(**question) -> dict:
    return {
        "type": "multi_select_card", "cardId": "onboarding:q_gtm_motion_current",
        "question": {
            "id": "q_gtm_motion_current", "ask": "Which GTM motions are active today?",
            "choices": [{"id": "none_yet", "label": "No active motion yet"}, {"id": "inbound", "label": "Inbound"},
                        {"id": "plg", "label": "Product-led", "sub": "self serve"}],
            "minSelections": 1, "primaryRequired": True, "primaryPrompt": "Which one is your dominant motion?",
            **question,
        },
    }


def _multi_answer(selected: list[str], primary: str | None = None) -> dict:
    frame = {"type": "multi_select_response", "cardId": "onboarding:q_gtm_motion_current",
             "questionId": "q_gtm_motion_current", "selectedIds": selected}
    return {**frame, "primaryId": primary} if primary else frame


def _choice(qid: str, *ids: str) -> dict:
    return {
        "type": "choice_card", "cardId": f"onboarding:{qid}",
        "question": {"id": qid, "ask": f"Question {qid}?", "choices": [{"id": i, "label": i.title()} for i in ids],
                     "responseShape": {"kind": "choice", "metadata": {"activeTaxonomy": True}}},
    }


_BUDGET = {
    "type": "composite_card", "cardId": "onboarding:q_budget_resources",
    "question": {
        "id": "q_budget_resources", "ask": "What can you spend?",
        "fields": [
            {"id": "budget_monthly", "label": "Monthly budget", "type": "number", "required": False, "min": 0},
            {"id": "time_per_week", "label": "Hours per week", "type": "number", "required": True, "min": 0, "max": 168},
            {"id": "team_available", "label": "Who does the work?", "type": "binary", "required": True,
             "options": [{"id": "solo", "label": "Just me"}, {"id": "team", "label": "A team"}]},
            {"id": "note", "label": "Anything else?", "type": "text", "required": False},
            {"id": "icp", "label": "Who do you sell to?", "type": "text", "required": True, "multiline": True},
        ],
    },
}


# --- multi-select: MultiSelectCard.tsx ---------------------------------------------------------


def test_multi_select_sends_the_selection_and_the_primary_choice(drive) -> None:
    _c, frames, prompts, _s = drive([_multi()], ["2,3", "2"])
    assert _replies(frames) == [_multi_answer(["inbound", "plg"], "plg")]
    assert any("primary" in p for p in prompts)


def test_one_selection_is_its_own_primary_and_asks_no_primary(drive) -> None:
    _c, frames, prompts, _s = drive([_multi()], ["2"])
    assert _replies(frames) == [_multi_answer(["inbound"], "inbound")]
    assert not any("primary" in p for p in prompts)


def test_multi_select_checks_before_the_send(drive, capsys) -> None:
    # empty, out of range, not a number, too few for minSelections 2; then the primary must be one of the selected
    answers = ["", "4", "x", "1", "1,2,2", "3", "1"]
    _c, frames, _p, _s = drive([_multi(minSelections=2)], answers)
    assert _replies(frames) == [_multi_answer(["none_yet", "inbound"], "none_yet")]
    shown = capsys.readouterr().out
    assert "at least 2" in shown


def test_multi_select_keeps_max_selections(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_multi(maxSelections=2)], ["1,2,3", "1,3", "1"])
    assert _replies(frames) == [_multi_answer(["none_yet", "plg"], "none_yet")]
    out = capsys.readouterr().out
    assert "Select up to 2" in out and "at most 2" in out


def test_multi_select_without_a_required_primary_sends_none(drive) -> None:
    _c, frames, prompts, _s = drive([_multi(primaryRequired=False)], ["1,3"])
    assert _replies(frames) == [_multi_answer(["none_yet", "plg"])]
    assert not any("primary" in p for p in prompts)


def test_multi_select_without_choices_falls_back_to_the_link() -> None:
    assert cards.multi_select_card(_multi(choices=[]), lambda _p: "1", cards.Turn()) is None


# --- form card: CompositeCard.tsx ---------------------------------------------------------------


def test_composite_card_sends_the_values_of_the_web_form(drive) -> None:
    answers = ["", "12", "2", "", "Founders", "in Berlin", "."]
    _c, frames, _p, _s = drive([_BUDGET], answers)
    assert _replies(frames) == [{
        "type": "composite_response", "cardId": "onboarding:q_budget_resources",
        "questionId": "q_budget_resources",
        "values": {"time_per_week": 12, "team_available": "team", "icp": "Founders\nin Berlin"},
    }]


def test_composite_card_checks_each_field_before_the_send(drive, capsys) -> None:
    answers = [
        "-1", "1_000", "2.5",  # budget: below min 0, not a number in the web app, then a float
        "", "169", "nan", "1e1",  # hours: required, above max 168, not finite, then 10
        "", "3", "1",  # who: required, not an option, then solo
        "  ok  ",  # optional text, trimmed
        ".", "  ", ".", "ICP", ".",  # required multi-line text: empty twice, then a value
    ]
    _c, frames, _p, _s = drive([_BUDGET], answers)
    assert _replies(frames)[0]["values"] == {
        "budget_monthly": 2.5, "time_per_week": 10, "team_available": "solo", "note": "ok", "icp": "ICP",
    }
    shown = capsys.readouterr().out
    assert "from 0" in shown and "168" in shown


def test_composite_card_with_a_broken_field_falls_back_to_the_link() -> None:
    broken = {**_BUDGET, "question": {**_BUDGET["question"], "fields": [
        {"id": "x", "label": "X", "type": "binary", "required": True, "options": [{"id": "a", "label": "A"}]},
    ]}}
    assert cards.composite_card(broken, lambda _p: "1", cards.Turn()) is None
    assert cards.composite_card({**_BUDGET, "question": {"id": "q", "ask": "?", "fields": []}},
                                lambda _p: "1", cards.Turn()) is None


# --- an answer the server refuses: the card comes again ---------------------------------------


def test_a_refused_answer_shows_the_hint_and_asks_the_card_again(fake_ws, fake_api, cfg_home, capsys) -> None:
    refused = {"type": "error", "message": "I couldn't use that answer.", "code": "invalid_onboarding_response",
               "hint": "Please select at least one option and mark the primary choice.",
               "questionId": "q_gtm_motion_current"}
    user = _NewUser(fake_ws, fake_api, [[_multi()], [refused, _multi()], _HANDOFF])
    _code, _prompts = _run(fake_ws, fake_api, cfg_home, ["1,2", "1", "2", "/quit"])
    assert user.answers == [_multi_answer(["none_yet", "inbound"], "none_yet"), _multi_answer(["inbound"], "inbound")]
    shown = capsys.readouterr()
    assert "mark the primary choice" in shown.out + shown.err
    assert "question 2" not in shown.out + shown.err  # the same question again, not a new one


# --- without a terminal the onboarding is not answered -------------------------------------------


def test_a_pipe_does_not_answer_an_onboarding_card(drive, capsys) -> None:
    _c, frames, _prompts, _s = drive([_choice("q_company_stage", "seed", "growth")], ["1"], replies=0,
                                    interactive=False)
    assert [f for f in frames if f["type"] in _RESPONSES] == []
    shown = capsys.readouterr()
    assert "onboarding" in (shown.out + shown.err).lower()
    assert "/coco" in shown.out + shown.err


@pytest.mark.parametrize("card", [_multi(), _choice("q_company_stage", "seed")])
def test_coco_ask_stops_at_an_onboarding_card_with_exit_7(ask, fake_ws, card) -> None:  # noqa: F811
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))

    _answer(fake_ws, card)
    fake_ws.on_cancel = on_cancel
    code, out, err = ask("hello", stdin="1\n", tty=True)
    assert code == Exit.REFUSED
    assert [f["type"] for f in _sent(fake_ws)] == ["chat", "cancel"]
    assert out == ""
    assert "onboarding" in err.lower() and "/coco" in err


# --- the CRM step: CrmStepCard.tsx ---------------------------------------------------------------


_CRM = {
    "type": "choice_card", "cardId": "onboarding:q_crm_setup",
    "question": {"id": "q_crm_setup", "ask": "Do you use a CRM?", "choices": [
        {"id": "hubspot", "label": "HubSpot"}, {"id": "salesforce", "label": "Salesforce"},
        {"id": "coco_crm", "label": "No CRM yet / I want a separate prospect database"},
        {"id": "skip", "label": "Skip"}]},
}


def _tools(hubspot: str = "available") -> dict:
    row = {"transportAvailable": True, "availabilityStatus": "available"}
    return {
        "connected": [{**row, "name": "hubspot", "displayName": "HubSpot", "mcpId": "m-hs", "status": "connected",
                       "health": "working"}] if hubspot == "connected" else [],
        "available": [
            *([{**row, "name": "hubspot", "displayName": "HubSpot", "mcpId": "m-hs", "status": "available"}]
              if hubspot != "connected" else []),
            {**row, "name": "coco_crm", "displayName": "Coco CRM", "mcpId": "m-crm", "status": "available"},
        ],
    }


def _crm_answer(choice: str) -> dict:
    return {"type": "choice_response", "cardId": "onboarding:q_crm_setup", "questionId": "q_crm_setup",
            "choiceId": choice}


def _calls(fake_api) -> list[tuple[str, str]]:
    return [(r["method"], r["path"]) for r in fake_api.requests if r["path"].startswith("/api/integrations")]


def test_crm_skip_makes_no_crm_call(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/integrations/mcp/user"] = lambda _r: (200, _tools())
    _c, frames, _p, _s = drive([_CRM], ["3"])  # HubSpot, Use Coco CRM, Skip: no Salesforce row
    assert _replies(frames) == [_crm_answer("skip")]
    assert _calls(fake_api) == [("GET", "/api/integrations/mcp/user")]
    assert "Salesforce" not in capsys.readouterr().out


def test_coco_crm_is_set_up_before_the_answer(drive, fake_api) -> None:
    fake_api.handlers["/api/integrations/mcp/user"] = lambda _r: (200, _tools())
    fake_api.handlers["/api/integrations/mcp/m-crm/provision"] = lambda _r: (200, {"status": "connected"})
    _c, frames, _p, _s = drive([_CRM], ["2"])
    assert _replies(frames) == [_crm_answer("coco_crm")]
    assert _calls(fake_api)[-1] == ("POST", "/api/integrations/mcp/m-crm/provision")


def test_a_failed_coco_crm_setup_sends_no_answer_and_asks_again(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/integrations/mcp/user"] = lambda _r: (200, _tools())
    fake_api.handlers["/api/integrations/mcp/m-crm/provision"] = lambda _r: (500, {"detail": "CRM is down"})
    _c, frames, _p, _s = drive([_CRM], ["2", "3"])
    assert _replies(frames) == [_crm_answer("skip")]
    assert "CRM is down" in capsys.readouterr().err


def test_hubspot_answers_first_then_prints_the_link_and_waits(drive, fake_api, monkeypatch, capsys) -> None:
    opened: list[str] = []
    monkeypatch.setattr("coco.openpage.open_page.__defaults__", (opened.append,))
    monkeypatch.setattr("coco.integrations._EVERY", 0.01)
    looks = iter([_tools(), _tools(), _tools("connected")])
    fake_api.handlers["/api/integrations/mcp/user"] = lambda _r: (200, next(looks, _tools("connected")))
    _c, frames, _p, _s = drive([_CRM], ["1"])
    assert _replies(frames) == [_crm_answer("hubspot")]
    shown = capsys.readouterr()
    link = f"{fake_api.url}/integrations?connect=hubspot"
    assert link in shown.out and opened == [link]
    assert "HubSpot is connected." in shown.out


def test_a_crm_that_cannot_be_connected_now_saves_the_answer_and_does_not_wait(
    drive, fake_api, monkeypatch, capsys
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("coco.openpage.open_page.__defaults__", (opened.append,))
    soon = _tools()
    soon["available"][0] = {**soon["available"][0], "transportAvailable": False, "availabilityStatus": "coming_soon"}
    fake_api.handlers["/api/integrations/mcp/user"] = lambda _r: (200, soon)
    _c, frames, _p, _s = drive([_CRM], ["1"])
    assert _replies(frames) == [_crm_answer("hubspot")]
    assert opened == []
    assert "cannot be connected for your account now" in capsys.readouterr().err


# --- the full run: first card to onboarding_complete ---------------------------------------------


def _token_with_sub() -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "u-1"}).encode()).decode().rstrip("=")
    return f"h.{payload}.s"


_STRATEGY = {
    "type": "strategy_options", "cardId": "onboarding:first_strategy_options",
    "prompt": "Pick the first GTM strategy you want Coco to shape.",
    "options": [{"id": "s1", "name": "Founder outbound", "tagline": "10 calls", "description": "d", "shape": [],
                 "recommended": True, "whyRecommended": "Recommended because you are early"},
                {"id": "s2", "name": "Inbound", "tagline": "t", "description": "d", "shape": []}],
}
_COMPLETE = {"type": "onboarding_complete", "tier": "quick", "creditBalance": 500,
             "unlockedFeatures": ["chat", "dashboard"]}
_HANDOFF = [_COMPLETE, {"type": "complete", "conversationId": "C1", "message": "ok"}]  # no strategy card


class _NewUser:
    """The deterministic onboarding of the backend: a card after session_ready, the next after each answer."""

    def __init__(self, fake_ws, fake_api, steps: list[list[dict]], status: dict | None = None) -> None:
        self.steps = list(steps)
        self.answers: list[dict] = []
        token = _token_with_sub()
        fake_api.handlers["/api/auth/cli/refresh"] = lambda _r: (200, {"token": token, "expiresIn": 900})
        fake_api.handlers["/api/settings/u-1"] = lambda _r: (200, {"autonomyMode": "ask"})
        fake_api.handlers["/api/users/u-1/status"] = lambda _r: (200, {
            "onboardingComplete": False, "quickComplete": False, "creditBalance": 0, "lastCompletedQuestion": 0,
            "workspaceSetupPending": False, "companyReviewed": True, **(status or {}),
        })
        fake_ws.on_session = self.on_session
        fake_ws.on_frame = self.on_frame

    async def _next(self, ws) -> None:
        for frame in self.steps.pop(0) if self.steps else []:
            await ws.send(json.dumps(frame))

    async def on_session(self, ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "session", "token": "S1"}))
        await self._next(ws)

    async def on_frame(self, ws, frame: dict) -> None:
        if frame["type"] in _RESPONSES:
            self.answers.append(frame)
            await self._next(ws)
        elif frame["type"] == "cancel":
            await ws.send(json.dumps({"type": "cancelled"}))


def _run(fake_ws, fake_api, cfg_home, answers: list[str], interactive: bool = True) -> tuple[int, list[str]]:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    prompts: list[str] = []
    pending = iter(answers)

    def read_line(prompt: str) -> str:
        prompts.append(prompt)
        try:
            return next(pending)
        except StopIteration:
            raise EOFError from None

    code = Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"),
                interactive=interactive).run()
    return code, prompts


def test_a_new_user_finishes_the_whole_onboarding_in_the_terminal(
    fake_ws, fake_api, cfg_home, monkeypatch, capsys
) -> None:
    monkeypatch.setattr("coco.herdr.report", lambda _s: None)
    fake_api.handlers["/api/integrations/mcp/user"] = lambda _r: (200, _tools())
    user = _NewUser(fake_ws, fake_api, [
        [_choice("q_onboarding_depth", "quick", "standard")],
        [_choice("q_company_stage", "first_customers", "scaling_engine")],
        [_multi()],
        [_CRM],
        [_COMPLETE, _STRATEGY],
        [{"type": "container_session", "session_id": "C1"}, {"type": "token", "content": "Here is the plan."},
         {"type": "complete", "conversationId": "C1", "message": "Here is the plan."}],
    ])
    code, prompts = _run(fake_ws, fake_api, cfg_home, ["1", "2", "2,3", "1", "3", "1", "/quit"])
    assert code == Exit.OK
    assert user.answers == [
        {"type": "choice_response", "cardId": "onboarding:q_onboarding_depth", "questionId": "q_onboarding_depth",
         "choiceId": "quick"},
        {"type": "choice_response", "cardId": "onboarding:q_company_stage", "questionId": "q_company_stage",
         "choiceId": "scaling_engine"},
        _multi_answer(["inbound", "plg"], "inbound"),
        _crm_answer("skip"),
        {"type": "strategy_pick", "cardId": "onboarding:first_strategy_options", "optionId": "s1"},
    ]
    assert [f["type"] for f in fake_ws.conns[-1]["frames"]].count("chat") == 0  # no message was needed
    assert fake_ws.conns[-1]["frames"][0] == {"type": "session_ready", "prewarm": True}  # no newChat: the onboarding chat
    assert prompts[-1] == "> "  # the chat opens only after the onboarding
    shown = capsys.readouterr()
    text = shown.out + shown.err
    for number in range(1, 5):
        assert f"question {number}" in text
    assert "Onboarding complete" in text
    assert "Here is the plan." in shown.out


_SKIP = {"type": "strategy_pick", "cardId": "onboarding:first_strategy_options", "optionId": "__skip__"}
_PICK = {**_SKIP, "optionId": "s2"}
_PLAN = [{"type": "container_session", "session_id": "C1"}, {"type": "token", "content": "Here is the plan."},
         {"type": "complete", "conversationId": "C1", "message": "Here is the plan."}]


def _frames_sent(fake_ws) -> list[dict]:
    return [f for c in fake_ws.conns for f in c["frames"] if f["type"] != "session_ready"]


def test_enter_skips_the_first_strategy_card_and_the_chat_opens(fake_ws, fake_api, cfg_home, capsys) -> None:
    """COC-2451: the server keeps the skip and answers nothing, so no `complete` ends the turn."""
    user = _NewUser(fake_ws, fake_api, [[_COMPLETE, _STRATEGY], []])
    code, prompts = _run(fake_ws, fake_api, cfg_home, ["", "hello", "/quit"])
    assert code == Exit.OK
    assert user.answers == [_SKIP]
    assert prompts == ["pick: ", "> ", "> "]
    chat = _frames_sent(fake_ws)[-1]
    assert (chat["type"], chat["message"], chat.get("startNew")) == ("chat", "hello", True)
    assert len(fake_ws.conns) == 1  # the same connection
    shown = capsys.readouterr()
    assert "Enter skips this card" in shown.out
    assert "/strategies" in shown.out
    assert "paused" not in shown.out + shown.err


class _Options(_NewUser):
    """A user who finished the setup; the server answers `strategy_options_request` with these frames."""

    def __init__(self, fake_ws, fake_api, card: list[dict], after: list[dict] | None = None) -> None:
        super().__init__(fake_ws, fake_api, [[], after or []], status={"onboardingComplete": True})
        self.card, self.requests = card, 0

    async def on_frame(self, ws, frame: dict) -> None:
        if frame["type"] == "strategy_options_request":
            self.requests += 1
            for item in self.card:
                await ws.send(json.dumps(item))
        else:
            await super().on_frame(ws, frame)


def test_strategies_shows_the_card_again_and_a_pick_starts_a_turn(fake_ws, fake_api, cfg_home, capsys) -> None:
    user = _Options(fake_ws, fake_api, [_STRATEGY], _PLAN)
    code, _prompts = _run(fake_ws, fake_api, cfg_home, ["/strategies", "2", "/quit"])
    assert code == Exit.OK
    assert _frames_sent(fake_ws) == [{"type": "strategy_options_request"}, _PICK]
    shown = capsys.readouterr().out
    assert "Founder outbound" in shown and "Here is the plan." in shown
    assert "/coco?session=C1" in shown  # the chat of the plan
    assert user.requests == 1


def test_strategies_works_again_after_a_skip_and_the_next_message_starts_a_chat(
    fake_ws, fake_api, cfg_home
) -> None:
    user = _Options(fake_ws, fake_api, [_STRATEGY])
    code, prompts = _run(fake_ws, fake_api, cfg_home, ["/strategies", "", "/strategies", "", "hello", "/quit"])
    assert code == Exit.OK
    assert user.requests == 2 and user.answers == [_SKIP, _SKIP]
    assert prompts == ["> ", "pick: ", "> ", "pick: ", "> ", "> "]
    assert _frames_sent(fake_ws)[-1].get("startNew") is True


def test_strategies_says_why_there_is_no_card(fake_ws, fake_api, cfg_home, capsys) -> None:
    _Options(fake_ws, fake_api, [{
        "type": "error", "message": "Coco has no prepared strategy options for you yet.",
        "code": "strategy_options_unavailable", "hint": "Ask Coco in chat for strategy ideas.",
    }])
    code, prompts = _run(fake_ws, fake_api, cfg_home, ["/strategies", "/retry", "/quit"])
    assert code == Exit.OK and prompts == ["> ", "> ", "> "]
    shown = capsys.readouterr().err
    assert "Coco has no prepared strategy options for you yet." in shown
    assert "Ask Coco in chat for strategy ideas." in shown
    assert "There is no failed turn to retry" in shown  # the request is no turn


def test_ctrl_d_at_the_strategies_card_says_how_to_see_it_again(fake_ws, fake_api, cfg_home, capsys) -> None:
    user = _Options(fake_ws, fake_api, [_STRATEGY])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    answers = iter(["/strategies", "/quit"])

    def read_line(prompt: str) -> str:
        if prompt != "> ":
            raise EOFError
        return next(answers)

    repl = Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"), interactive=True)
    assert repl.run() == Exit.OK
    assert user.answers == []
    shown = capsys.readouterr().err
    assert "/strategies" in shown and "continue onboarding" not in shown


def test_strategies_needs_a_terminal(fake_ws, fake_api, cfg_home, capsys) -> None:
    user = _Options(fake_ws, fake_api, [_STRATEGY])
    _run(fake_ws, fake_api, cfg_home, ["/strategies", "/quit"], interactive=False)
    assert user.requests == 0
    assert "need an interactive terminal" in capsys.readouterr().out


def test_a_failed_turn_after_the_first_strategy_is_not_offered_for_retry(fake_ws, fake_api, cfg_home, capsys) -> None:
    failed = {"type": "error", "message": "boom", "retryable": True, "turnId": "T1", "conversationId": "C1"}
    user = _NewUser(fake_ws, fake_api, [[_COMPLETE, _STRATEGY], [failed]])
    _code, _p = _run(fake_ws, fake_api, cfg_home, ["1", "/retry", "/quit"])
    assert [f["type"] for f in fake_ws.conns[-1]["frames"]] == ["session_ready", "strategy_pick"]
    assert len(user.answers) == 1
    assert "There is no failed turn to retry" in capsys.readouterr().err


def test_a_user_who_finished_the_onboarding_goes_straight_to_the_chat(fake_ws, fake_api, cfg_home) -> None:
    user = _NewUser(fake_ws, fake_api, [], status={"onboardingComplete": True})
    _code, prompts = _run(fake_ws, fake_api, cfg_home, ["/quit"])
    assert prompts == ["> "]
    assert user.answers == []


def test_ctrl_c_pauses_the_onboarding_and_says_how_to_go_on(fake_ws, fake_api, cfg_home, capsys) -> None:
    _NewUser(fake_ws, fake_api, [[_choice("q_onboarding_depth", "quick", "standard")]])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    answers = iter(["/quit"])

    def read_line(prompt: str) -> str:
        if prompt != "> ":
            raise KeyboardInterrupt
        return next(answers)

    Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"), interactive=True).run()
    shown = capsys.readouterr()
    assert "continue onboarding" in shown.out + shown.err


# --- /company-setup: CompanySetup.tsx -----------------------------------------------------------


def _scrape(_r) -> tuple[int, tuple[bytes, ...], dict]:
    lines = [
        {"step": "lookup", "label": "Looking up Acme", "tool": "Web"},
        {"step": "done", "profile": {"company": "Acme", "oneLiner": "", "stage": "seed", "hq": "Berlin",
                                     "size": "10", "icpGuess": "founders", "signals": ["hiring"],
                                     "scrapeStatus": "ok"}},
    ]
    body = b"".join(json.dumps(line).encode() + b"\n" for line in lines)
    return 200, (body,), {"Content-Type": "application/x-ndjson", "Content-Length": len(body)}


@pytest.mark.parametrize("site", ["localhost", "10.1.2.3", "http://192.168.0.1", "ftp://acme.com", "127.1",
                                  "acme com", "[fd00::1]"])
def test_the_company_website_must_be_public(site) -> None:
    from coco import onboarding

    assert onboarding.public_website(site) is False


@pytest.mark.parametrize("site", ["", "acme.com", "https://acme.com/about", "8.8.8.8", "münchen.de"])
def test_a_public_or_blank_website_is_accepted(site) -> None:
    from coco import onboarding

    assert onboarding.public_website(site) is True


def test_an_admin_of_a_new_company_fills_in_the_company_form_first(fake_ws, fake_api, cfg_home, capsys) -> None:
    user = _NewUser(fake_ws, fake_api, [[_choice("q_onboarding_depth", "quick", "standard")], _HANDOFF],
                    status={"companyReviewed": False})
    fake_api.handlers["/api/users/u-1/onboarding/scrape"] = _scrape
    fake_api.handlers["/api/users/u-1/onboarding/review"] = lambda _r: (200, {"ok": True})
    answers = [
        "", "Acme",  # company name: required
        "localhost", "acme.com",  # website: public only
        "", "Book 10 calls",  # goal: required
        "y",  # the one-liner is empty: the review cannot be accepted yet
        "", "We build rockets", "", "", "", "",  # edit: Enter keeps a value
        "y",
        "1", "/quit",
    ]
    _code, _p = _run(fake_ws, fake_api, cfg_home, answers)
    calls = {r["path"]: r["body"] for r in fake_api.requests if "/onboarding/" in r["path"]}
    assert calls["/api/users/u-1/onboarding/scrape"] == {"company": "Acme", "url": "acme.com", "goal": "Book 10 calls"}
    assert calls["/api/users/u-1/onboarding/review"] == {
        "company": "Acme", "oneLiner": "We build rockets", "stage": "seed", "hq": "Berlin", "size": "10",
        "icpGuess": "founders", "signals": ["hiring"], "website": "acme.com", "goal": "Book 10 calls",
    }
    assert user.answers[0]["choiceId"] == "quick"
    shown = capsys.readouterr()
    assert "Add the company name and describe what the company does" in shown.out + shown.err
    assert "/members" in shown.out


def test_a_setup_card_that_cannot_be_shown_gives_the_link_and_the_prompt_back(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    _NewUser(fake_ws, fake_api, [[_multi(choices=[])]])
    _code, prompts = _run(fake_ws, fake_api, cfg_home, ["/quit"])
    assert prompts == ["> "]
    shown = capsys.readouterr()
    assert "open in web to answer" in shown.out and "continue onboarding" in shown.err
    assert [f["type"] for f in fake_ws.conns[-1]["frames"]] == ["session_ready", "cancel"]


def test_a_workspace_member_waits_for_the_admin(fake_ws, fake_api, cfg_home, capsys) -> None:
    _NewUser(fake_ws, fake_api, [], status={"workspaceSetupPending": True})
    _code, prompts = _run(fake_ws, fake_api, cfg_home, ["/quit"])
    assert prompts == ["> "]
    assert "being set up by its admin" in capsys.readouterr().out


def test_the_time_spent_in_the_company_form_is_not_part_of_the_startup_budget(
    fake_ws, fake_api, cfg_home, monkeypatch, capsys
) -> None:
    """COC-2283 review: a person who takes longer than the budget still gets the onboarding connection."""
    from coco import repl as repl_mod

    monkeypatch.setattr(repl_mod, "_STARTUP_BUDGET", 0.5)
    user = _NewUser(fake_ws, fake_api, [[_choice("q_onboarding_depth", "quick", "standard")], _HANDOFF],
                    status={"companyReviewed": False})
    fake_api.handlers["/api/users/u-1/onboarding/scrape"] = _scrape
    fake_api.handlers["/api/users/u-1/onboarding/review"] = lambda _r: (200, {"ok": True})
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    answers = iter(["Acme", "acme.com", "Book 10 calls", "y", "", "We build rockets", "", "", "", "", "y",
                    "1", "/quit"])
    slow = [True]

    def read_line(_prompt: str) -> str:
        if slow:
            slow.clear()
            time.sleep(1.0)  # the person thinks about the company name: longer than the budget
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None

    Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"), interactive=True).run()
    assert user.answers and user.answers[0]["choiceId"] == "quick"
    assert fake_ws.conns[0]["frames"][0] == {"type": "session_ready", "prewarm": True}  # the onboarding chat, no newChat
    assert "connection timed out" not in capsys.readouterr().err
