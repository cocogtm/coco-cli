"""COC-2383: the model of a chat, and a chat about one strategy, with the frame fields of the web app."""

from __future__ import annotations

import io
import json
import re

import pytest
from test_contract import _source
from test_files import _file
from test_mode import backend  # noqa: F401 - a fixture
from test_pty import one_origin  # noqa: F401 - a fixture

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

DEEP, OPUS, EU = "deepseek/deepseek-v4-pro", "anthropic/claude-opus-4.8", "melious:glm-5.2"
MINE, COMPANY = "openai:gpt-5.5", "codex:gpt-5.5"
LIVE = "1a2b3c4d-0000-4000-8000-000000000001"
OLD = "9d9d9d9d-0000-4000-8000-000000000005"
FOREIGN = "ffffffff-0000-4000-8000-000000000009"
JWT = "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl"
_LOCK = "Premium models unlock at 500 credits."  # premium_lock_reason
_NOT_ALLOWED = {  # _send_model_not_allowed in ws/proxy.py: no turnId, because no turn started
    "type": "error", "code": "model_not_allowed",
    "message": "Selected model is not allowed for this conversation.",
}


def _model(ident: str, label: str, turns, *badges: str, reason: str | None = None) -> dict:
    """ModelItem in routes/models.py."""
    return {
        "id": ident, "provider": "openrouter", "label": label, "tier": "standard", "badges": list(badges),
        "contextWindow": 1, "supportsToolCalling": True, "supportsStreaming": True,
        "locked": reason is not None, "lockReason": reason, "estTurnsRemaining": turns,
    }


class _Coco:
    """The fake server: what it offers, what it refuses, and the chat frames that it got."""

    def __init__(self, app, fake_ws, fake_api, backend, monkeypatch) -> None:  # noqa: F811
        self.app, self.monkeypatch, self.api = app, monkeypatch, fake_api
        self.models = [
            _model(OPUS, "Claude Opus 4.8", 9, reason=_LOCK),
            _model(DEEP, "DeepSeek V4 Pro", 120, "default"),
            _model(EU, "GLM 5.2", 1300, "eu"),
            _model(COMPANY, "gpt-5.5 · via company ChatGPT account", None, "company account"),
            _model(MINE, "gpt-5.5 · via your OpenAI account", None, "your account"),
        ]
        self.refusals: list[dict | None] = []  # the answer to each chat frame; None or no entry: it runs
        self.frames: list[dict] = []
        self._run = backend.on_chat
        fake_ws.on_chat = self.on_chat
        fake_api.handlers["/api/models"] = lambda _req: (200, {"models": self.models})
        self.rows = [
            {"id": LIVE, "name": "Warm leads", "status": "monitored", "archived_at": None},
            {"id": OLD, "name": "Shelf", "status": "monitored", "archived_at": "2026-12-01T00:00:00+00:00"},
        ]
        fake_api.handlers["/api/strategies"] = lambda _req: (200, self.rows)
        for row in self.rows:
            fake_api.handlers[f"/api/strategies/{row['id']}"] = lambda _req, row=row: (200, row)
        fake_api.handlers[f"/api/strategies/{FOREIGN}"] = lambda _req: (  # as for an unknown id
            404, {"detail": "Strategy not found"}
        )

    async def on_chat(self, ws, frame: dict) -> None:
        self.frames.append(frame)
        answer = self.refusals.pop(0) if self.refusals else None
        if answer is None:
            await self._run(ws, frame)
        else:
            await ws.send(json.dumps(answer))

    def run(self, *lines, options=(), tty: bool = True) -> int:
        """The real command line; a callable between the lines runs at the prompt."""
        steps = iter(lines)

        def read_line(_prompt: str = "") -> str:
            for step in steps:
                if not callable(step):
                    return step
                step()
            raise EOFError

        stdin = io.StringIO()
        stdin.isatty = lambda: tty  # type: ignore[method-assign]
        self.monkeypatch.setattr("sys.stdin", stdin)
        self.monkeypatch.setattr("coco.repl._line_editor", lambda: None)
        self.monkeypatch.setattr("builtins.input", read_line)
        self.monkeypatch.setattr("coco.repl._piped_line", read_line)  # stdin that is not a terminal
        # main() ends the process when a prompt thread still lives; here that process is pytest
        self.monkeypatch.setattr("os._exit", lambda _code: None)
        return main(["--app", self.app, *options])

    def sent(self, *keys: str) -> list[tuple]:
        return [tuple(f.get(key) for key in ("message", *keys)) for f in self.frames]


