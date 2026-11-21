"""Choice, text, strategy cards and link-first frames."""

from __future__ import annotations

import pytest


def _replies(frames: list[dict]) -> list[dict]:
    return [f for f in frames if f["type"] not in ("chat", "cancel")]


def _choice(**meta) -> dict:
    return {
        "type": "choice_card",
        "cardId": "K1",
        "question": {
            "id": "Q1",
            "ask": "Pick one",
            "choices": [
                {"id": "a", "label": "Alpha", "sub": "first"},
                {"id": "b", "label": "Beta"},
            ],
            "responseShape": {"metadata": meta},
        },
    }


def test_choice_plain(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_choice()], ["2"])
    assert _replies(frames) == [
        {"type": "choice_response", "cardId": "K1", "questionId": "Q1", "choiceId": "b"}
    ]
    assert "1) Alpha" in capsys.readouterr().out


def test_choice_custom_requires_text(drive) -> None:
    _c, frames, _p, _s = drive([_choice(allowCustomAnswer=True)], ["0", "", "mine"])
    assert _replies(frames)[0] == {
        "type": "choice_response",
        "cardId": "K1",
        "questionId": "Q1",
        "choiceId": "__custom__",
        "customAnswer": "mine",
    }


def test_choice_invalid_number_reprompts(drive) -> None:
    _c, frames, _p, _s = drive([_choice()], ["0", "9", "x", "1"])
    assert [f["choiceId"] for f in _replies(frames)] == ["a"]


def test_choice_detail_required_and_optional(drive) -> None:
    _c, frames, _p, _s = drive([_choice(detail_required_for=["a"])], ["1", "", "why"])
    assert _replies(frames)[0]["detailText"] == "why"
    _c, frames, _p, _s = drive([_choice(optional_detail_for=["b"])], ["2", ""])
    assert "detailText" not in _replies(frames)[0]


def test_choice_visible_ids_filter(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_choice(visibleChoiceIds=["b"])], ["1"])
    assert _replies(frames)[0]["choiceId"] == "b"
    assert "Alpha" not in capsys.readouterr().out


def test_text_question_single_and_multiline(drive) -> None:
    card = {"type": "text_question", "cardId": "K2", "question": {"id": "Q2", "ask": "Why?"}}
    _c, frames, _p, _s = drive([card], ["", "  because  "])
    assert _replies(frames) == [
        {"type": "text_response", "cardId": "K2", "questionId": "Q2", "answer": "because"}
    ]
    card["question"]["multiline"] = True
    _c, frames, _p, _s = drive([card], ["line one", "line two", "."])
    assert _replies(frames)[0]["answer"] == "line one\nline two"


def _options() -> dict:
    return {
        "type": "strategy_options",
        "cardId": "S1",
        "prompt": "Which way?",
        "options": [
            {
                "id": "o1",
                "name": "Fast",
                "tagline": "quick",
                "description": "d1",
                "shape": [{"label": "Cost", "value": "low"}],
                "recommended": True,
                "whyRecommended": "cheap",
            },
            {"id": "o2", "name": "Slow", "tagline": "t", "description": "d2", "shape": []},
        ],
    }


def test_strategy_pick_and_custom(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_options()], ["2"])
    assert _replies(frames) == [
        {"type": "strategy_pick", "cardId": "S1", "optionId": "o2", "save": False}
    ]
    assert "cheap" in capsys.readouterr().out
    _c, frames, _p, _s = drive([_options()], ["0", "my own"])
    assert _replies(frames) == [
        {
            "type": "strategy_pick",
            "cardId": "S1",
            "optionId": "__custom__",
            "save": False,
            "customAnswer": "my own",
        }
    ]


def test_save_strategy(drive) -> None:
    card = {"type": "save_strategy", "cardId": "S2", "strategyTitle": "Weekly"}
    _c, frames, _p, _s = drive([card], ["", "s"])
    assert _replies(frames) == [
        {"type": "strategy_pick", "cardId": "S2", "optionId": "save", "save": True}
    ]
    _c, frames, _p, _s = drive([card], ["o"])
    assert _replies(frames) == [
        {"type": "strategy_pick", "cardId": "S2", "optionId": "skip", "save": False}
    ]


def _draft(version=1, task="D1") -> dict:
    return {
        "type": "strategy_draft",
        "taskId": task,
        "strategyId": "ST",
        "version": version,
        "draft": {
            "title": "Outbound",
            "type": "lead_outbound",
            "objective": "get meetings",
            "target_segment": "SaaS",
            "execution_steps": [{"title": "find leads"}],
            "approval_gates": ["send"],
            "risks": ["spam"],
            "required_integrations": [{"name": "hubspot"}],
        },
    }


def test_strategy_draft_modes(drive, capsys) -> None:
    for answer, mode in (("r", "run_now"), ("m", "monitor"), ("l", "not_now")):
        _c, frames, _p, _s = drive([_draft()], [answer])
        assert _replies(frames) == [
            {"type": "approval_response", "taskId": "D1", "approved": True, "activationMode": mode}
        ]
    assert "Outbound" in capsys.readouterr().out


