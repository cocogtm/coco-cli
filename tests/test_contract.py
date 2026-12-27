"""The CLI's frame handling must track the web client's message union."""

from __future__ import annotations

import inspect
import os
import re
from pathlib import Path

from coco import cards, reviews, ws_client

_PINNED = Path(__file__).parent / "fixtures" / "messages.ts"


def _source() -> str:
    repo = os.environ.get("COCO_WEB_REPO")
    if repo:
        path = Path(repo) / "cocoai-interface-main" / "src" / "types" / "messages.ts"
        return path.read_text()  # a missing file fails loud
    return _PINNED.read_text()


def _union(text: str, name: str) -> list[str]:
    head = re.search(rf"export type {name} =\s*((?:\s*\|\s*\w+)+)\s*;", text)
    assert head, name
    members = re.findall(r"\|\s*(\w+)", head.group(1))
    kinds = []
    for member in members:
        body = re.search(rf"export interface {member}\b[^{{]*\{{(.*?)\n\}}", text, re.DOTALL)
        assert body, member
        literal = re.search(r"type:\s*'(\w+)'", body.group(1))
        assert literal, member
        kinds.append(literal.group(1))
    return kinds


def test_server_kinds_are_all_classified() -> None:
    kinds = _union(_source(), "ServerMessage")
    assert len(kinds) == len(set(kinds))
    handled = set(cards.HANDLERS)
    groups = [handled, set(cards.DISPLAY), set(cards.LINK_FIRST), set(reviews._PATHS)]
    assert [len(g) for g in groups] == [11, 19, 0, 2]
    assert set(reviews._PATHS) == ws_client.BOOTSTRAP_CARDS
    assert sum(len(g) for g in groups) == len(set().union(*groups))  # disjoint
    # chat_model: the server never sends it to a CLI socket (ws/proxy.py, COC-2417)
    assert set(kinds) == set().union(*groups) | {"session", "chat_model"}


def test_cli_frames_exist_in_client_union() -> None:
    kinds = set(_union(_source(), "ClientMessage"))
    built = set()
    for _name, func in inspect.getmembers(ws_client, inspect.isfunction):
        if func.__module__ != ws_client.__name__ or not func.__name__.endswith("_frame"):
            continue
        sample = {
            "chat_frame": ("m",),
            "cancel_frame": (),
            "resume_frame": ("t", 1),
            "approval_response_frame": ("t", True),
            "choice_response_frame": ("c", "q", "x"),
            "text_response_frame": ("c", "q", "a"),
            "strategy_pick_frame": ("c", "o"),
            "strategy_options_request_frame": (),
            "scrape_review_frame": ("c", {}),
            "multi_select_response_frame": ("c", "q", ["x"]),
            "composite_response_frame": ("c", "q", {}),
        }[func.__name__]
        built.add(func(*sample)["type"])
    built.add("session_ready")
    assert built <= kinds
    assert {"approval_response", "choice_response", "text_response", "strategy_pick", "scrape_review",
            "strategy_options_request", "multi_select_response", "composite_response"} <= built