@pytest.fixture
def coco(one_origin, fake_ws, fake_api, backend, monkeypatch):  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    return _Coco(one_origin, fake_ws, fake_api, backend, monkeypatch)


def _start(text: str) -> str:
    return next(line for line in text.splitlines() if "mode: " in line)


# --- the exact frames --------------------------------------------------------------------


def test_without_a_choice_the_frame_is_as_before(coco) -> None:
    coco.run("one", "two")
    assert coco.frames == [
        {"type": "chat", "message": "one", "startNew": True},
        {"type": "chat", "message": "two", "conversationId": "N1"},
    ]
    assert not any(r["path"].startswith(("/api/models", "/api/strategies")) for r in coco.api.requests)


@pytest.mark.parametrize("tty", [True, False], ids=["terminal", "piped"])
def test_both_options_go_with_each_message(coco, tty) -> None:
    assert coco.run("one", "two", options=["--model", DEEP, "--strategy", LIVE], tty=tty) == Exit.OK
    both = {"type": "chat", "model": DEEP, "strategyId": LIVE}
    assert coco.frames == [
        {**both, "message": "one", "startNew": True},
        {**both, "message": "two", "conversationId": "N1"},
    ]
    contract = re.search(r"export interface ChatMessage \{(.*?)\n\}", _source(), re.DOTALL)[1]
    assert {*coco.frames[0], *coco.frames[1]} <= set(re.findall(r"^  (\w+)\??:", contract, re.MULTILINE))


# --- /model ------------------------------------------------------------------------------


def test_the_list_has_the_groups_names_and_order_of_the_web_app(coco, capsys) -> None:
    coco.run(f"/model {EU}", lambda: capsys.readouterr(), "/model")
    lines = capsys.readouterr().out.splitlines()
    first = lines.index("Your accounts")
    assert lines[first:first + 7] == [  # groupModelsForPicker in ModelPicker.tsx
        "Your accounts",
        f"  gpt-5.5 · via your OpenAI account ({MINE}) [your account] - Runway unavailable",
        f"  gpt-5.5 · via company ChatGPT account ({COMPANY}) [company account] - Runway unavailable",
        "Coco models",
        f"* GLM 5.2 ({EU}) [EU] - About 1,300 turns left",
        f"  DeepSeek V4 Pro ({DEEP}) [default] - About 120 turns left",
        f"  Claude Opus 4.8 ({OPUS}) - locked: {_LOCK}",
    ]
    assert coco.frames == []


def test_without_own_accounts_there_are_no_groups(coco, capsys) -> None:
    coco.models = [row for row in coco.models if row["id"] in (DEEP, OPUS)]
    coco.run("/model")
    shown = capsys.readouterr().out
    assert "Your accounts" not in shown and "Coco models" not in shown
    assert not re.search(r"^\* ", shown, re.MULTILINE)
    assert "No model is chosen" in shown


@pytest.mark.parametrize("name", [DEEP, DEEP.upper(), "deepseek v4 pro", "DeepSeek  V4 PRO"])
def test_a_model_is_set_by_its_id_or_its_name(coco, capsys, name) -> None:
    coco.run("one", f"/model {name}", "two")
    assert coco.sent("model") == [("one", None), ("two", DEEP)]
    assert "model: DeepSeek V4 Pro" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["gpt-9", "deepseek"])
def test_an_unknown_model_lists_the_choices_and_changes_nothing(coco, capsys, name) -> None:
    coco.run(f"/model {DEEP}", f"/model {name}", "one")
    shown = capsys.readouterr().err
    assert f"no model has the name or the id '{name}'" in shown
    assert f"* DeepSeek V4 Pro ({DEEP})" in shown and f"({OPUS})" in shown
    assert coco.sent("model") == [("one", DEEP)]


def test_the_same_model_again_keeps_the_old_one_behind_it(coco) -> None:
    coco.refusals = [_NOT_ALLOWED]
    fewer = lambda: coco.models[2].update(estTurnsRemaining=1)
    coco.run(f"/model {DEEP}", f"/model {EU}", fewer, f"/model {EU}", "one", "two")
    assert coco.sent("model") == [("one", EU), ("two", DEEP)]


