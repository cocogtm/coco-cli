"""COC-2355: belief and meta reviews are answered in the terminal, over the REST routes of the web app."""

from __future__ import annotations

import json
import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from test_line_editing import _CTRL_C, _ENTER, _Terminal
from test_pty import one_origin  # noqa: F401 - a fixture

from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import save
from coco.repl import Repl

_BELIEF = {
    "id": "B1", "cardId": "B1", "proposalType": "belief_update", "beliefKey": "persona:founder",
    "statement": "Founders answer on Tuesday.",
    "currentValue": {"beliefId": "L1", "priorAlpha": "3", "priorBeta": "1"},
    "proposedValue": {"statement": "Founders answer on Tuesday.", "alpha": "8", "beta": "2"},
    "pendingEvidence": [{"source_type": "email_reply", "weight": "1"}],
    "context": {}, "rationale": "Five replies came on a Tuesday.", "proposedBy": "system",
}
_META = {
    "id": "M1", "cardId": "M1", "scope": "user", "proposalType": "guardrail_update",
    "knobKey": "l2.epsilon", "currentValue": {"value": 0.1}, "proposedValue": {"value": 0.2, "unit": "x"},
    "rationale": "More tests help.", "expectedEffect": {"lift": 0.05}, "metadata": {},
}


class _Backend:
    """The rules of routes/beliefs.py and routes/meta.py: one owner, the first answer wins."""

    def __init__(self, fake_api) -> None:
        self.api = fake_api
        self.open = {"beliefs": [_BELIEF], "meta": [_META]}
        self.done: dict[str, str] = {}
        for kind in self.open:
            fake_api.handlers[f"/api/{kind}/pending"] = lambda _req, kind=kind: (
                200, {"proposals": [p for p in self.open[kind] if p["id"] not in self.done]}
            )
        for kind, pid in (("beliefs", "B1"), ("meta", "M1")):
            fake_api.handlers[f"/api/{kind}/{pid}/resolve"] = self.resolve

    def resolve(self, req: dict) -> tuple[int, dict]:
        _, _, kind, pid, _ = req["path"].split("/")
        first = pid not in self.done
        no = req["body"]["resolution"] == "reject"
        yes = "confirmed" if kind == "beliefs" else "applied"
        status = self.done.setdefault(pid, "rejected" if no else yes)
        body = {"proposalId": pid, "status": status, "applied": first and (kind == "beliefs" or not no)}
        return 200, body if kind == "beliefs" else {**body, "idempotent": not first, "applySkipped": None}

    def answers(self) -> list[tuple[str, dict]]:
        return [
            (r["path"], r["body"]) for r in self.api.requests
            if r["method"] == "POST" and r["path"].endswith("/resolve")
        ]


@pytest.fixture
def backend(fake_ws, fake_api, cfg_home):
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    return _Backend(fake_api)


@pytest.fixture
def chat(backend, fake_ws, fake_api):
    """Run the REPL over typed lines; a callable between them runs at the prompt."""

    def run(*steps, interactive=True) -> list[str]:
        pending = iter([*steps, "/quit"])
        prompts: list[str] = []

        def read_line(prompt: str) -> str:
            prompts.append(prompt)
            step = next(pending)
            while callable(step):
                step()
                step = next(pending)
            if isinstance(step, BaseException):
                raise step
            return step

        repl = Repl(
            fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"),
            interactive=interactive,
        )
        assert repl.run() == Exit.OK
        return prompts

    return run


def test_review_shows_and_saves_both_types(chat, backend, capsys) -> None:
    """The main path: what, from where, the present value; then one answer for each review."""
    chat("/review", "c", "r")
    shown = capsys.readouterr().out
    for text in (
        "Founders answer on Tuesday.", "Five replies came on a Tuesday.", "email reply (1)", "75%", "80%",
        "l2.epsilon", "0.1", "0.2", "More tests help.", "lift: 0.05",
        "Confirmed.", "Declined. Nothing changed.",
    ):
        assert text in shown
    assert backend.answers() == [
        ("/api/beliefs/B1/resolve", {"resolution": "confirm"}),
        ("/api/meta/M1/resolve", {"resolution": "reject"}),
    ]


