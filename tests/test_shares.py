"""COC-2389: share links (routes/shares.py; pages/StrategyDetail.tsx, pages/ShareAccept.tsx)."""

from __future__ import annotations

import base64
import io
import json
import sys
import uuid

import pytest
from test_strategy_cmds import _Keyboard

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

S1 = "1a2b3c4d-0000-4000-8000-0000000000aa"
LIVE = "aaaa1111-0000-4000-8000-000000000001"
OLD = "bbbb2222-0000-4000-8000-000000000002"
ENDED = "cccc3333-0000-4000-8000-000000000003"
FULL = "dddd4444-0000-4000-8000-000000000004"
CODE = "Zx9_-" + "k" * 38
NEW = "eeee5555-0000-4000-8000-000000000005"
REDEEM = f"/api/shares/redeem/{CODE}"
PREVIEW = f"/api/shares/preview/{CODE}"
LIMIT = {"error": "entitlement_denied", "code": "entitlement_denied", "feature": "asset_share_create",
         "current_tier": "free", "required_tier": "pro", "upgrade": {"available": True}}


def jwt(user: str = "U1", tenant: str = "T1") -> str:
    part = base64.urlsafe_b64encode(json.dumps({"sub": user, "tenant_id": tenant}).encode()).decode().rstrip("=")
    return f"h.{part}.s"


def _share(ident: str, name: str = "Outbound", **fields) -> dict:
    """_share_response in routes/shares.py."""
    return {
        "id": ident, "asset_kind": "strategy", "asset_id": S1, "source_version": 3, "max_uses": 5, "expires_at": None,
        "revoked_at": None, "status": "active", "uses_count": 1, "clone_count": 1,
        "asset_summary": {"asset_kind": "strategy", "id": S1, "name": name, "type": "outbound", "owner_display": "Ada"},
        **fields,
    }


class Copies:
    """A server that keeps one copy per user, workspace and Idempotency-Key, as find_existing_install."""

    def __init__(self, api, path: str, capsys, monkeypatch) -> None:
        self.api, self.path, self.capsys, self.monkeypatch = api, path, capsys, monkeypatch
        self.made: dict[str, str] = {}
        self.result: dict = {}
        self.login()
        api.handlers[path] = self._copy

    def login(self, **who) -> None:
        self.api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": jwt(**who), "expiresIn": 900})

    def _copy(self, req: dict) -> tuple[int, dict]:
        key = str(uuid.UUID(req["headers"]["Idempotency-Key"]))
        existing = key in self.made
        new = self.made.setdefault(key, NEW if not self.made else str(uuid.uuid4()))
        return 200, {"new_asset_id": new, "deep_link": f"/strategies/{new}", "existing": existing, "renamed": [],
                     "would_stage_steps": [], "clone": {"source_user_id": "OWNER"}, **self.result}

    def keys(self) -> list[str]:
        return [r["headers"].get("Idempotency-Key") for r in self.api.requests if r["path"] == self.path]

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True) -> tuple[int, str, str]:
        self.monkeypatch.setattr("sys.stdin", _Keyboard(typed) if terminal else io.StringIO(typed))
        self.monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal, raising=False)
        try:
            code = main([*argv, "--app", self.api.url])
        except SystemExit as done:  # argparse
            code = done.code
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def sent(self) -> list[tuple]:
        return [(r["method"], r["path"], r["body"]) for r in self.api.requests
                if r["method"] != "GET" and not r["path"].startswith("/api/auth/")]