@pytest.mark.parametrize("word", ["default", "Default"])
def test_default_removes_the_choice(coco, capsys, word) -> None:
    coco.run(f"/model {DEEP}", "one", f"/model {word}", "two", "/model")
    assert coco.sent("model") == [("one", DEEP), ("two", None)]
    shown = capsys.readouterr()
    assert shown.out.count("No model is chosen: Coco uses the model saved with this chat, or your default.") == 2
    assert shown.err == ""


def test_default_stays_after_a_refused_model(coco, capsys) -> None:
    coco.refusals = [None, _NOT_ALLOWED]
    coco.run(f"/model {DEEP}", "one", "/model default", f"/model {EU}", "two", "three")
    assert coco.sent("model") == [("one", DEEP), ("two", EU), ("three", None)]


def test_a_locked_model_is_not_set(coco, capsys) -> None:
    coco.run(f"/model {DEEP}", "/model claude opus 4.8", "one")
    shown = capsys.readouterr().err
    assert _LOCK in shown and "The model stays: DeepSeek V4 Pro" in shown
    assert coco.sent("model") == [("one", DEEP)]


def test_a_name_of_two_models_needs_the_id(coco, capsys) -> None:
    coco.models = [_model(DEEP, "Same", 1), _model(EU, "Same", 2)]
    coco.run("/model same", "one")
    shown = capsys.readouterr().err
    assert DEEP in shown and EU in shown
    assert coco.sent("model") == [("one", None)]


@pytest.mark.parametrize("answer", [(500, {}), (200, {}), (200, {"models": "x"}), (200, [])])
def test_a_failed_list_changes_nothing(coco, capsys, answer) -> None:
    broken = lambda: coco.api.handlers.update({"/api/models": lambda _req: answer})
    coco.run(f"/model {DEEP}", broken, f"/model {EU}", "/model", "one")
    assert capsys.readouterr().err.count("could not load the models: ") == 2
    assert coco.sent("model") == [("one", DEEP)]


def test_the_text_of_the_server_is_cleaned(coco, capsys) -> None:
    coco.models = [
        _model(DEEP, f"Deep\x1b[31m\nSeek {JWT}", 1, "bad\x1bge"),
        _model(OPUS, "Opus", 1, reason=f"no\x1b[2J {JWT}"), None, {"id": 7}, {"label": "no id"},
    ]
    coco.run("/model", f"/model {OPUS}", f"/model {DEEP}")
    shown = capsys.readouterr()
    assert "\x1b" not in shown.out + shown.err and JWT not in shown.out + shown.err
    assert "Deep[31m Seek ***" in shown.out


# --- --model at the start ----------------------------------------------------------------


def test_the_start_line_names_the_model_and_the_strategy(coco, capsys) -> None:
    coco.run(options=["--model", "glm 5.2", "--strategy", "1A2B"])
    line = _start(capsys.readouterr().out)
    assert line.endswith("| model: GLM 5.2 | strategy: 'Warm leads' | type /help")


@pytest.mark.parametrize("name,text", [("gpt-9", "no model has the name or the id"), (OPUS, _LOCK)])
def test_a_script_does_not_go_on_with_another_model(coco, capsys, name, text) -> None:
    assert coco.run("one", options=["--model", name], tty=False) == Exit.BACKEND
    shown = capsys.readouterr()
    assert text in shown.err and shown.out == ""
    assert coco.frames == []


def test_a_person_can_choose_again_after_a_wrong_start_model(coco, capsys) -> None:
    assert coco.run(f"/model {DEEP}", "one", options=["--model", "gpt-9"]) == Exit.OK
    assert "no model has the name or the id 'gpt-9'" in capsys.readouterr().err
    assert coco.sent("model") == [("one", DEEP)]


# --- the server refuses the model at the turn -------------------------------------------


