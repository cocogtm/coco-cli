"""COC-2356: the credit balance and the low-credit warning, with the numbers and words of the web app."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from pathlib import Path

import pytest
from test_mode import backend, chat  # noqa: F401 - fixtures

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

_LINK = "/account?tab=billing#billing-options"
_LOW = "Credits running low — {} left. Open billing options before your next run."
_CRITICAL = "Only {} credits left. New runs may fail."
_ROWS = [
    {"type": "usage", "amount": -12, "balanceAfter": 1234, "description": "Chat", "createdAt": "2026-12-14"}
]


def _balance(fake_api, value, status: int = 200) -> None:
    fake_api.handlers["/api/credits/u-1"] = lambda _req: (
        status, {"balance": value, "recentTransactions": _ROWS}
    )


@pytest.fixture
def signed_in(fake_api, cfg_home):
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "u-1"}).encode()).decode()
    token = f"h.{payload.rstrip('=')}.s"
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": token, "expiresIn": 900})
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return fake_api


def _settle() -> None:
    time.sleep(0.3)  # the frame or the lookup reaches the CLI while it waits at the prompt


def _warnings(text: str) -> list[str]:
    return [x for x in text.splitlines() if x.startswith(("Credits running low", "Only "))]


# --- coco credits, /credits ----------------------------------------------------------------


@pytest.mark.parametrize(
    "balance,lines",
    [
        (1234, ["Available credits: 1,234", "Billing options: {app}" + _LINK]),
        (60, ["Available credits: 60", _LOW.format(60) + " {app}" + _LINK]),
        (-8, ["Available credits: -8", _CRITICAL.format(-8) + " Billing options: {app}" + _LINK]),
    ],
)
def test_coco_credits(signed_in, capsys, balance, lines) -> None:
    _balance(signed_in, balance)
    assert main(["credits", "--app", signed_in.url]) == Exit.OK
    assert capsys.readouterr().out.splitlines() == [x.format(app=signed_in.url) for x in lines]


def test_coco_credits_json_is_the_answer_of_the_server(signed_in, capsys) -> None:
    _balance(signed_in, 1234)
    assert main(["credits", "--json", "--app", signed_in.url]) == Exit.OK
    assert json.loads(capsys.readouterr().out) == {"balance": 1234, "recentTransactions": _ROWS}


def test_coco_credits_without_a_login(fake_api, cfg_home, capsys) -> None:
    assert main(["credits", "--app", fake_api.url]) == Exit.AUTH
    assert "not signed in" in capsys.readouterr().err


@pytest.mark.parametrize("value,status", [(5, 500), ("lots", 200), (None, 200), (True, 200)])
def test_coco_credits_never_guesses_a_number(signed_in, capsys, value, status) -> None:
    _balance(signed_in, value, status)
    assert main(["credits", "--app", signed_in.url]) == Exit.BACKEND
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err


def test_credits_in_the_chat(chat, fake_api, capsys) -> None:  # noqa: F811
    _balance(fake_api, 1234)
    chat("/credits")
    assert "Available credits: 1,234\nBilling options: " in capsys.readouterr().out


def test_credits_in_the_chat_says_when_it_fails(chat, fake_api, capsys) -> None:  # noqa: F811
    _balance(fake_api, 0, 500)
    chat("/credits", "/credits")
    assert capsys.readouterr().err.count("Credit balance is unavailable right now") == 2


# --- the warning ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "balance,line",
    [(100, None), (99, _LOW), (25, _LOW), (24, _CRITICAL), (0, _CRITICAL), (-8, _CRITICAL)],
)
def test_the_limits_at_the_start(chat, fake_api, capsys, balance, line) -> None:  # noqa: F811
    _balance(fake_api, balance)
    chat(_settle, "")
    assert any(r["path"] == "/api/credits/u-1" for r in fake_api.requests)
    shown = _warnings(capsys.readouterr().out)
    assert len(shown) == (0 if line is None else 1)
    if line is not None:
        assert shown[0].startswith(line.format(balance)) and shown[0].endswith(_LINK)


def test_a_new_chat_says_it_again(chat, fake_api, capsys) -> None:  # noqa: F811
    _balance(fake_api, 60)
    chat(_settle, "", "/new", _settle, "")
    assert len(_warnings(capsys.readouterr().out)) == 2


def test_the_lookup_does_not_delay_the_prompt(chat, fake_api, capsys) -> None:  # noqa: F811
    go = threading.Event()
    fake_api.handlers["/api/credits/u-1"] = lambda _req: (go.wait(5), (200, {"balance": 5}))[1]
    began = time.monotonic()
    reached: list[float] = []
    chat(lambda: reached.append(time.monotonic() - began), go.set, _settle, "")
    assert reached[0] < 2
    assert _warnings(capsys.readouterr().out)


@pytest.mark.parametrize("value,status", [(5, 500), ("lots", 200), (5, 404)])
def test_a_failed_lookup_is_silent(chat, fake_api, capsys, value, status) -> None:  # noqa: F811
    _balance(fake_api, value, status)
    chat(_settle, "")
    assert any(r["path"] == "/api/credits/u-1" for r in fake_api.requests)
    shown = capsys.readouterr()
    assert shown.err == "" and len(shown.out.splitlines()) == 1


def _spend(fake_ws, balances: list) -> None:
    """Each turn costs credits; the server tells the new balance after the answer, as ws/proxy.py does."""

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "complete", "conversationId": "A", "message": "ok"}))
        await ws.send(json.dumps({"type": "balance_update", "balance": balances.pop(0)}))

    fake_ws.on_chat = on_chat


@pytest.mark.parametrize("interactive", [True, False], ids=["terminal", "piped"])
def test_one_line_after_a_turn_that_crosses_a_limit(
    chat, fake_ws, fake_api, capsys, interactive  # noqa: F811
) -> None:
    _balance(fake_api, 150)
    _spend(fake_ws, [120, 90, 80, 20, 10, 500, 90])
    turn = ("go", _settle, "")
    chat(_settle, *turn * 7, conversation="A", interactive=interactive)
    shown = capsys.readouterr()
    lines = _warnings(shown.out if interactive else shown.err)
    assert [line.split(". ")[0] for line in lines] == [
        "Credits running low — 90 left", "Only 20 credits left", "Credits running low — 90 left",
    ]
    assert _warnings(shown.err if interactive else shown.out) == []


def test_a_balance_of_a_turn_is_newer_than_a_slow_lookup(chat, fake_ws, fake_api, capsys) -> None:  # noqa: F811
    go = threading.Event()
    fake_api.handlers["/api/credits/u-1"] = lambda _req: (go.wait(5), (200, {"balance": 60}))[1]
    _spend(fake_ws, [500])
    chat("go", _settle, go.set, _settle, "", conversation="A")
    assert any(r["path"] == "/api/credits/u-1" for r in fake_api.requests)
    assert _warnings(capsys.readouterr().out) == []


# --- the web app ----------------------------------------------------------------------------


@pytest.mark.skipif(not os.environ.get("COCO_WEB_REPO"), reason="needs the web code")
def test_the_limits_and_words_are_those_of_the_web_app() -> None:
    from coco import credits

    root = Path(os.environ["COCO_WEB_REPO"]) / "cocoai-interface-main/src"
    banner = (root / "components/CreditBanner.tsx").read_text()
    limits = [int(re.search(rf"const {name}_THRESHOLD = (\d+);", banner)[1]) for name in ("WARN", "CRITICAL")]
    assert limits == [credits.WARN, credits.CRITICAL]
    for words in (_LOW, _CRITICAL):
        assert words.replace("{}", "$" + "{balance ?? 0}") in banner
    assert f"'{_LINK}'" in (root / "lib/billing.ts").read_text()
    page = (root / "pages/Coco.tsx").read_text()
    for part in credits.paused(111, 222).replace("222", "111").split("111"):
        assert part in page
    assert credits.NOT_SAFE in page and "Available credits" in (root / "pages/Account.tsx").read_text()
