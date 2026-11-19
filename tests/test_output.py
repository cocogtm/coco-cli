from coco.output import out, redact_approval


def test_out_strips_control_chars_keeps_newline_tab(capsys) -> None:
    out("a\x1b[31mb\x00\x07\x7f\x9bc\n\td")
    assert capsys.readouterr().out == "a[31mbc\n\td\n"


def test_redact_approval_keys_and_values() -> None:
    got = redact_approval({"Api-Key": "k", "x": ["cookie: a=b", "ok"], "n": 3})
    assert got == {"Api-Key": "[redacted]", "x": ["cookie: [redacted]", "ok"], "n": 3}