# --- the same rules for both types -------------------------------------------------------

_KINDS = {
    "belief": ("beliefs", "B1", _BELIEF, "c", "confirm", "Confirmed."),
    "meta": ("meta", "M1", _META, "a", "approve", "Applied."),
}


@pytest.fixture(params=_KINDS)
def one(request, backend):
    """Only one review waits: (its path, its proposal, the yes key, the yes word, the yes line)."""
    kind, pid, proposal, key, word, line = _KINDS[request.param]
    backend.open = {"beliefs": [], "meta": [], kind: [proposal]}
    return SimpleNamespace(
        kind=kind, id=pid, path=f"/api/{kind}/{pid}/resolve", proposal=proposal, yes=key, word=word, line=line
    )


def _asked(prompts: list[str]) -> list[str]:
    return [p for p in prompts if p != "> "]


def test_yes_is_saved_once(chat, backend, one, capsys) -> None:
    chat("/review", one.yes, "/review")
    shown = capsys.readouterr().out
    assert backend.answers() == [(one.path, {"resolution": one.word})]
    assert one.line in shown and "No reviews wait for your answer." in shown


def test_no_is_saved_once(chat, backend, one, capsys) -> None:
    chat("/review", "r", "/review")
    assert backend.answers() == [(one.path, {"resolution": "reject"})]
    assert "Nothing changed." in capsys.readouterr().out


def test_a_changed_value_is_sent_only_with_a_yes(chat, backend, one, capsys) -> None:
    text, value = ("Only in May.", {"statement": "Only in May."})
    if one.kind == "meta":
        text, value = "0.25", {"value": 0.25, "unit": "x"}  # the other keys stay, as in the web app
    seen: list[list] = []
    chat("/review", "e", text, lambda: seen.append(backend.answers()), one.yes)
    assert seen == [[]]  # the change alone answers nothing
    assert backend.answers() == [(one.path, {"resolution": one.word, "editedValue": value})]
    assert f"(yours): {text}" in capsys.readouterr().out


def test_a_reject_after_a_change_sends_no_value(chat, backend, one) -> None:
    chat("/review", "e", "7", "r")
    assert backend.answers() == [(one.path, {"resolution": "reject"})]


def test_an_empty_or_equal_change_keeps_the_value(chat, backend, one) -> None:
    same = "0.2" if one.kind == "meta" else _BELIEF["statement"]
    chat("/review", "e", "", "e", same, one.yes)
    assert backend.answers() == [(one.path, {"resolution": one.word})]


def test_skip_sends_nothing_and_keeps_the_review(chat, backend, one, capsys) -> None:
    prompts = chat("/review", "s", "/review", "s")
    assert backend.answers() == []
    assert len(_asked(prompts)) == 2
    assert "1 still open (/review)" in capsys.readouterr().out


@pytest.mark.parametrize(("pid", "status"), [("B1", "rejected"), ("M1", "applied")])
def test_answered_elsewhere_says_so_and_goes_on(chat, backend, capsys, pid, status) -> None:
    other = lambda: backend.done.update({pid: status})  # the web app is faster
    prompts = chat("/review", other, "y", "y")
    shown = capsys.readouterr().out
    assert f"Already answered: {status}. Your answer changed nothing." in shown
    assert len(_asked(prompts)) == 2 and "still open" not in shown


def test_a_review_that_is_gone_is_not_an_error(chat, fake_api, backend, one, capsys) -> None:
    fake_api.handlers[one.path] = lambda _req: (404, {"detail": "proposal not found"})
    chat("/review", one.yes)
    shown = capsys.readouterr()
    assert "No longer open" in shown.out and "still open" not in shown.out
    assert one.line not in shown.out


