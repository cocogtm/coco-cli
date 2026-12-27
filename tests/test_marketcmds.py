"""COC-2388: skills and the marketplace (routes/skills.py, routes/versions.py, routes/marketplace.py)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from test_shares import LIMIT, NEW, Copies

from coco.config import Exit
from coco.creds import save

LISTING = "aaaa1111-0000-4000-8000-0000000000bb"
SHOW = f"/api/marketplace/listings/{LISTING}"
NAME = "marketing.outbound-sequence"
SKILL = f"/api/skills/{NAME}"


@pytest.fixture
def market(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    server = Copies(fake_api, SHOW + "/install", capsys, monkeypatch)
    card = {
        "id": LISTING, "assetKind": "skill", "origin": "manual", "title": "Cold mail", "summary": "Writes mails",
        "category": "sales", "tags": ["mail", "b2b"], "authorDisplay": "Ada", "installCount": 12,
        "listedAt": "2026-12-01T00:00:00+00:00", "official": True,
    }
    server.listing = {**card, "description": "Line one", "dependencies": [
        {"provider_name": "Gmail", "tool_name": None, "integration_path": None, "status": "x", "cta": "soon", "reason": None}]}
    server.page = {"items": [card, {**card, "id": NEW, "installCount": 1, "official": False}], "nextCursor": None, "total": 2}
    server.skill = {
        "id": "K1", "name": NAME, "content": "# Outbound\nWrite to {{x}}.", "rendered_ok": True, "is_system": False,
        "can_personalize": True, "can_restore_playbook": True, "orphaned_fills": [],
        "unresolved": [{"marker": "sender", "kind": "knob", "reason": "missing"}],
        "personalization": {
            "fields": [{"name": "tone", "value": "short", "default": "formal", "required": False},
                       {"name": "sender", "value": None, "default": None, "required": True},
                       {"name": "length", "value": None, "default": "100 words", "required": False}],
            "custom_text": [{"id": "intro", "value": None, "default_prose": "Hello there"}],
            "from_profile": [{"field": "company", "value": "Joinco"}, {"field": "icp", "value": None}],
        },
    }
    server.versions = [
        {"version": 3, "change_type": "edit", "author": "user", "created_at": "2026-12-02T10:00:00+00:00",
         "captured_at": "2026-12-02T10:00:00+00:00", "snapshot": {"content": "c"}},
        {"version": 2, "change_type": "create", "author": "agent", "created_at": "2026-12-01T10:00:00+00:00",
         "captured_at": None, "snapshot": {}},
    ]

    def fill(req: dict) -> tuple[int, dict]:
        kind, name = req["body"]["target"].split(":")
        own = server.skill["personalization"]
        rows, key = (own["fields"], "name") if kind == "knob" else (own["custom_text"], "id")
        changed = [{**r, "value": req["body"]["value"]} if r[key] == name else r for r in rows]
        return 200, {**server.skill, "personalization": {**own, "fields" if kind == "knob" else "custom_text": changed}}

    fake_api.handlers.update({
        SHOW: lambda _req: (200, server.listing),
        "/api/marketplace/discovery": lambda _req: (200, server.page),
        SKILL: lambda _req: (200, server.skill),
        SKILL + "/fills": fill,
        SKILL + "/versions": lambda _req: (200, {"target": {"type": "skill", "name": NAME}, "versions": server.versions}),
        SKILL + "/versions/2/restore": lambda _req: (200, {
            "success": True, "target": {"type": "skill", "name": NAME}, "restored_version": 2, "orphaned_fills": ["knob:a"]}),
    })
    return server


# --- skills --------------------------------------------------------------------------------


def test_skill_show_prints_the_text_and_the_values(market) -> None:
    code, out, err = market.run("skills", "show", NAME)
    assert (code, err) == (Exit.OK, "")
    assert out.startswith(f"{NAME} - a skill of your workspace\n# Outbound\nWrite to {{{{x}}}}.\n")
    for line in ("tone: short", "sender: (not set; this skill needs it)", "length: 100 words (default)",
                 "intro: Hello there (default)", "company: Joinco", "icp: (not set)"):
        assert f"  {line}\n" in out
    assert json.loads(market.run("skills", "show", NAME, "--json")[1]) == market.skill


def test_a_skill_name_stays_one_part_of_the_path(market) -> None:
    assert market.run("skills", "show", "a/../b?c")[0] == Exit.BACKEND
    assert market.api.requests[-1]["path"] == "/api/skills/a%2F..%2Fb%3Fc"
    before = len(market.api.requests)
    assert market.run("skills", "show", "..")[0] == Exit.BACKEND
    assert [r for r in market.api.requests[before:] if not r["path"].startswith("/api/auth/")] == []


def test_skill_versions(market) -> None:
    code, out, _err = market.run("skills", "versions", NAME)
    assert code == Exit.OK and out.splitlines() == [
        "v3\tedit\tuser\t2026-12-02 10:00 UTC", "v2\tcreate\tagent\t2026-12-01 10:00 UTC"]
    assert json.loads(market.run("skills", "versions", NAME, "--json")[1])["versions"] == market.versions


def test_a_skill_without_versions_is_not_an_error_but_a_wrong_name_is(market) -> None:
    market.api.handlers[SKILL + "/versions"] = lambda _req: (404, {"detail": "Skill versions not found"})
    code, out, _err = market.run("skills", "versions", NAME)
    assert code == Exit.OK and "no saved versions" in out
    assert json.loads(market.run("skills", "versions", NAME, "--json")[1])["versions"] == []
    market.api.handlers[SKILL + "/versions"] = lambda _req: (404, {"detail": f"Skill '{NAME}' not found."})
    assert market.run("skills", "versions", NAME)[0] == Exit.BACKEND


def test_restore_asks_and_says_what_is_kept(market) -> None:
    code, out, err = market.run("skills", "restore", NAME, "v2")
    assert code == Exit.OK and f"put version 2 of '{NAME}' back?" in err
    assert out == f"restored version 2 of '{NAME}'\nyour values are kept; this version does not use 1 of them\n"
    assert market.sent() == [("POST", SKILL + "/versions/2/restore", None)]


def test_restore_refuses_before_the_question(market) -> None:
    code, _out, err = market.run("skills", "restore", NAME, "9")
    assert code == Exit.BACKEND and "has no version 9" in err
    market.skill["can_restore_playbook"] = False
    code, _out, err = market.run("skills", "restore", NAME, "2")
    assert code == Exit.BACKEND and "only your own skills" in err and "[y/N]" not in err
    assert market.sent() == []


@pytest.mark.parametrize(
    ("field", "target", "before"),
    [("tone", "knob:tone", "  before: short\n"), ("TONE", "knob:tone", "  before: short\n"),
     ("knob:tone", "knob:tone", "  before: short\n"), ("intro", "region:intro", "")],
)
def test_set_sends_the_target_and_shows_the_old_value(market, field, target, before) -> None:
    code, out, err = market.run("skills", "set", NAME, field, "very short")
    name = target.split(":")[1]
    assert (code, out, err) == (Exit.OK, f"saved for '{NAME}'\n  {name}: very short\n{before}", "")
    assert market.sent() == [("PUT", SKILL + "/fills", {"target": target, "value": "very short"})]


@pytest.mark.parametrize(("field", "value", "text"), [
    ("nope", "x", "has no field 'nope'; its fields: tone, sender, length, intro"),
    ("company", "x", "has no field 'company'"), ("tone", "  ", "the value is empty")])
def test_set_refuses_a_wrong_field_or_an_empty_value(market, field, value, text) -> None:
    code, _out, err = market.run("skills", "set", NAME, field, value)
    assert code == Exit.BACKEND and text in err and market.sent() == []


def test_set_with_one_name_for_two_fields_asks_for_the_target(market) -> None:
    market.skill["personalization"]["custom_text"][0]["id"] = "tone"
    code, _out, err = market.run("skills", "set", NAME, "tone", "x")
    assert code == Exit.BACKEND and "knob:tone, region:tone" in err and market.sent() == []


def test_set_does_not_claim_a_value_that_is_not_there(market) -> None:
    market.api.handlers[SKILL + "/fills"] = lambda _req: (200, market.skill)
    code, out, err = market.run("skills", "set", NAME, "tone", "new")
    assert (code, out) == (Exit.BACKEND, "") and "did not save" in err


# --- marketplace ---------------------------------------------------------------------------


def test_search_sends_the_filters(market) -> None:
    code, out, err = market.run(
        "marketplace", "search", "cold mail", "--kind", "skill", "--tag", "b2b", "--official", "--limit", "5")
    assert (code, err) == (Exit.OK, "")
    assert [line.split("\t") for line in out.splitlines()] == [
        [LISTING, "skill", "12 installs", "Ada", "Cold mail (official)"], [NEW, "skill", "1 install", "Ada", "Cold mail"]]
    asked = parse_qs(urlsplit(market.api.requests[-1]["path"]).query)
    assert asked == {"q": ["cold mail"], "kind": ["skill"], "tag": ["b2b"], "official": ["true"], "limit": ["5"],
                     "sort": ["installs"]}


def test_search_says_how_to_get_the_next_page(market) -> None:
    market.page.update(nextCursor="CURSOR", total=40)
    assert "2 of 40 listings shown" in (err := market.run("marketplace", "search")[2]) and "--cursor CURSOR" in err
    assert json.loads(market.run("marketplace", "search", "--json", "--cursor", "CURSOR")[1]) == market.page
    assert "cursor=CURSOR" in market.api.requests[-1]["path"]
    market.page = {"items": [], "nextCursor": None, "total": 0}
    assert market.run("marketplace", "search", "zzz")[1] == "no listing matches\n"


def test_show_has_the_tools(market) -> None:
    code, out, _err = market.run("marketplace", "show", LISTING)
    assert code == Exit.OK
    for text in ("SKILL  Cold mail", "by: Ada", "used: 12 installs", "tags: mail, b2b", "description: Line one",
                 "needs: Gmail - not available yet"):
        assert text in out
    assert json.loads(market.run("marketplace", "show", LISTING, "--json")[1]) == market.listing


def test_install_shows_the_listing_and_asks(market) -> None:
    code, out, err = market.run("marketplace", "install", LISTING)
    assert code == Exit.OK and "SKILL  Cold mail" in out and "install 'Cold mail' in your workspace? [y/N]" in err
    assert f"copied to your workspace: {market.api.url}/strategies/{NEW}" in out
    assert [r[:2] for r in market.sent()] == [("POST", SHOW + "/install")]


def test_install_twice_makes_one_copy(market) -> None:
    market.run("marketplace", "install", LISTING)
    code, out, err = market.run("marketplace", "install", LISTING)
    assert code == Exit.OK and "You have this copy already" in out and "Nothing was copied" in err
    assert len(market.made) == 1
    market.run("marketplace", "install", LISTING, "--again")
    assert len(market.made) == 2


def test_a_retry_after_a_lost_answer_makes_no_second_copy(market) -> None:
    real, lost = market.api.handlers[SHOW + "/install"], [True]

    def answer(req: dict) -> tuple[int, dict]:
        result = real(req)
        return (504, {}) if lost and lost.pop() else result

    market.api.handlers[SHOW + "/install"] = answer
    code, _out, err = market.run("marketplace", "install", LISTING)
    assert code == Exit.BACKEND and "The copy may exist" in err
    assert "You have this copy already" in market.run("marketplace", "install", LISTING)[1]
    assert len(market.made) == 1


@pytest.mark.parametrize("argv", [("marketplace", "install", LISTING), ("skills", "restore", NAME, "2")])
@pytest.mark.parametrize(("typed", "terminal", "code"), [("n\n", True, 0), ("\n", True, 0), ("", False, 1)])
def test_without_a_yes_nothing_is_sent(market, argv, typed, terminal, code) -> None:
    assert market.run(*argv, typed=typed, terminal=terminal)[0] == code
    assert market.sent() == []


def test_a_script_installs_with_yes(market) -> None:
    code, out, err = market.run("marketplace", "install", LISTING, "--yes", "--json", typed="", terminal=False)
    assert code == Exit.OK and json.loads(out)["new_asset_id"] == NEW and "SKILL  Cold mail" in err


def test_a_plan_limit_and_a_removed_listing_are_clear(market) -> None:
    market.api.handlers[SHOW + "/install"] = lambda _req: (403, {"detail": LIMIT})
    code, _out, err = market.run("marketplace", "install", LISTING)
    assert code == Exit.BACKEND and "your plan does not include this" in err and "/account?tab=billing" in err
    for path in (SHOW + "/install", SHOW):
        market.api.handlers[path] = lambda _req: (404, {"detail": "listing_not_found"})
        assert "not on the marketplace" in market.run("marketplace", "install", LISTING)[2]


@pytest.mark.parametrize("argv", [("show", "abc"), ("install", "../x"), ("search", "--limit", "0")])
def test_a_wrong_argument_is_a_usage_error(market, argv) -> None:
    assert market.run("marketplace", *argv)[0] == Exit.USAGE
    assert market.api.requests == []
