"""The credit balance, with the limits and words of the web app (CreditBanner.tsx, Account.tsx, Coco.tsx)."""

from __future__ import annotations

import math
from dataclasses import dataclass

from coco import autonomy, resources
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _num, out

WARN, CRITICAL = 100, 25
UNAVAILABLE = "Credit balance is unavailable right now"
NOT_SAFE = (
    "This turn can’t be replayed safely. Self-serve purchases aren’t available yet; if you received a "
    "trial code, redeem it in Billing, then start a new turn after your balance is updated."
)


def lookup(access: AccessToken, timeout: float = 10) -> dict:
    """The answer of the server; its `balance` is a number."""
    data = access.request("GET", "/api/credits/" + autonomy.user_path(access), timeout=timeout)
    if not isinstance(data, dict) or not _num(data.get("balance")):
        raise ApiError("invalid response")
    return data


def level(balance: float) -> int:
    """0: enough credits, 1: the amber banner of the web app, 2: the red one."""
    return (balance < WARN) + (balance < CRITICAL)


def billing(app: str) -> str:
    return f"Billing options: {app}/account?tab=billing#billing-options"


def warning(app: str, balance: float) -> str:
    """One line for a balance below a limit."""
    if level(balance) == 2:
        return f"Only {balance} credits left. New runs may fail. {billing(app)}"
    link = billing(app).removeprefix("Billing options: ")
    return f"Credits running low — {balance} left. Open billing options before your next run. {link}"


def show(app: str, balance: float) -> None:
    out(f"Available credits: {balance:,}")
    out(warning(app, balance) if level(balance) else billing(app))


def run(app: str, as_json: bool) -> int:
    def work(access: AccessToken) -> int:
        data = lookup(access)
        if as_json:
            resources.print_json(data)
        else:
            show(app, data["balance"])
        return Exit.OK

    return resources.guarded(app, work)


@dataclass(frozen=True)
class Pause:
    needed: int
    balance: int
    resume_at: int
    resumable: bool


def pause(frame: dict) -> Pause | None:
    """The turn that a low balance stopped (creditPauseFromError in ChatContext.tsx)."""
    numbers = [frame.get(key) for key in ("neededCredits", "balance", "resumeAtBalance")]
    if frame.get("code") != "credits_paused" or not all(map(_num, numbers)) or numbers[2] <= 0:
        return None
    needed, balance, resume_at = numbers
    return Pause(
        math.ceil(needed), math.trunc(balance), math.ceil(resume_at), frame.get("resumable") is True
    )


def paused(needed: float, resume_at: int) -> str:
    return (
        f"Coco needs {needed:,} more credits. Self-serve purchases aren’t available yet; if you received a "
        "trial code, redeem it in Billing. This turn stays paused until your balance reaches "
        f"{resume_at:,}."
    )