@pytest.mark.parametrize(
    ("status", "body"), [(500, {"detail": "boom"}), (200, []), (200, {"proposalId": "x"})]
)
def test_a_failed_save_does_not_count_as_answered(
    chat, fake_api, backend, one, capsys, status, body
) -> None:
    works = fake_api.handlers[one.path]
    fake_api.handlers[one.path] = lambda _req: (status, body)
    chat("/review", one.yes, lambda: fake_api.handlers.update({one.path: works}), "/review", one.yes)
    shown = capsys.readouterr()
    assert "not saved: " in shown.err
    assert "1 still open (/review)" in shown.out
    assert shown.out.count(one.line) == 1
    assert len(backend.answers()) == 2  # one for each yes of the user, none by the CLI itself


@pytest.mark.parametrize("body", [{"detail": "User has no access"}, {}])
def test_no_rights_says_so_and_goes_on(chat, fake_api, backend, capsys, body) -> None:
    fake_api.handlers["/api/beliefs/B1/resolve"] = lambda _req: (403, body)
    fake_api.handlers["/api/meta/M1/resolve"] = lambda _req: (403, body)
    chat("/review", "c", "a")
    shown = capsys.readouterr()
    assert shown.err.count("not saved: you may not answer this review") == 2
    assert "2 still open (/review)" in shown.out
    assert "Confirmed." not in shown.out and "Applied." not in shown.out


def test_without_a_terminal_there_is_only_the_link(chat, backend, fake_api, one, capsys) -> None:
    prompts = chat("/review", interactive=False)
    assert "open in web: " in capsys.readouterr().out
    assert _asked(prompts) == [] and backend.answers() == []
    assert not [r for r in fake_api.requests if r["path"].startswith(("/api/beliefs", "/api/meta"))]


@pytest.mark.parametrize("answer", ["", "  ", "x", "yes please", "c only in May", "\n"])
def test_only_a_plain_answer_counts(chat, backend, one, answer) -> None:
    prompts = chat("/review", answer, "s")
    assert backend.answers() == []
    assert len(_asked(prompts)) == 2


@pytest.mark.parametrize("stop", ["q", EOFError(), "/quit", "/new", "/review"])
def test_stop_ends_the_list_and_answers_nothing(chat, backend, stop, capsys) -> None:
    prompts = chat("/review", stop, "hello")
    assert backend.answers() == []
    assert len(_asked(prompts)) == 1  # the second review is not asked
    assert "Reviews stopped. /review shows the open ones." in capsys.readouterr().out


def test_a_command_is_never_the_new_value(chat, backend, one) -> None:
    chat("/review", "e", "/quit")
    assert backend.answers() == []


# --- what is special in one type ---------------------------------------------------------


def test_a_value_out_of_bounds_is_asked_again(chat, backend, fake_api, capsys) -> None:
    works = fake_api.handlers["/api/meta/M1/resolve"]
    fake_api.handlers["/api/meta/M1/resolve"] = lambda req: (
        (422, {"detail": "Meta proposal is out of bounds"})
        if (req["body"].get("editedValue") or {}).get("value") == 9 else works(req)
    )
    backend.open["beliefs"] = []
    chat("/review", "e", "many", "9", "a", "e", "0.3", "a")
    shown = capsys.readouterr()
    assert "type a number" in shown.out
    assert "not saved: " in shown.err and "Meta proposal is out of bounds" in shown.err
    assert [body["editedValue"]["value"] for _path, body in backend.answers()] == [9, 0.3]
    assert shown.out.count("Applied.") == 1


def test_an_autonomy_level_has_no_edit(chat, backend, capsys) -> None:
    """The web field adds a `value` that the server ignores for this type: a yes would apply the old level."""
    level = {**_META, "knobKey": "autonomy.level", "strategyType": "outbound",
             "currentValue": {"autonomy_level": 1}, "proposedValue": {"autonomy_level": 2}}
    backend.open = {"beliefs": [], "meta": [level]}
    prompts = chat("/review", "e", "a")
    assert not any("[e]dit" in p for p in prompts)
    assert backend.answers() == [("/api/meta/M1/resolve", {"resolution": "approve"})]
    assert "outbound: autonomy.level" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("status", "skipped", "out", "err"),
    [
        ("applied", "superseded", "Approved, but not applied (superseded).", ""),
        ("proposed", "unknown_knob", "1 still open", "the server did not accept it (unknown_knob)"),
    ],
)
def test_http_200_is_not_always_applied(
    chat, backend, fake_api, capsys, status, skipped, out, err
) -> None:
    backend.open["beliefs"] = []
    fake_api.handlers["/api/meta/M1/resolve"] = lambda _req: (200, {
        "proposalId": "M1", "status": status, "applied": False, "idempotent": False, "applySkipped": skipped,
    })
    chat("/review", "a")
    shown = capsys.readouterr()
    assert out in shown.out and err in shown.err
    assert "\nApplied." not in shown.out


