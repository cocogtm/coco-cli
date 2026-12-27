"""The onboarding of a new user in the terminal, with the steps, checks and requests of the web app (COC-2420).

The server leads the chat part (backend onboarding/state_machine.py). After `session_ready` it sends the next
card, with the cardId `onboarding:<question>`, and after each answer the card after it. At the end it sends
`onboarding_complete`, and then a card for the first strategy. The cards are answered in cards.py. This module
has what the web app does around them:
- the status at the start (`GET /api/users/{id}/status`, as ChatContext.tsx),
- the company form for the admin of a new company (pages/CompanySetup.tsx, route /company-setup),
- the CRM question (components/onboarding/CrmStepCard.tsx),
- the progress. The server sends no step count on this path, so the CLI counts the questions answered.
"""

from __future__ import annotations

import re
import socket
import urllib.parse

from coco import autonomy, cards, integrations, openpage, resources
from coco.authapi import AccessToken, ApiError, AuthError
from coco.output import err
from coco.ws_client import choice_response_frame

PREFIX = "onboarding:"
GO_ON = "continue onboarding"  # the server takes this message as: show the onboarding card again
_RETRY = frozenset({"stale_onboarding_response", "invalid_onboarding_response"})

WELCOME = (
    "Welcome to Coco. First answer a few setup questions (the onboarding), then the chat opens. "
    "Ctrl-C pauses the setup."
)
PAUSED = f"Setup paused. To go on, type: {GO_ON}"
SKIPPED = "No strategy is chosen. To see the choices again, type: /strategies"
NO_OPTIONS = "strategy_options_unavailable"  # the code of an error with a useful hint
MEMBER = "This workspace is being set up by its admin. The chat opens when the admin has finished."


def is_card(frame: dict) -> bool:
    card = frame.get("cardId")
    return isinstance(card, str) and card.startswith(PREFIX)


def question(frame: dict) -> str:
    return frame["cardId"][len(PREFIX):]


def left(frame: dict) -> str:
    """Said when a card stays open: how to come back to it."""
    return SKIPPED if frame.get("cardId") == cards.FIRST_STRATEGY else PAUSED


def no_terminal(url: str) -> str:
    return (f"Coco needs the answers of your setup first (the onboarding). It needs a person: "
            f"run `coco` in a terminal, or open in web: {url}")


def heading(frame: dict, st: cards.Turn) -> str:
    """The progress line above an onboarding card. The same question again keeps its number."""
    if frame.get("cardId") == cards.FIRST_STRATEGY:  # after the last question, or on /strategies
        return "FIRST STRATEGY  pick one, or skip it for now"
    return f"SETUP  question {len(st.setup - {question(frame)}) + 1}"


def retry(frame: dict, st: cards.Turn) -> bool:
    """An answer the server refused: it says why and sends the card again. False: an ordinary error."""
    expected = frame.get("questionId")
    if frame.get("code") not in _RETRY or not cards._ids(expected):
        return False
    st.answered.discard(PREFIX + expected)  # the card comes again and must be asked again
    err(" ".join(text for text in ("error: " + cards._r(frame.get("message")), cards._r(frame.get("hint"))) if text))
    return True


def status(access: AccessToken, timeout: float) -> dict | None:
    """The onboarding status of the user; None when it is not known."""
    data = access.request("GET", f"/api/users/{autonomy.user_path(access)}/status", timeout=timeout)
    return data if isinstance(data, dict) else None


# --- the company form: CompanySetup.tsx -----------------------------------------------------


_GOAL = 400  # MAX_GOAL_LENGTH in Signup.tsx
_SCRAPE_WAIT = 180  # seconds: the server reads the website and extracts the profile
_ROWS = (("company", "Company"), ("oneLiner", "What you do"), ("stage", "Stage"), ("hq", "HQ"),
         ("size", "Size"), ("icpGuess", "Who you sell to"))
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_BAD_HOST = re.compile(r"[\s<>^|\\\"`{}]")  # the URL parser of a browser refuses these in a host


def _ipv4(host: str) -> str | None:
    """The dotted form of an IPv4 host, also of a short or hex one, as the URL parser of a browser makes it."""
    last = host.rstrip(".").rsplit(".", 1)[-1]
    if not re.fullmatch(r"[0-9]+|0x[0-9a-f]*", last):
        return None
    try:
        return socket.inet_ntoa(socket.inet_aton(host.rstrip(".")))
    except OSError:
        return None