@pytest.mark.parametrize("code", [
    "model_not_allowed", "model_unavailable", "byok_credential_missing", "byok_credential_suppressed",
])
def test_a_refused_model_goes_back_and_nothing_is_sent_again(coco, capsys, code) -> None:
    coco.refusals = [None, {**_NOT_ALLOWED, "code": code}]
    coco.run(f"/model {DEEP}", "one", f"/model {EU}", "two", "three")
    assert coco.sent("model") == [("one", DEEP), ("two", EU), ("three", DEEP)]
    shown = capsys.readouterr().err
    assert f"error: Selected model is not allowed for this conversation. ({code})" in shown
    assert shown.count("Your message was not sent.") == 1
    assert "The model is DeepSeek V4 Pro again." in shown


def test_a_refused_first_message_keeps_the_new_chat_and_the_files(coco, capsys) -> None:
    coco.refusals = [_NOT_ALLOWED]
    coco.api.handlers["/api/files"] = lambda _req: (200, {"files": [_file("F1", "a.csv")]})
    coco.run("/attach --library", "1", f"/model {DEEP}", "one", "two", options=["--strategy", LIVE])
    first, second = coco.frames
    assert first["model"] == DEEP and "model" not in second
    assert second["startNew"] is True and second["strategyId"] == LIVE
    assert first["attachments"] and second["attachments"] == first["attachments"]
    assert "No model is chosen" in capsys.readouterr().err


def test_a_refusal_without_a_choice_names_the_way_out(coco, capsys) -> None:
    coco.refusals = [_NOT_ALLOWED]
    coco.run("one")
    shown = capsys.readouterr().err
    assert "Your message was not sent." in shown and "/model" in shown
    assert "again." not in shown.split("not sent.", 1)[1].splitlines()[1]


def test_a_check_that_failed_for_now_keeps_the_choice(coco, capsys) -> None:
    coco.refusals = [{
        "type": "error", "code": "model_selection_unavailable",
        "message": "Unable to validate the chat model. Please try again.",
    }]
    coco.run(f"/model {DEEP}", "one", "two")
    assert coco.sent("model") == [("one", DEEP), ("two", DEEP)]
    assert "Your message was not sent." in capsys.readouterr().err


def test_an_error_of_a_turn_that_ran_is_not_a_refusal(coco, capsys) -> None:
    coco.refusals = [{**_NOT_ALLOWED, "turnId": "T1"}]
    coco.run(f"/model {DEEP}", "one", "two")
    assert coco.sent("model") == [("one", DEEP), ("two", DEEP)]
    assert "not sent" not in capsys.readouterr().err


def test_a_script_ends_when_its_model_is_refused(coco, capsys) -> None:
    coco.refusals = [_NOT_ALLOWED]
    assert coco.run("one", "two", options=["--model", DEEP], tty=False) == Exit.BACKEND
    assert coco.sent("model") == [("one", DEEP)]
    assert "Your message was not sent." in capsys.readouterr().err


# --- --strategy --------------------------------------------------------------------------


@pytest.mark.parametrize("tty", [True, False], ids=["terminal", "piped"])
@pytest.mark.parametrize("ref,text", [
    ("zzzz", "no strategy matches 'zzzz'"), ("1a", "too short"), ("", "too short"),
    (FOREIGN, "Strategy not found"), (OLD, "'Shelf' is archived"), ("9d9d", "'Shelf' is archived"),
])
def test_a_wrong_strategy_is_never_a_normal_chat(coco, capsys, ref, text, tty) -> None:
    assert coco.run("one", options=["--strategy", ref], tty=tty) == Exit.BACKEND
    shown = capsys.readouterr()
    assert text in shown.err and "No chat was started." in shown.err
    assert coco.frames == []


def test_a_script_gets_the_strategy_line_on_stderr(coco, capsys) -> None:
    coco.run("one", options=["--strategy", "1a2b"], tty=False)
    shown = capsys.readouterr()
    assert "strategy: 'Warm leads'" in _start(shown.err)
    assert "Warm leads" not in shown.out


def test_the_name_of_the_strategy_is_cleaned(coco, capsys) -> None:
    coco.rows[0]["name"] = f"Warm\x1b[31m\n{JWT}"
    coco.run("/new", options=["--strategy", LIVE])
    shown = capsys.readouterr().out
    assert "\x1b" not in shown and JWT not in shown
    assert "strategy: 'Warm[31m ***'" in _start(shown)


def test_an_open_chat_can_be_about_a_strategy(coco) -> None:
    coco.run("one", options=["--conversation", "A", "--strategy", LIVE, "--model", DEEP])
    assert coco.frames == [
        {"type": "chat", "message": "one", "conversationId": "A", "strategyId": LIVE, "model": DEEP}
    ]