def test_a_new_belief_has_no_present_value(chat, backend, capsys) -> None:
    backend.open = {"beliefs": [{**_BELIEF, "proposalType": "belief_new", "currentValue": None}], "meta": []}
    chat("/review", "s")
    assert "present confidence: none, this belief is new" in capsys.readouterr().out


# --- long and unsafe text ----------------------------------------------------------------


def test_a_long_value_is_cut_and_v_shows_it(chat, backend, capsys) -> None:
    long = "a" * 900 + "THE-END"
    backend.open = {"beliefs": [{**_BELIEF, "statement": long}], "meta": []}
    seen: list[str] = []
    prompts = chat("/review", lambda: seen.append(capsys.readouterr().out), "v", "s")
    assert "cut here, hidden characters: 207" in seen[0] and "THE-END" not in seen[0]
    assert "[v]iew full text" in _asked(prompts)[0]
    assert "THE-END" in capsys.readouterr().out
    assert backend.answers() == []


def test_more_evidence_is_counted_and_v_shows_it(chat, backend, capsys) -> None:
    sources = [{"source_type": f"src{n}"} for n in range(5)]
    backend.open = {"beliefs": [{**_BELIEF, "pendingEvidence": sources}], "meta": []}
    seen: list[str] = []
    chat("/review", lambda: seen.append(capsys.readouterr().out), "v", "s")
    assert "src2, and 2 more" in seen[0]
    assert "src4" in capsys.readouterr().out


def test_server_text_is_cleaned_and_redacted(chat, backend, capsys) -> None:
    bad = "hi\x1b[31m coco_cli_SECRET password=hunter2"
    belief = {**_BELIEF, "statement": bad, "rationale": bad, "pendingEvidence": [{"source_type": bad}]}
    meta = {**_META, "rationale": bad, "currentValue": {"token": "abc123"}, "expectedEffect": {bad: bad}}
    backend.open = {"beliefs": [belief], "meta": [meta]}
    chat("/review", "s", "s")
    shown = capsys.readouterr()
    for secret in ("\x1b", "SECRET", "hunter2", "abc123"):
        assert secret not in shown.out + shown.err


# --- the line at the start ---------------------------------------------------------------


def _told(text: str) -> list[str]:
    return [line for line in text.splitlines() if "for your answer (/review)" in line]


def _until(check) -> None:
    deadline = time.monotonic() + 10
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _looked(fake_api, times: int = 1):
    """A step at the prompt: wait until the CLI has its answer about both types."""
    def step() -> None:
        _until(lambda: sum("/api/meta/pending" in r["path"] for r in fake_api.requests) >= times)
        time.sleep(0.1)
    return step


def test_the_start_says_how_many_reviews_wait(chat, fake_api, capsys) -> None:
    chat(_looked(fake_api), "hello")
    assert _told(capsys.readouterr().out) == ["2 reviews wait for your answer (/review)"]


def test_one_review_and_a_new_chat(chat, one, fake_api, capsys) -> None:
    chat(_looked(fake_api), "/new", _looked(fake_api, 2), "hello")
    assert _told(capsys.readouterr().out) == ["1 review waits for your answer (/review)"] * 2


