"""scrape_confirm and run_approval_needed are answered in the terminal (COC-2352)."""

from __future__ import annotations

import pytest

_PROFILE = {
    "company": "Acme", "oneLiner": "Rockets", "stage": "seed", "hq": "Berlin",
    "size": "10", "icpGuess": "space", "signals": ["hiring", "funding"],
}
_SCRAPE = {"type": "scrape_confirm", "cardId": "S1", "profile": _PROFILE}
_DIGEST = "d" * 64
_GRANT = {
    "id": "G1", "summary": "Enrich 50 leads", "planDigest": _DIGEST, "maxCalls": 5,
    "maxItems": 50, "maxCredits": "12", "expiresAt": "2026-12-11T00:00:00+00:00",
    "actions": [{"provider": "apollo", "tool": "enrich"}],
}
_RUN = {"type": "run_approval_needed", "taskId": "T1", "conversationId": "C1",
        "grantId": "G1", "grant": _GRANT}


@pytest.fixture(autouse=True)
def _proposed(fake_api) -> None:
    """The card shows the grant that the server lists, never the one in the frame."""
    fake_api.handlers["/api/run-grants"] = lambda _r: (200, {"active": None, "proposed": [_GRANT]})


def _grant_calls(fake_api):
    return [(r["method"], r["path"], r["body"]) for r in fake_api.requests
            if r["path"].startswith("/api/run-grants")]


def test_scrape_confirm_accept_sends_unchanged_profile(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_SCRAPE], ["y"])
    assert frames[-1] == {"type": "scrape_review", "cardId": "S1", "profile": _PROFILE}
    assert "Rockets" in capsys.readouterr().out


def test_scrape_confirm_edit_changes_only_typed_fields(drive) -> None:
    answers = ["e", "", "New pitch", "", "", "", "", "ai, saas ,"]
    _c, frames, _p, _s = drive([_SCRAPE], answers)
    assert frames[-1]["profile"] == {**_PROFILE, "oneLiner": "New pitch", "signals": ["ai", "saas"]}


def test_scrape_confirm_without_tty_sends_nothing_and_links(drive, capsys) -> None:
    _c, frames, prompts, _s = drive([_SCRAPE], [], replies=0, interactive=False)
    assert [f for f in frames if f.get("type") == "scrape_review"] == []
    assert not any("accept as is" in p for p in prompts)
    assert "open in web" in capsys.readouterr().out