@pytest.fixture
def shares(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    server = Copies(fake_api, REDEEM, capsys, monkeypatch)
    server.rows = [
        _share(LIVE),
        _share(OLD, "Old one", status="revoked", revoked_at="2026-12-01T00:00:00+00:00"),
        _share(ENDED, "Past", expires_at="2026-01-31T23:59:59+00:00", max_uses=None),
        _share(FULL, "Full", uses_count=5, expires_at="2099-01-31T23:59:59+00:00"),
    ]
    server.preview = {
        "share": _share(LIVE), "asset_summary": _share(LIVE)["asset_summary"], "kind": "strategy", "clone_count": 1,
        "subtree_summary": {"count": 0, "children": []}, "owner_display": "Ada", "would_stage_steps": [{"step": 1}],
        "dependencies": [
            {"provider_name": "Gmail", "tool_name": None, "status": "resolved", "cta": "connected", "reason": None},
            {"provider_name": "HubSpot", "tool_name": None, "status": "missing", "cta": "connect", "reason": "no account"},
        ],
    }
    fake_api.handlers["/api/shares"] = lambda req: (
        (200, {"shares": server.rows}) if req["method"] == "GET"
        else (200, {"share": _share(NEW), "link": f"/s/{CODE}", "code": CODE, "audit_event_id": "A"})
    )
    fake_api.handlers[f"/api/strategies/{S1}"] = lambda _req: (
        200, {"id": S1, "name": "Outbound", "status": "pending_approval"})
    fake_api.handlers["/api/strategies"] = lambda _req: (200, [{"id": S1, "name": "Outbound", "status": "monitored"}])
    fake_api.handlers[f"/api/shares/{LIVE}"] = lambda _req: (200, {"ok": True, "share_id": LIVE})
    fake_api.handlers[PREVIEW] = lambda _req: (200, server.preview)
    return server


# --- list ----------------------------------------------------------------------------------


def test_list_says_which_links_still_work(shares) -> None:
    code, out, err = shares.run("shares", "list")
    assert (code, err) == (Exit.OK, "")
    assert [line.split("\t") for line in out.splitlines()] == [
        [LIVE, "active", "1 of 5 uses", "ends: no end time", "strategy", "Outbound"],
        [OLD, "revoked", "1 of 5 uses", "ends: no end time", "strategy", "Old one"],
        [ENDED, "ended", "1 of any number of uses", "ends: 2026-01-31 23:59 UTC", "strategy", "Past"],
        [FULL, "used up", "5 of 5 uses", "ends: 2099-01-31 23:59 UTC", "strategy", "Full"],
    ]


def test_list_json_and_an_empty_list(shares) -> None:
    assert json.loads(shares.run("shares", "list", "--json")[1]) == {"shares": shares.rows}
    shares.rows = []
    assert shares.run("shares", "list")[1] == "no share links in this workspace\n"
    assert shares.run("shares", "list", terminal=False)[1] == ""


# --- create --------------------------------------------------------------------------------


def test_create_asks_and_prints_only_the_link(shares) -> None:
    code, out, err = shares.run("shares", "create", "1a2b", "--uses", "2", "--expires", "2099-01-31")
    assert (code, out) == (Exit.OK, f"{shares.api.url}/s/{CODE}\n")
    assert "2 copies, until 2099-01-31 (UTC)" in err and "create a share link for 'Outbound'? [y/N]" in err
    assert shares.sent() == [("POST", "/api/shares", {
        "assetKind": "strategy", "assetId": S1, "maxUses": 2, "expiresAt": "2099-01-31T23:59:59.000Z"})]


def test_create_has_the_limits_of_the_web_dialog(shares) -> None:
    code, out, _err = shares.run("shares", "create", S1, "--yes", "--json", typed="", terminal=False)
    assert code == Exit.OK and json.loads(out)["link"].endswith(f"/s/{CODE}")
    body = shares.sent()[0][2]
    assert (body["maxUses"], body["expiresAt"]) == (5, None)


@pytest.mark.parametrize("option", [("--uses", "0"), ("--uses", "x"), ("--expires", "soon"), ("--expires", "2020-01-01")])
def test_create_refuses_a_wrong_limit_before_a_request(shares, option) -> None:
    assert shares.run("shares", "create", S1, *option)[0] == Exit.USAGE
    assert shares.api.requests == []


def test_a_plan_limit_is_clear(shares) -> None:
    shares.api.handlers["/api/shares"] = lambda _req: (403, {"detail": LIMIT})
    code, out, err = shares.run("shares", "create", S1)
    assert (code, out) == (Exit.BACKEND, "")
    assert "your plan does not include this" in err and f"{shares.api.url}/account?tab=billing" in err


def test_a_strategy_that_is_no_draft_names_the_way_out(shares) -> None:
    shares.api.handlers["/api/shares"] = lambda _req: (409, {"detail": "strategy asset is not shareable"})
    code, _out, err = shares.run("shares", "create", S1)
    assert code == Exit.BACKEND and "Only a draft with steps can be shared" in err and "duplicate" in err


# --- revoke --------------------------------------------------------------------------------


def test_revoke_names_the_link_and_asks(shares) -> None:
    code, out, err = shares.run("shares", "revoke", "aaaa")
    assert (code, out) == (Exit.OK, "revoked the share link for 'Outbound'\n")
    assert "revoke the share link for 'Outbound' (1 of 5 uses)?" in err
    assert shares.sent() == [("DELETE", f"/api/shares/{LIVE}", None)]


@pytest.mark.parametrize("argv", [("create", S1), ("revoke", LIVE), ("accept", CODE)])
@pytest.mark.parametrize(("typed", "terminal", "code"), [("n\n", True, 0), ("\n", True, 0), ("", False, 1)])
def test_without_a_yes_nothing_is_sent(shares, argv, typed, terminal, code) -> None:
    assert shares.run("shares", *argv, typed=typed, terminal=terminal)[0] == code
    assert shares.sent() == []


@pytest.mark.parametrize(("ref", "text"), [(OLD, "revoked already"), ("abc", "too short"), ("9999", "no share link")])
def test_revoke_refuses_before_the_question(shares, ref, text) -> None:
    code, _out, err = shares.run("shares", "revoke", ref)
    assert code == Exit.BACKEND and text in err and "[y/N]" not in err
    assert shares.sent() == []


# --- accept --------------------------------------------------------------------------------


@pytest.mark.parametrize("link", ["{app}/s/{code}", "{app}/s/{code}/?utm=x", "/s/{code}", "{code}", " {code} "])
def test_accept_shows_the_content_then_asks(shares, link) -> None:
    code, out, err = shares.run("shares", "accept", link.format(app=shares.api.url, code=CODE))
    assert code == Exit.OK and "copy 'Outbound' to your workspace? [y/N]" in err
    for text in ("SHARED STRATEGY  Outbound", "from: Ada", "Gmail - connected", "HubSpot - not connected yet (no account)",
                 "1 step waits for a connection or a review"):
        assert text in out
    assert f"copied to your workspace: {shares.api.url}/strategies/{NEW}" in out
    assert [r[:2] for r in shares.sent()] == [("POST", REDEEM)]


@pytest.mark.parametrize("link", [f"https://evil.example/s/{CODE}", f"//evil.example/s/{CODE}", "{app}/strategies/" + CODE,
                                  "{app}/s/", "../../x", "short", "http://[bad/s/x"])
def test_accept_opens_only_a_link_of_this_app(shares, link) -> None:
    code, _out, _err = shares.run("shares", "accept", link.format(app=shares.api.url))
    assert code == Exit.BACKEND
    assert [r for r in shares.api.requests if not r["path"].startswith("/api/auth/")] == []


def test_accept_twice_makes_one_copy(shares) -> None:
    assert shares.run("shares", "accept", CODE)[0] == Exit.OK
    code, out, err = shares.run("shares", "accept", CODE)
    assert code == Exit.OK and "You have this copy already" in out and "Nothing was copied" in err
    assert len(shares.made) == 1
    assert shares.run("shares", "accept", CODE, "--again")[0] == Exit.OK
    assert len(shares.made) == 2


@pytest.mark.parametrize("who", [{"user": "U2"}, {"tenant": "T2"}])
def test_another_user_or_workspace_gets_its_own_copy(shares, who) -> None:
    shares.run("shares", "accept", CODE)
    shares.login(**who)
    shares.run("shares", "accept", CODE)
    assert len(shares.made) == 2


def test_the_key_stays_the_same_after_a_401(shares) -> None:
    real, answers = shares.api.handlers[REDEEM], iter([(401, {})])
    shares.api.handlers[REDEEM] = lambda req: next(answers, None) or real(req)
    assert shares.run("shares", "accept", CODE)[0] == Exit.OK
    first, second = shares.keys()
    assert first == second


def test_an_unclear_answer_says_that_the_copy_may_exist(shares) -> None:
    shares.api.handlers[REDEEM] = lambda _req: (502, {})
    code, _out, err = shares.run("shares", "accept", CODE)
    assert code == Exit.BACKEND and "The copy may exist" in err and "it makes no second copy" in err
    assert "with --again once more" in shares.run("shares", "accept", CODE, "--again")[2]


@pytest.mark.parametrize("path", [PREVIEW, REDEEM])
def test_a_dead_link_gives_a_sentence_without_the_code(shares, path) -> None:
    shares.api.handlers[path] = lambda _req: (404, {"detail": "Share not found"})
    code, _out, err = shares.run("shares", "accept", CODE)
    assert code == Exit.BACKEND and "This link does not work" in err and CODE not in err


def test_accept_json_has_only_the_result_on_stdout(shares) -> None:
    shares.result = {"renamed": [{"from": "a", "to": "a (2)"}]}
    code, out, err = shares.run("shares", "accept", CODE, "--yes", "--json", typed="", terminal=False)
    data = json.loads(out)
    assert code == Exit.OK and data["new_asset_id"] == NEW and data["existing"] is False
    assert "clone" not in data and "SHARED STRATEGY  Outbound" in err
    assert "renamed: a is now a (2)" in shares.run("shares", "accept", CODE, "--again")[1]


def test_a_skill_shows_its_parts(shares) -> None:
    shares.preview.update(kind="skill", dependencies=[], would_stage_steps=[],
                          subtree_summary={"count": 1, "children": [{"name": "helper"}]})
    out = shares.run("shares", "accept", CODE)[1]
    assert "SHARED SKILL" in out and "also has: helper" in out and "nothing more to connect" in out
    assert "private draft for your review" in out