@pytest.mark.parametrize("answer", [(200, {"proposals": []}), (500, {}), (200, {}), (401, {})])
def test_none_or_a_failed_lookup_says_nothing(chat, backend, fake_api, capsys, answer) -> None:
    if answer == (200, {"proposals": []}):
        backend.open["beliefs"] = []
    fake_api.handlers["/api/meta/pending"] = lambda _req: answer
    chat(_looked(fake_api), "hello")
    shown = capsys.readouterr()
    assert _told(shown.out) == [] and "could not load" not in shown.err


def test_a_slow_lookup_delays_neither_the_prompt_nor_the_first_answer(
    chat, backend, fake_api, capsys
) -> None:
    free = threading.Event()

    def slow(_req: dict) -> tuple[int, dict]:
        free.wait(10)
        return 200, {"proposals": []}

    fake_api.handlers["/api/beliefs/pending"] = slow
    seen: list[str] = []
    chat("hello", lambda: seen.append(capsys.readouterr().out), free.set, "/mode")
    assert "hi there" in seen[0] and _told(seen[0]) == []


def test_review_loads_what_it_can(chat, backend, fake_api, capsys) -> None:
    fake_api.handlers["/api/meta/pending"] = lambda _req: (500, {})
    chat("/review", "c")
    shown = capsys.readouterr()
    assert "could not load the meta proposals: " in shown.err
    assert "Confirmed." in shown.out


# --- a review that arrives in a turn -----------------------------------------------------


def _frame(one, **extra) -> dict:
    kind = "belief_review" if one.kind == "beliefs" else "meta_review"
    return {"type": kind, "cardId": one.id, "proposalId": one.id, "proposal": one.proposal, **extra}


@pytest.fixture
def sends(fake_ws):
    """The server sends these frames in each turn, before its answer."""
    frames: list[dict] = []

    async def on_chat(ws, _frame: dict) -> None:
        for frame in frames:
            await ws.send(json.dumps(frame))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "the answer"}))

    fake_ws.on_chat = on_chat
    return frames


@pytest.mark.parametrize("extra", [{}, {"conversationId": "C1"}])
def test_a_review_in_a_turn_is_asked_after_the_answer(
    chat, backend, fake_ws, sends, one, capsys, extra
) -> None:
    backend.open[one.kind] = []  # it is new: the start did not count it
    sends += [_frame(one, **extra)] * 2
    seen: list[str] = []
    prompts = chat(
        _looked(backend.api), "hello", lambda: seen.append(capsys.readouterr().out), one.yes, "again"
    )
    assert "the answer" in seen[0]
    assert len(_asked(prompts)) == 1  # sent four times, asked once
    assert backend.answers() == [(one.path, {"resolution": one.word})]
    assert not [f for f in fake_ws.conns[-1]["frames"] if f["type"] not in ("chat", "session_ready")]


def test_a_review_in_a_turn_can_wait(chat, backend, sends, one, capsys) -> None:
    waiting, backend.open[one.kind] = backend.open[one.kind], []
    sends.append(_frame(one))
    later = lambda: backend.open.update({one.kind: waiting})
    prompts = chat(_looked(backend.api), "hello", "s", "again", later, "/review", one.yes)
    assert len(_asked(prompts)) == 2
    assert backend.answers() == [(one.path, {"resolution": one.word})]


def test_a_review_from_a_cancelled_turn_is_not_asked_again_after_review(
    chat, backend, fake_ws, one
) -> None:
    """It waits for the end of the next turn; `/review` in between answers it, and nothing is sent twice."""
    waiting, backend.open[one.kind] = backend.open[one.kind], []
    card = {"type": "approval_needed", "taskId": "T1", "toolName": "x", "payload": {"type": "api_call"}}

    async def on_chat(ws, frame: dict) -> None:
        first = frame["message"] == "one"
        done = {"type": "complete", "conversationId": "C1", "message": "ok"}
        for item in [_frame(one), card] if first else [done]:
            await ws.send(json.dumps(item))

    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))

    fake_ws.on_chat, fake_ws.on_cancel = on_chat, on_cancel
    back = lambda: backend.open.update({one.kind: waiting})
    prompts = chat(_looked(backend.api), "one", "/quit", back, "/review", one.yes, "two")
    assert len(_asked(prompts)) == 2  # the approval card and one review
    assert backend.answers() == [(one.path, {"resolution": one.word})]