# --- /new, /open and a lost chat ---------------------------------------------------------


def test_new_keeps_the_model_and_drops_the_strategy(coco, capsys) -> None:
    coco.run("one", "/new", "two", "/new", options=["--model", DEEP, "--strategy", LIVE])
    assert coco.frames[1] == {"type": "chat", "message": "two", "model": DEEP, "startNew": True}
    lines = [x for x in capsys.readouterr().out.splitlines() if x.startswith("new conversation")]
    assert lines == [
        "new conversation (the model stays: DeepSeek V4 Pro; not about the strategy 'Warm leads' any more)",
        "new conversation (the model stays: DeepSeek V4 Pro)",
    ]


def test_open_drops_both_as_the_web_app(coco, capsys) -> None:
    """loadConversation clears the model: the server then takes the one that it saved for the chat."""
    coco.run("one", "/open A", "two", options=["--model", DEEP, "--strategy", LIVE])
    assert coco.frames[1] == {"type": "chat", "message": "two", "conversationId": "A"}
    shown = capsys.readouterr().out
    assert "This chat uses its own saved model, not DeepSeek V4 Pro." in shown
    assert "It is not about the strategy 'Warm leads'." in shown


def test_open_of_an_unknown_chat_keeps_both(coco) -> None:
    coco.run("/open nope", "one", options=["--model", DEEP, "--strategy", LIVE])
    assert coco.sent("model", "strategyId") == [("one", DEEP, LIVE)]


def test_a_lost_chat_keeps_both_for_the_same_message(coco, capsys) -> None:
    coco.refusals = [None, {"type": "error", "message": "session_not_found"}]
    coco.run("one", "two", "two", options=["--model", DEEP, "--strategy", LIVE])
    assert coco.frames[2] == {
        "type": "chat", "message": "two", "model": DEEP, "strategyId": LIVE, "startNew": True,
    }
    assert "It stays about the strategy 'Warm leads'." in capsys.readouterr().err


# --- /retry and a new connection ---------------------------------------------------------


def test_retry_uses_the_model_and_the_strategy_of_the_first_try(coco, capsys) -> None:
    failed = {"type": "error", "message": "down", "code": "provider_5xx", "retryable": True, "turnId": "T1"}
    coco.refusals = [failed]
    coco.run("one", f"/model {EU}", "/retry", "two", options=["--model", DEEP, "--strategy", LIVE])
    first, again, later = coco.frames
    assert again == {**first, "retryTurnId": "T1"}
    assert (first["model"], first["strategyId"]) == (DEEP, LIVE)
    assert (later["model"], later["strategyId"]) == (EU, LIVE)
    assert f"The retry uses the model of the first try: {DEEP}." in capsys.readouterr().out


def test_a_refused_retry_does_not_undo_a_newer_choice(coco, capsys) -> None:
    failed = {"type": "error", "message": "down", "code": "provider_5xx", "retryable": True, "turnId": "T1"}
    coco.refusals = [failed, _NOT_ALLOWED]
    coco.run("one", f"/model {EU}", "/retry", "two", options=["--model", DEEP])
    assert coco.sent("model")[2] == ("two", EU)
    assert "The next message uses GLM 5.2." in capsys.readouterr().err


def test_a_new_connection_keeps_both(coco, fake_ws) -> None:
    both = ["--model", DEEP, "--strategy", LIVE]
    coco.run(
        "one", lambda: fake_ws.close_all(4401, "Token expired"), "two",
        lambda: fake_ws.close_all(), "three", options=both,
    )
    assert coco.sent("model", "strategyId") == [(text, DEEP, LIVE) for text in ("one", "two", "three")]
    assert len(fake_ws.conns) >= 3


def test_an_interrupted_first_turn_keeps_both_for_the_next_message(coco, fake_ws) -> None:
    answer = fake_ws.on_chat

    async def drop(ws, frame: dict) -> None:
        fake_ws.on_chat = answer
        coco.frames.append(frame)
        await ws.close()

    fake_ws.on_chat = drop
    coco.run("one", "one", options=["--model", DEEP, "--strategy", LIVE])
    assert len(coco.frames) == 2 and coco.frames[0] == coco.frames[1]