def public_website(raw: str) -> bool:
    """isAcceptableCompanyWebsite in companyWebsite.ts: blank, or a public http(s) address."""
    text = raw.strip()
    if not text:
        return True
    try:
        parts = urllib.parse.urlsplit(text if _SCHEME.match(text) else "https://" + text)
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - a bad port is a bad address
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or _BAD_HOST.search(host):
        return False
    if host in ("localhost", "0.0.0.0", "::1"):
        return False
    v4 = _ipv4(host)
    if v4 is not None:
        a, b = (int(x) for x in v4.split(".")[:2])
        private = a in (10, 127, 0) or a >= 240 or (a, b) == (169, 254) or (a == 172 and 16 <= b <= 31)
        return not (private or (a, b) == (192, 168))
    return not (":" in host and re.match(r"(fc|fd|fe[89ab])", host))


def _required(ask, prompt: str, limit: int | None = None) -> str:
    while True:
        answer = cards._read(ask, prompt)
        if limit is not None and len(answer) > limit:
            cards.out(f"Use at most {limit} characters.")
        elif answer:
            return answer


def _website(ask) -> str:
    while True:
        url = cards._read(ask, "company website (optional, like acme.com): ")
        if public_website(url):
            return url
        cards.out("Enter a public website address, like acme.com.")


def _scrape(access: AccessToken, company: str, url: str, goal: str) -> tuple[dict, bool]:
    """(the profile, whether the website was read): streamOnboardingScrape, with fallbackProfile on a failure."""
    cards.out("Reading your website. This can take a minute.")
    body = {"company": company, **({"url": url} if url else {}), "goal": goal}
    path = f"/api/users/{autonomy.user_path(access)}/onboarding/scrape"
    try:
        events = access.request("POST", path, body, timeout=_SCRAPE_WAIT, lines=True)
    except ApiError:
        events = []
    profile = None
    for event in events:
        if not isinstance(event, dict) or event.get("step") == "error":
            break
        if event.get("step") == "done" and isinstance(event.get("profile"), dict):
            profile = event["profile"]
            break
        if cards._s(event.get("label")):
            cards.out(f"  {cards._r(event['label'])}")
    if profile is None:
        return {"company": company}, False
    blank = not any(cards._s(profile.get(key)).strip() for key, _ in _ROWS[1:]) and not profile.get("signals")
    return profile, profile.get("scrapeStatus") != "failed" and not blank  # scrapeReadFailed in Signup.tsx