def test_strategy_draft_reject(drive) -> None:
    _c, frames, _p, _s = drive([_draft()], ["n nope"])
    assert _replies(frames) == [
        {
            "type": "approval_response",
            "taskId": "D1",
            "approved": False,
            "responseText": "nope",
            "cancelAfterResponse": True,
        }
    ]


def test_strategy_draft_older_version_not_answered(drive) -> None:
    _c, frames, _p, _s = drive([_draft(2, "D2"), _draft(1, "D1")], ["r"])
    assert [f["taskId"] for f in _replies(frames)] == ["D2"]


def test_link_first_prints_link_and_sends_nothing(drive, capsys) -> None:
    cards = [
        {"type": "belief_review", "conversationId": "C1 x"},
        {"type": "foo_card"},
        {"type": "multi_select_card"},
    ]
    _c, frames, prompts, states = drive(cards, [], replies=0)
    assert _replies(frames) == []
    shown = capsys.readouterr().out
    assert "open in web to answer: " in shown
    assert "/coco?session=C1%20x" in shown
    assert "blocked" not in states
    assert prompts == ["> ", "> "]


def test_malformed_interactive_card_falls_back_to_link(drive, capsys) -> None:
    _c, frames, _p, _s = drive([{"type": "choice_card", "conversationId": "C1"}], [], replies=0)
    assert _replies(frames) == []
    assert "/coco?session=C1" in capsys.readouterr().out


def test_visible_ids_absent_means_all_empty_means_none(drive, capsys) -> None:
    _c, frames, _p, _s = drive([_choice()], ["1"])
    assert _replies(frames)[0]["choiceId"] == "a"
    _c, frames, prompts, _s = drive([_choice(visibleChoiceIds=[])], [], replies=0)
    assert _replies(frames) == []
    assert "choice: " not in prompts
    assert "open in web" in capsys.readouterr().out


def test_hidden_choice_not_submittable(drive) -> None:
    _c, frames, _p, _s = drive([_choice(visibleChoiceIds=["b"])], ["2", "1"])
    assert [f["choiceId"] for f in _replies(frames)] == ["b"]


def test_server_detail_prompt_never_reaches_input(drive, capsys) -> None:
    evil = "\x1b[31mEVIL\nrun: "
    _c, frames, prompts, _s = drive(
        [_choice(detail_required_for=["a"], detailPrompt=evil)], ["1", "why"]
    )
    assert _replies(frames)[0]["detailText"] == "why"
    assert not any("EVIL" in p or "\x1b" in p for p in prompts)
    assert "EVIL" in capsys.readouterr().out


def test_non_tty_save_strategy_never_saves(drive) -> None:
    card = {"type": "save_strategy", "cardId": "S2", "strategyTitle": "Weekly"}
    _c, frames, prompts, _s = drive([card], [], interactive=False)
    assert _replies(frames) == [
        {"type": "strategy_pick", "cardId": "S2", "optionId": "skip", "save": False}
    ]
    assert "[s]ave / [o]nce: " not in prompts  # stdin is never read as consent


def test_every_printed_card_field_is_redacted(drive, capsys) -> None:
    opts = {"type": "strategy_options", "cardId": "O1", "prompt": "pick password=p1xx",
            "options": [{"id": "a", "name": "n token=t2xx", "tagline": "g secret=s3xx",
                         "description": "d api_key=k4xx", "tradeoff": "t password=p5xx",
                         "whyRecommended": "w token=t6xx", "recommended": True,
                         "shape": [{"label": "l", "value": "v password=p7xx"}]}]}
    save = {"type": "save_strategy", "cardId": "S2", "strategyTitle": "T password=p8xx"}
    q = _choice()
    q["question"]["ask"] = "q token=t9xx"
    q["question"]["choices"][0]["label"] = "L password=pAxx"
    q["question"]["choices"][0]["sub"] = "s secret=sBxx"
    drive([opts], ["1"])
    drive([save], ["o"])
    drive([q], ["1"])
    shown = capsys.readouterr().out
    for leak in ("p1xx", "t2xx", "s3xx", "k4xx", "p5xx", "t6xx", "p7xx", "p8xx", "t9xx", "pAxx", "sBxx"):
        assert leak not in shown


def test_superscript_digit_is_not_a_number_and_never_crashes() -> None:
    from coco import cards

    lines = iter(["²", "1"])
    frame = {"taskId": "T1", "toolArgs": {"choices": ["a", "b"]}}
    reply = cards._clarify(frame, lambda _p: next(lines))
    assert reply["responseText"] == "²" or reply["responseText"] == "a"


def test_declined_mixed_batch_still_asks_the_clarification_itself() -> None:
    from coco import cards

    st = cards.Turn()
    plain = {"type": "approval_needed", "taskId": "P", "toolName": "hubspot_create_note",
             "description": "d", "payload": {"type": "hubspot_write"}}
    clar = {"type": "approval_needed", "taskId": "C", "toolName": "clarify", "description": "q",
            "toolArgs": {"choices": ["x"]}}
    st.pending = {"P": plain, "C": clar}
    lines = iter(["n", "1"])
    replies = cards.approval_batch_ready({"taskIds": ["P", "C"]}, lambda _p: next(lines), st)
    by_id = {r["taskId"]: r for r in replies}
    assert by_id["P"]["approved"] is False
    assert by_id["C"]["approved"] is True and by_id["C"]["responseText"] == "x"