def test_a_counted_review_does_not_interrupt(chat, backend, sends, one, capsys) -> None:
    """The server sends every open review again at each connect; the start has told about them."""
    sends.append(_frame(one))
    assert _asked(chat(_looked(backend.api), "hello", "again")) == []


def test_a_review_in_a_turn_without_a_terminal_is_a_link(chat, backend, sends, one, capsys) -> None:
    sends += [_frame(one), _frame(one, conversationId="C1")]
    assert _asked(chat("hello", interactive=False)) == []
    shown = capsys.readouterr().out
    assert "review in the web app: " in shown and "open in web to answer: " in shown
    assert backend.answers() == []


def test_a_dead_login_while_saving_ends_at_auth(backend, one, fake_ws, fake_api, capsys) -> None:
    def dead(_req: dict) -> tuple[int, dict]:
        fake_api.handlers["/api/auth/cli/refresh"] = lambda _r: (401, {"error": "invalid_grant"})
        return 401, {}

    fake_api.handlers[one.path] = dead
    lines = iter(["/review", one.yes])
    repl = Repl(
        fake_ws.url, read_line=lambda _p: next(lines), access=AccessToken(fake_api.url, "coco_cli_RT"),
        interactive=True,
    )
    assert repl.run() == Exit.AUTH
    shown = capsys.readouterr()
    assert "Run `coco login`" in shown.err and one.line not in shown.out


# --- on a real terminal ------------------------------------------------------------------


@pytest.fixture
def term(backend, fake_ws, fake_api, one_origin, cfg_home):  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _Terminal(one_origin)
    try:
        session.wait_for(b"> ")
        yield session
    finally:
        try:
            os.kill(session.pid, signal.SIGKILL)
            os.waitpid(session.pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        os.close(session.fd)


def test_the_line_comes_above_the_open_prompt(term) -> None:
    term.type("hel")
    term.wait_for(b"2 reviews wait for your answer (/review)")
    term.send("lo")


def test_text_from_before_the_question_never_answers_it(term, backend, fake_api) -> None:
    ready = threading.Event()
    works = fake_api.handlers["/api/beliefs/pending"]
    term.wait_for(b"reviews wait")

    def slow(req: dict) -> tuple[int, dict]:
        ready.wait(10)
        return works(req)

    fake_api.handlers["/api/beliefs/pending"] = slow
    term.type("/review", _ENTER)
    term.settle()
    term.type("y", _ENTER, "y", _ENTER, "y")
    ready.set()
    term.wait_for(b"[c]onfirm")
    term.settle()
    start = len(term.output)
    term.type(_ENTER)  # an empty line is no answer either
    term.wait_after(start, b"[c]onfirm")
    assert backend.answers() == []


def test_ctrl_c_at_a_review_answers_nothing_and_keeps_the_session(term, backend) -> None:
    term.type("/review", _ENTER)
    term.wait_for(b"[c]onfirm")
    term.type("y", _CTRL_C)
    term.wait_for(b"Reviews stopped.")
    term.send("hello")
    assert backend.answers() == []


def test_ctrl_c_while_saving_does_not_send_again(term, backend, fake_api) -> None:
    free, works = threading.Event(), fake_api.handlers["/api/beliefs/B1/resolve"]

    def slow(req: dict) -> tuple[int, dict]:
        free.wait(10)
        return works(req)

    fake_api.handlers["/api/beliefs/B1/resolve"] = slow
    term.type("/review", _ENTER)
    term.wait_for(b"[c]onfirm")
    term.type("c", _ENTER)
    _until(backend.answers)
    term.type(_CTRL_C)
    term.wait_for(b"Reviews stopped.")
    free.set()
    term.send("hello")
    assert b"Confirmed." not in term.output
    start = len(term.output)
    term.type("/review", _ENTER)
    term.wait_after(start, b"[a]pprove")  # only the other one is left
    assert len(backend.answers()) == 1