def test_run_approval_approve_posts_only_plan_digest(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/run-grants/G1/approve"] = lambda _r: (200, {"grant": _GRANT})
    _c, frames, _p, _s = drive([_RUN], ["a"], replies=0)
    assert _grant_calls(fake_api)[1] == ("POST", "/api/run-grants/G1/approve", {"planDigest": _DIGEST})
    assert [f for f in frames if f.get("type") not in ("chat",)] == []  # no WS frame
    shown = capsys.readouterr().out
    assert "Enrich 50 leads" in shown and "apollo.enrich" in shown


def test_run_approval_deny_posts_without_body(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/run-grants/G1/deny"] = lambda _r: (200, {"grant": _GRANT})
    drive([_RUN], ["d"], replies=0)
    assert _grant_calls(fake_api)[1:] == [("POST", "/api/run-grants/G1/deny", None)]
    assert "run denied" in capsys.readouterr().out


def test_run_approval_without_grant_reads_the_proposed_list(drive, fake_api) -> None:
    fake_api.handlers["/api/run-grants"] = lambda _r: (200, {"active": None, "proposed": [_GRANT]})
    fake_api.handlers["/api/run-grants/G1/approve"] = lambda _r: (200, {"grant": _GRANT})
    drive([{"type": "run_approval_needed", "conversationId": "C1", "grantId": "G1"}], ["a"], replies=0)
    calls = _grant_calls(fake_api)
    assert calls[0][:2] == ("GET", "/api/run-grants?conversationId=C1")
    assert calls[1] == ("POST", "/api/run-grants/G1/approve", {"planDigest": _DIGEST})


def test_run_approval_server_error_prints_detail_and_keeps_going(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/run-grants/G1/approve"] = lambda _r: (409, {"detail": "another_run_active"})
    code, _f, _p, _s = drive([_RUN], ["a"], replies=0)
    captured = capsys.readouterr()
    assert code == 0
    assert "another_run_active" in captured.err and "run approved" not in captured.out


def test_run_approval_without_tty_does_not_touch_the_grant(drive, fake_api, capsys) -> None:
    drive([_RUN], [], replies=0, interactive=False)
    assert _grant_calls(fake_api) == []
    assert "open in web" in capsys.readouterr().out


def test_stop_run_stops_the_active_grant(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/run-grants"] = lambda _r: (200, {"active": _GRANT, "proposed": []})
    fake_api.handlers["/api/run-grants/G1/stop"] = lambda _r: (200, {"grant": _GRANT})
    drive([], ["/stop-run"], replies=0)
    assert _grant_calls(fake_api)[-1] == ("POST", "/api/run-grants/G1/stop", None)


def test_stop_run_without_active_run_says_so(drive, fake_api, capsys) -> None:
    fake_api.handlers["/api/run-grants"] = lambda _r: (200, {"active": None, "proposed": []})
    drive([], ["/stop-run"], replies=0)
    assert "No active run." in capsys.readouterr().out
    assert [c for c in _grant_calls(fake_api) if c[0] == "POST"] == []


def _list(fake_api, proposed) -> None:
    fake_api.handlers["/api/run-grants"] = lambda _r: (200, {"active": None, "proposed": proposed})
    fake_api.handlers["/api/run-grants/G1/approve"] = lambda _r: (200, {"grant": _GRANT})


def test_run_approval_without_grant_id_uses_the_single_proposed_grant(drive, fake_api) -> None:
    _list(fake_api, [_GRANT])
    drive([{"type": "run_approval_needed", "conversationId": "C1"}], ["a"], replies=0)
    calls = _grant_calls(fake_api)
    assert calls[0][:2] == ("GET", "/api/run-grants?conversationId=C1")
    assert calls[1] == ("POST", "/api/run-grants/G1/approve", {"planDigest": _DIGEST})


def test_run_approval_without_grant_id_uses_the_repl_conversation(drive, fake_api) -> None:
    _list(fake_api, [_GRANT])
    drive([{"type": "run_approval_needed"}], ["a"], replies=0)
    assert _grant_calls(fake_api)[0][:2] == ("GET", "/api/run-grants?conversationId=C1")


def test_run_approval_ambiguous_or_empty_proposals_link_to_web(drive, fake_api, capsys) -> None:
    _list(fake_api, [_GRANT, {**_GRANT, "id": "G2"}])
    drive([{"type": "run_approval_needed", "conversationId": "C1"}], [], replies=0)
    assert [c for c in _grant_calls(fake_api) if c[0] == "POST"] == []
    assert "open in web" in capsys.readouterr().out


def test_card_text_drops_terminal_escapes_and_unchanged_values_round_trip(drive, fake_api, capsys) -> None:
    evil = "Ac\x1b[2Jme"
    profile = {**_PROFILE, "company": evil}
    _c, frames, prompts, _s = drive([{**_SCRAPE, "profile": profile}], ["e"] + [""] * 7)
    assert frames[-1]["profile"]["company"] == evil  # sent as the server gave it
    assert not any("\x1b" in p for p in prompts)
    assert "\x1b" not in capsys.readouterr().out


def test_run_approval_detail_and_grant_text_drop_escapes(drive, fake_api, capsys) -> None:
    grant = {**_GRANT, "summary": "Go\x1b[31m", "maxCredits": "12\x07"}
    _list(fake_api, [grant])
    fake_api.handlers["/api/run-grants/G1/approve"] = lambda _r: (409, {"detail": "bad\x1b[2Jcode"})
    drive([{**_RUN, "grant": grant}], ["a"], replies=0)
    captured = capsys.readouterr()
    assert "\x1b" not in captured.out + captured.err and "\x07" not in captured.out