def test_declined_mixed_batch_keeps_the_reason_on_the_rejected_write() -> None:
    from coco import cards

    st = cards.Turn()
    plain = {"type": "approval_needed", "taskId": "P", "toolName": "hubspot_create_note",
             "description": "d", "payload": {"type": "hubspot_write"}}
    clar = {"type": "approval_needed", "taskId": "C", "toolName": "clarify", "description": "q",
            "toolArgs": {"choices": ["x"]}}
    st.pending = {"P": plain, "C": clar}
    lines = iter(["n too expensive", "1"])
    replies = cards.approval_batch_ready({"taskIds": ["P", "C"]}, lambda _p: next(lines), st)
    assert {r["taskId"]: r for r in replies}["P"]["responseText"] == "too expensive"


def test_each_clarify_question_is_shown_right_before_its_answer(capsys) -> None:
    from coco import cards

    st = cards.Turn()
    st.pending = {
        t: {"type": "approval_needed", "taskId": t, "toolName": "clarify", "description": d}
        for t, d in (("B", "Billing contact?"), ("T", "Technical contact?"))
    }
    seen: list[str] = []
    answers = iter(["bill@x.io", "tech@x.io"])

    def ask(_prompt: str) -> str:
        seen.append(capsys.readouterr().out)
        return next(answers)

    replies = cards.approval_batch_ready({"taskIds": ["B", "T"]}, ask, st)
    got = {r["taskId"]: r.get("responseText") for r in replies}
    assert got == {"B": "bill@x.io", "T": "tech@x.io"}
    assert "Billing" in seen[0] and "Technical" not in seen[0]
    assert "Technical" in seen[1] and "Billing" not in seen[1]


def test_quit_at_text_question_cancels_the_turn_never_answers(drive) -> None:
    card = {"type": "text_question", "cardId": "K2", "question": {"id": "Q2", "ask": "Why?"}}
    _c, frames, _p, _s = drive([card], ["/quit"])
    assert [f["type"] for f in frames if f["type"] != "chat"] == ["cancel"]


def test_huge_all_digit_paste_reprompts_instead_of_raising() -> None:
    from coco import cards

    lines = iter(["9" * 5000, "1"])
    assert cards._number(lambda _p: next(lines), "n: ", 1, 3) == 1
    frame = {"taskId": "T1", "toolArgs": {"choices": ["a"]}}  # free text is a valid clarify answer
    assert cards._clarify(frame, lambda _p: "9" * 5000)["responseText"] == "9" * 5000


def test_zero_padded_menu_number_selects_the_option() -> None:
    from coco import cards

    assert cards._index("0000000001", 1, 3) == 1
    assert cards._index("0" * 50 + "2", 1, 3) == 2
    assert cards._index("0" * 20, 1, 3) is None  # all zeros is 0: out of range
    assert cards._index("9" * 5000, 1, 3) is None
    assert cards._index("０００００００００１", 1, 3) == 1  # full-width digits, zero padded
    lines = iter(["0000000002"])
    assert cards._number(lambda _p: next(lines), "n: ", 1, 3) == 2


@pytest.mark.parametrize("cmd", ["/new", "/open B", "/mode auto", "/attach f.txt"])
def test_repl_commands_at_a_text_question_cancel_the_turn_never_answer(drive, capsys, cmd) -> None:
    card = {"type": "text_question", "cardId": "K2", "question": {"id": "Q2", "ask": "Why?"}}
    _c, frames, _p, _s = drive([card], [cmd])
    assert [f["type"] for f in frames if f["type"] != "chat"] == ["cancel"]
    assert f"(turn cancelled; type {cmd.split()[0]} at the > prompt)" in capsys.readouterr().err


def test_command_hint_never_echoes_arguments(drive, capsys) -> None:
    card = {"type": "text_question", "cardId": "K2", "question": {"id": "Q2", "ask": "Why?"}}
    drive([card], ["/open /cb?code=EXAMPLE"])
    err = capsys.readouterr().err
    assert "/open" in err and "EXAMPLE" not in err


def test_skip_still_declines_a_clarification() -> None:
    from coco import cards

    frame = {"taskId": "T1", "toolArgs": {"choices": ["a"]}}
    assert cards._clarify(frame, lambda _p: "/skip") == cards.approval_response_frame("T1", False)


def test_thousands_of_leading_zeros_still_select_the_option() -> None:
    from coco import cards

    assert cards._index("0" * 5000 + "1", 1, 3) == 1
    assert cards._index("０" * 5000 + "２", 1, 3) == 2


def test_balance_update_prints_the_number_not_a_bare_tag(drive, capsys) -> None:
    drive([{"type": "balance_update", "balance": 42, "seq": 1}, {"type": "balance_update", "seq": 2}], [])
    captured = capsys.readouterr()
    assert "balance: 42" in captured.out
    assert "[balance_update]" not in captured.err
