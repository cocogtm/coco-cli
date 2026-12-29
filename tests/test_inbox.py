"""COC-2386: the notifications of the web app in the CLI, over the routes of routes/notifications.py."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

PATH = "/api/notifications"
RUN = "aaaa1111-0000-4000-8000-000000000001"
ALERT = "aaaa2222-0000-4000-8000-000000000002"
OLD = "bbbb3333-0000-4000-8000-000000000003"


def _item(ident: str, kind: str, title: str, hours: int, **fields) -> dict:
    created = (datetime.now(UTC) - timedelta(hours=hours, minutes=1)).isoformat()
    return {
        "id": ident, "kind": kind, "source": "x", "title": title, "ctx": None, "href": None, "cta": None,
        "severity": "info", "read": False, "archived": False, "createdAt": created, **fields,
    }


class _Inbox:
    """The rules of the service: a filter by kind and archive, newest first, and a limit."""

    def __init__(self, api, capsys) -> None:
        self.api, self.capsys = api, capsys
        self.items = [
            _item(RUN, "completion", "Warm leads finished", 2, ctx="12 leads", href="/strategies/s1"),
            _item(ALERT, "alert", "Credits are low", 5, read=True, href="//evil.example"),
            _item(OLD, "approval", "Approve the draft", 50, archived=True),
        ]
        api.handlers[PATH] = self._list
        for item in self.items:
            for action in ("read", "archive"):
                api.handlers[f"{PATH}/{item['id']}/{action}"] = lambda _r, i=item, a=action: self._change(i, a)
        api.handlers[f"{PATH}/read-all"] = lambda _req: (200, {"updated": 1})

    def _list(self, req: dict) -> tuple[int, dict]:
        query = parse_qs(urlsplit(req["path"]).query)
        archived = query.get("archived") == ["true"]
        rows = [i for i in self.items if i["archived"] is archived and i["kind"] in query.get("kind", [i["kind"]])]
        return 200, {"notifications": rows[: int(query["limit"][0])], "unreadCount": 1}

    @staticmethod
    def _change(item: dict, action: str) -> tuple[int, dict]:
        item["read"] = True
        item["archived"] = item["archived"] or action == "archive"
        return 200, item

    def run(self, *argv: str) -> tuple[int, str, str]:
        try:
            code = main(["inbox", *argv, "--app", self.api.url])
        except SystemExit as done:  # argparse
            code = done.code
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def writes(self) -> list[str]:
        return [r["path"] for r in self.api.requests if r["method"] == "POST" and "/auth/" not in r["path"]]


@pytest.fixture
def inbox(fake_api, cfg_home, capsys):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Inbox(fake_api, capsys)


@pytest.mark.parametrize("argv", [(), ("list",)])
def test_the_list_keeps_the_order_of_the_server_and_changes_nothing(inbox, argv) -> None:
    code, out, err = inbox.run(*argv)
    assert (code, err) == (Exit.OK, "")
    assert [line.split("\t") for line in out.splitlines()] == [
        [RUN, "completion", "2 h ago", "unread", "Warm leads finished - 12 leads"],
        [ALERT, "alert", "5 h ago", "read", "Credits are low"],
    ]
    assert inbox.writes() == []  # not even the `seen` mark of the web page


@pytest.mark.parametrize(
    ("argv", "ids"),
    [
        (("--archived",), [OLD]), (("--kind", "alert"), [ALERT]), (("list", "--kind", "alert"), [ALERT]),
        (("--kind", "alert", "--kind", "completion"), [RUN, ALERT]), (("--kind", "alert", "list"), [ALERT]),
        (("--kind", "alert", "list", "--kind", "completion"), [RUN, ALERT]), (("list", "--archived"), [OLD]), (("--kind", "system"), []),
    ],
)
def test_filters(inbox, argv, ids) -> None:
    code, out, _err = inbox.run(*argv)
    assert code == Exit.OK and [line.split("\t")[0] for line in out.splitlines()] == ids


def test_a_full_list_says_that_there_can_be_more(inbox) -> None:
    _code, out, err = inbox.run("--limit", "1")
    assert len(out.splitlines()) == 1 and "Only the newest 1 are shown; see more with --limit" in err


def test_list_json(inbox) -> None:
    code, out, _err = inbox.run("--json")
    assert code == Exit.OK
    assert json.loads(out) == {"notifications": inbox.items[:2], "unreadCount": 1}


def test_read_shows_the_item_with_its_link_and_marks_it(inbox) -> None:
    code, out, err = inbox.run("read", "aaaa1")
    assert (code, err) == (Exit.OK, "")
    assert out.splitlines() == [
        "Warm leads finished", "12 leads", "completion, 2 h ago, marked read",
        f"open in web: {inbox.api.url}/strategies/s1",
    ]
    assert inbox.writes() == [f"{PATH}/{RUN}/read"]


def test_read_finds_an_archived_item_and_names_the_way_to_decide(inbox) -> None:
    code, out, err = inbox.run("read", "bbbb")
    assert code == Exit.OK and "Approve the draft" in out and "coco pending list" in err


def test_a_link_to_another_site_is_not_shown(inbox) -> None:
    assert "evil" not in inbox.run("read", ALERT)[1]


def test_a_full_id_needs_no_list(inbox) -> None:
    code, out, _err = inbox.run("archive", RUN)
    assert (code, out) == (Exit.OK, "archived 'Warm leads finished'\n")
    assert [r["method"] for r in inbox.api.requests if r["path"].startswith(PATH)] == ["POST"]


def test_archive_json(inbox) -> None:
    code, out, _err = inbox.run("archive", "aaaa2", "--json")
    assert code == Exit.OK and json.loads(out)["archived"] is True
    assert inbox.run("--json", "read", "aaaa1")[1].startswith("{")


@pytest.mark.parametrize(
    ("ref", "text"), [("aaaa", "2 notifications match 'aaaa'"), ("cccc", "no notification matches"), ("aa", "too short")]
)
def test_an_id_that_is_not_clear_changes_nothing(inbox, ref, text) -> None:
    code, _out, err = inbox.run("archive", ref)
    assert code == Exit.BACKEND and text in err and inbox.writes() == []


def test_an_id_that_the_server_does_not_know(inbox) -> None:
    ident = "cccc4444-0000-4000-8000-000000000004"
    inbox.api.handlers[f"{PATH}/{ident}/read"] = lambda _req: (404, {"detail": "Notification not found"})
    code, _out, err = inbox.run("read", ident)
    assert code == Exit.BACKEND and "Notification not found" in err


@pytest.mark.parametrize(("count", "text"), [(1, "marked 1 notification read"), (3, "marked 3 notifications read")])
def test_read_all(inbox, count, text) -> None:
    inbox.api.handlers[f"{PATH}/read-all"] = lambda _req: (200, {"updated": count})
    assert inbox.run("read-all")[:2] == (Exit.OK, text + "\n")
    assert json.loads(inbox.run("read-all", "--json")[1]) == {"updated": count}


@pytest.mark.parametrize(
    "argv",
    [("--archived", "read-all"), ("--kind", "alert", "archive", RUN), ("--kind", "news"), ("--limit", "0"),
     ("--limit", "101"), ("read",)],
)
def test_wrong_arguments_send_nothing(inbox, argv) -> None:
    code, out, _err = inbox.run(*argv)
    assert (code, out) == (Exit.USAGE, "") and inbox.api.requests == []