def _review(access: AccessToken, ask, profile: dict, url: str, goal: str) -> bool:
    """ScrapeConfirm.tsx with requireContext, then saveOnboardingReview. False: the server refused the website."""
    values = {key: cards._s(profile.get(key)) for key, _ in _ROWS}
    raw = profile.get("signals")
    signals = [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []
    edit = False
    while True:
        cards.out("Review what Coco found. You can change every row.")
        for key, label in _ROWS:
            cards.out(f"  {label}: {cards._r(values[key])}")
        if signals:
            cards.out(f"  Signals: {cards._r(', '.join(signals))}")
        cards.out(f"  Your goal: {cards._r(goal)}")
        if not edit:
            choice, _ = cards._decide(ask, "[y] looks right / [e]dit: ", {"y": "y", "yes": "y", "e": "e", "edit": "e"})
            edit = choice == "e"
        if edit:
            cards.out("Enter keeps the value.")
            for key, label in _ROWS:
                values[key] = cards._read(ask, f"{label} [{cards._clip(cards._r(values[key]), 80)}]: ") or values[key]
            edit = False
            continue
        if not values["company"].strip() or not values["oneLiner"].strip():
            cards.out("Add the company name and describe what the company does to continue.")
            edit = True
            continue
        body = {**values, "signals": signals, "website": url, "goal": goal}
        try:
            access.request("POST", f"/api/users/{autonomy.user_path(access)}/onboarding/review", body)
        except ApiError as exc:
            err(f"not saved: {exc}")
            if exc.status == 422:  # the website was refused: back to the form
                return False
            continue
        return True


def company_setup(access: AccessToken, ask) -> None:
    """The form of /company-setup. EOF, Ctrl-C or a chat command at a prompt raise cards.Abort."""
    cards.out("COMPANY SETUP  Tell Coco about your company")
    cards.out("Coco reads your website, and you can correct anything it gets wrong.")
    company = _required(ask, "company name: ")
    url = _website(ask)
    cards.out("What do you want to do first? (one sentence is fine)")
    goal = _required(ask, "goal: ", _GOAL)
    while True:
        profile, read = _scrape(access, company, url, goal)
        if not read:
            cards.out("Coco could not read the website. Fill in what is missing.")
        if _review(access, ask, profile, url, goal):
            break
        url = _website(ask)
    cards.out(f"Company saved. Invite your team in the web app: {access.app}/members")


# --- the CRM question: CrmStepCard.tsx --------------------------------------------------------


_CRM = {"hubspot": "HubSpot", "salesforce": "Salesforce",
        "coco_crm": "Use Coco CRM - No CRM yet / separate prospect database", "skip": "Skip"}
_NO_CRM = "Coco CRM is not available right now. You can skip this and set it up later."


def _crm_rows(access: AccessToken) -> dict[str, dict] | None:
    """fetchUserMcpStatus: the rows by name, connected ones first; None when they could not be loaded."""
    try:
        payload = access.request("GET", "/api/integrations/mcp/user")
    except (ApiError, AuthError) as exc:
        err(f"Could not load your CRM options: {exc}")
        return None
    rows: dict[str, dict] = {}
    for tab in ("connected", "available"):
        for row in resources._rows(payload, tab):
            name = row.get("name") if isinstance(row, dict) else None
            if isinstance(name, str):
                rows.setdefault(name.strip().lower(), row)
    return rows


def _connect(access: AccessToken, name: str, stop) -> None:
    """After the answer, as the web card: sign in to the CRM in the browser. Waits as `coco integrations connect`."""
    try:
        found = integrations._matches(integrations.load(access), name)
        tool = integrations._current(found) if found else None
        if tool is None or tool.state == integrations.WORKING:
            return
        if not tool.offered:  # as `coco integrations connect`: nothing to wait for
            err(f"{tool.title} cannot be connected for your account now (coming soon). Your answer is saved.")
            return
        openpage.open_page(access.app, f"/integrations?connect={resources._quote(tool.name)}")
        err(f"Connect {tool.title} in the browser. If no browser opened, open the link above.")
        err(f"Waiting, at most {integrations._WAIT / 60:.0f} minutes. Ctrl-C stops the wait.")
        integrations._wait(access, tool, stop=stop)
    except (ApiError, AuthError) as exc:
        err(f"Could not check the CRM: {exc}. `coco integrations connect {name}` connects it later.")


def crm_step(frame: dict, ask, st: cards.Turn, access: AccessToken) -> list[dict]:
    card, qid = frame["cardId"], frame["question"]["id"]
    rows = _crm_rows(access)
    while True:
        cards.out(cards._r(frame["question"].get("ask")) or "Do you use a CRM?")
        menu = [key for key in ("hubspot", "salesforce") if rows and key in rows] + ["coco_crm", "skip"]
        for number, key in enumerate(menu, 1):
            cards.out(f"  {number}) {_CRM[key]}")
        if rows is None:
            cards.out("  r) load the CRM options again")
        while True:
            answer = cards._read(ask, "choice: ")
            if rows is None and answer.lower() in ("r", "retry"):
                break
            if (pick := cards._index(answer, 1, len(menu))) is not None:
                key = menu[pick - 1]
                reply = _answer(access, card, qid, key, (rows or {}).get(key), st)
                if reply is not None:
                    return reply
        rows = _crm_rows(access)


def _answer(access: AccessToken, card: str, qid: str, key: str, row: dict | None, st: cards.Turn):
    """The reply for one choice of the CRM card; None: nothing is sent, the question stays."""
    if key == "skip":  # no CRM request at all
        return [choice_response_frame(card, qid, key)]
    if key == "coco_crm":  # set up first: the answer goes only after that worked
        mcp = row.get("mcpId") if row else None
        if not cards._ids(mcp):
            cards.out(_NO_CRM)
            return None
        if row.get("status") != "connected":
            try:
                path = f"/api/integrations/mcp/{resources._quote(mcp)}/provision"
                access.request("POST", path, timeout=integrations._SETUP)  # the server creates the account
            except (ApiError, AuthError) as exc:
                err(f"Failed to set up Coco CRM: {exc}")
                return None
            cards.out("Coco CRM is connected.")
        return [choice_response_frame(card, qid, key)]
    if row.get("status") != "connected":  # HubSpot, Salesforce: the answer first, then the browser
        st.after = lambda stop: _connect(access, key, stop)
    return [choice_response_frame(card, qid, key)]
