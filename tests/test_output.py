import pytest

from coco.output import out, redact_approval


def test_out_strips_control_chars_keeps_newline_tab(capsys) -> None:
    out("a\x1b[31mb\x00\x07\x7f\x9bc\n\td")
    assert capsys.readouterr().out == "a[31mbc\n\td\n"


def test_redact_approval_keys_and_values() -> None:
    got = redact_approval({"Api-Key": "k", "x": ["cookie: a=b", "ok"], "n": 3})
    assert got == {"Api-Key": "[redacted]", "x": ["[redacted: line contains a credential field]", "ok"], "n": 3}


def test_redact_approval_free_text_secret_assignments() -> None:
    from coco.output import redact_approval

    text = "use code_verifier=abc123 and codeVerifier: def456, refreshToken=ghi789 plus coco_cli_RT-xyz ok"
    shown = redact_approval(text)
    for leak in ("abc123", "def456", "ghi789", "coco_cli_RT-xyz"):
        assert leak not in shown
    assert redact_approval("verify the code by hand") == "verify the code by hand"


def test_redact_approval_quoted_secret_keys_in_prose() -> None:
    from coco.output import redact_approval

    text = 'Request body: {"code_verifier":"v-123","codeVerifier": "v-456","refreshToken":"r-789"} sent'
    shown = redact_approval(text)
    for leak in ("v-123", "v-456", "r-789"):
        assert leak not in shown


def test_redact_approval_quoted_keys_and_url_code_in_prose() -> None:
    got = redact_approval('Body: {"password":"hunter2"} then /cb?code=abc123&state=s')
    assert got == "[redacted: line contains a credential field]"  # whole line: no mask exemption


def test_redact_approval_bare_code_keys_only() -> None:
    got = redact_approval(
        {"code": "abc", "auth_code": "a", "codeVerifier": "v", "statusCode": 200,
         "exit_code": 1, "errorCode": "E", "country_code": "DE"}
    )
    assert got == {"code": "[redacted]", "auth_code": "[redacted]", "codeVerifier": "[redacted]",
                   "statusCode": 200, "exit_code": 1, "errorCode": "E", "country_code": "DE"}


def test_redact_approval_text_form_code_keys() -> None:
    cases = [
        "code=SECRETX&grant_type=authorization_code",
        'Body: {"code":"SECRETX"}',
        "Body: {'code': 'SECRETX'}",
        'x {"auth_code": "SECRETX", "authorization_code":"SECRETX"}',
        "GET /cb?state=s&code=SECRETX",
    ]
    for text in cases:
        shown = redact_approval(text)
        assert "SECRETX" not in shown and "[redacted" in shown, text
    keep = 'statusCode=200 "statusCode": 200 exit_code=1 errorCode=E1 country_code=US grant_type=authorization_code'
    assert redact_approval(keep) == keep


def test_approval_preview_redacts_text_form_code() -> None:
    from coco import cards

    frame = {"type": "approval_needed", "toolName": "api_call", "description": "d",
             "payload": {"type": "api_call",
                         "full_arguments_preview": 'POST /token\nBody: {"code":"SECRETX"}\ncode=SECRETX&statusCode=200'}}
    shown = "\n".join(cards._approval_lines(frame))
    mark = "[redacted: line contains a credential field]"
    assert "SECRETX" not in shown
    assert [ln.strip() for ln in shown.split("\n")[-3:]] == ["full_arguments_preview: POST /token", mark, mark]


def test_approval_preview_redacts_url_comma_and_escaped_json_codes() -> None:
    from coco import cards

    for preview in (
        "GET /cb?code=,EXAMPLE&state=s",
        'Body: "{\\"code\\":\\"abc123\\"}"',
        'Body: {\\\\\\"code\\\\\\":\\\\\\"abc123\\\\\\"}',
        "Body: {'code': 'abc123'} code:abc123",
    ):
        frame = {"type": "approval_needed", "toolName": "api_call", "description": "d",
                 "payload": {"type": "api_call", "full_arguments_preview": preview}}
        shown = "\n".join(cards._approval_lines(frame))
        assert "EXAMPLE" not in shown and "abc123" not in shown, preview
    keep = {"type": "approval_needed", "toolName": "api_call", "description": "d",
            "payload": {"type": "api_call", "full_arguments_preview":
                        '{\\"statusCode\\":200} errorCode=E1 country_code=US'}}
    assert "statusCode" in "\n".join(cards._approval_lines(keep))
    assert "errorCode=E1 country_code=US" in "\n".join(cards._approval_lines(keep))


_LEAK_LINES = [
    "/cb?co%64e=EXAMPLE",
    "co%64e=EXAMPLE&grant_type=x",
    "/cb?code=x'EXAMPLE&state=s",
    'Body: {"CoDe":"#EXAMPLE"}',
    'Body: {\\"CodeVerifier\\":\\"EXAMPLE\\"}',
    "payload 'code': 'a\\'b EXAMPLE'",
    "/cb?co%2564e=EXAMPLE",
    "  indented token = EXAMPLE",
    "code=[redacted]#EXAMPLE",
    "code=[redacted],EXAMPLE",
    "token=***;EXAMPLE",
    'Body: {"co\\u0064e":"EXAMPLE"}',  # literal backslash-u in the text
    "/cb?co%" + "25" * 3 + "64e=EXAMPLE",  # four-layer percent-encoded key
    "/cb?co\x00de=EXAMPLE",  # NUL inside the key
    'Body: {"code":"x&EXAMPLE"}',
    "code=[redacted]&EXAMPLE",
    "code=***&EXAMPLE",
]


@pytest.mark.parametrize("line", _LEAK_LINES)
def test_redact_approval_fails_closed_on_any_credential_line(line) -> None:
    for value in (line, f"first\n{line}\nlast"):
        shown = redact_approval(value)
        assert "EXAMPLE" not in shown
        assert "[redacted" in shown
    assert redact_approval(f"safe\n{line}").startswith("safe\n")


@pytest.mark.parametrize(
    "line",
    ["statusCode: 200", "exit_code=1", "errorCode: E5", "country_code=DE", "zipCode: 10115", "the code is ready"],
)
def test_redact_approval_guard_leaves_non_credential_lines(line) -> None:
    assert redact_approval(line) == line


@pytest.mark.parametrize("opener", ["code:", "code=", "token:", '"refresh_token": "'])
def test_redact_approval_guards_a_value_on_the_next_line(opener) -> None:
    shown = redact_approval(f'Body: {{\n  {opener}\n  "EXAMPLE"\n}}\nafter')
    mark = "[redacted: line contains a credential field]"
    # truncated/invalid JSON naming a credential: cut from the `{` to the end (decision #7 over-redaction;
    # was line-granular with `}` and `after` kept)
    assert shown == f"Body: {mark}"


def test_redact_approval_masks_a_named_form_entry() -> None:
    for entry in ({"name": "code_verifier", "value": "EXAMPLE"}, {"key": "code", "body": "EXAMPLE"},
                  {"field": "refresh_token", "content": "EXAMPLE"}):
        assert "EXAMPLE" not in str(redact_approval([entry])), entry
    plain = {"name": "page", "value": "2"}
    assert redact_approval(plain) == plain


def test_redact_approval_guards_a_line_whose_decoding_never_settles() -> None:
    deep = "x=%" + "25" * 12 + "41"
    assert "[redacted" in redact_approval(deep)


@pytest.mark.parametrize(
    "preview",
    [
        'Body: {"co\\u0064e":"CANARY"}',
        "GET /cb?co%" + "25" * 3 + "64e=CANARY",
        "GET /cb?co\x00de=CANARY",
        'Body: {\n  "code":\n  "#CANARY"\n}',
        'Body: {"code":"x&CANARY"}',
        [{"name": "code_verifier", "value": "CANARY"}],
    ],
)
def test_approval_renderer_never_prints_the_canary(preview) -> None:
    from coco import cards

    frame = {"type": "approval_needed", "toolName": "api_call", "description": "d",
             "payload": {"type": "api_call", "full_arguments_preview": preview}}
    assert "CANARY" not in "\n".join(cards._approval_lines(frame))


def test_long_backslash_run_is_inspected_in_linear_time():
    import time

    start = time.perf_counter()
    redact_approval("\\" * 200_000 + "x")
    assert time.perf_counter() - start < 10.0


_MARK = "[redacted: line contains a credential field]"


def test_guard_joins_a_backslash_newline_continuation() -> None:
    assert redact_approval("co\\\nde=EXAMPLE") == _MARK
    assert redact_approval("curl -d tok\\\nen=EXAMPLE\nafter") == f"{_MARK}\nafter"


def test_guard_redacts_a_credential_multipart_body() -> None:
    body = '--b\r\nContent-Disposition: form-data; name="code"\r\n\r\nEXAMPLE\r\n--b\r\nContent-Disposition: form-data; name="page"\r\n\r\n2\r\n--b--'
    shown = redact_approval(body)
    assert "EXAMPLE" not in shown and _MARK in shown
    assert shown.endswith("name=\"page\"\r\n\r\n2\r\n--b--")


def test_guard_carry_judges_every_assignment_on_a_line() -> None:
    assert redact_approval('password=x "code": "\nEXAMPLE\nafter') == f"{_MARK}\n{_MARK}\nafter"


def test_labelled_serialized_form_entry_is_parsed() -> None:
    shown = redact_approval('Body: {"name":"code_verifier","value":"EXAMPLE"}')
    assert shown == 'Body: {"name": "code_verifier", "value": "[redacted]"}'


def test_labelled_pretty_printed_json_is_decoded_whole() -> None:
    body = 'Body: {\n  "name": "code_verifier",\n  "value": "EXAMPLE"\n}\nafter'
    shown = redact_approval(body)
    assert "EXAMPLE" not in shown and shown.endswith("\nafter")
    shown = redact_approval('Body: [\n  {"key": "code",\n   "body": "EXAMPLE"}\n] tail')
    assert "EXAMPLE" not in shown and shown.endswith("tail")


def test_labelled_json_with_blank_line_runs_is_linear_time() -> None:
    import time

    start = time.perf_counter()
    redact_approval("\n" * 50_000 + "a")  # the old `\s*` label rescanned each blank run: ~10 s here
    redact_approval("a: [" * 20_000)
    assert time.perf_counter() - start < 10.0


def test_guard_inspects_each_physical_line_and_the_joined_one() -> None:
    assert redact_approval("C:\\dir\\\nverifier=EXAMPLE\nafter") == f"{_MARK}\nafter"  # physical line 2
    assert "EXAMPLE" not in redact_approval("verifier=\\\nEXAMPLE\nafter")


def test_guard_carry_uses_the_original_line_not_the_masked_one() -> None:
    shown = redact_approval("Authorization: code=\nEXAMPLE\nafter")
    assert "EXAMPLE" not in shown and shown.endswith("\nafter")


def test_guard_folded_disposition_header_names_the_part() -> None:
    body = '--b\r\nContent-Disposition: form-data;\r\n name="code"\r\n\r\nEXAMPLE\r\n--b--'
    shown = redact_approval(body)
    assert "EXAMPLE" not in shown and shown.endswith("--b--")


def test_guard_dashed_secret_value_does_not_end_a_part() -> None:
    body = '--b\r\nContent-Disposition: form-data; name="code"\r\n\r\n--EXAMPLE\r\nSECOND\r\n--b--'
    shown = redact_approval(body)
    assert "EXAMPLE" not in shown and "SECOND" not in shown and shown.endswith("--b--")


@pytest.mark.parametrize(
    "text",
    [
        'Body:\n{\n  "name": "code_verifier",\n  "value": "SECRETX"\n}',
        'Body:\n\n\n  {"name": "code_verifier", "value": "SECRETX"}',
        'Body:\r\n\t{\r\n  "code_verifier": "SECRETX"\r\n}',
        'Body:\n[\n  {"name": "refresh_token", "value": "SECRETX"},\n  {"name": "ok", "value": "fine"}\n]',
        'Body: \n \n [{"key": "password", "body": "SECRETX"}]',
        'Body:\n{\n  "code_verifier": "SECRETX"\n',  # malformed: the line guard still masks it
        'Body:\n\n{"code_verifier": "SECRETX", "x": ',
        'Body:\n[ {"code": "SECRETX" ',
    ],
)
def test_labelled_json_after_whitespace_or_blank_lines_is_masked(text) -> None:
    assert "SECRETX" not in str(redact_approval(text))


def test_labelled_json_whitespace_scan_is_linear() -> None:
    import time

    start = time.monotonic()
    redact_approval("Body:" + "\n" * 20_000 + "x")
    redact_approval("a:" * 10_000 + "\n" * 10_000)
    assert time.monotonic() - start < 10


def test_many_malformed_labelled_rows_fail_closed_in_bounded_time() -> None:
    import time

    start = time.monotonic()
    shown = redact_approval('k: {"a": 1,\n' * 20_000)
    assert time.monotonic() - start < 10
    assert shown == "[redacted: line contains a credential field]"


_R3_REPROS = [
    'Request body:\n\n[\n  {"name": "refresh_token",\n   "value": "SECRETX"}\n]',  # multiword label + blank line
    'Body: {"items": [{"name": "refresh_token", "value": "SECRETX"}',  # truncated, never closes
    'Body: [["refresh_token", "SECRETX"]]',  # array pair
    'we will send {"password": "SECRETX"} to the server',  # JSON in prose, no label
    'x [["a", 1], [["code_verifier", "SECRETX"]]]',  # nested array of pairs
    'Request body\n{"refresh_token":\n"SECRETX"',  # truncated, key and value on separate lines
]


@pytest.mark.parametrize("text", _R3_REPROS)
def test_json_anywhere_and_truncated_json_never_show_a_credential(text) -> None:
    assert "SECRETX" not in redact_approval(text)


def test_clean_json_stays_readable() -> None:
    for text in ('Body: {"statusCode": 200, "items": [1, 2], "note": "héllo"}', 'see [1, 2] and {"a": {"b": [true]}}', 'a [b'):
        assert redact_approval(text) == text


@pytest.mark.parametrize("text", ['Body: {"device_code":"SECRETX"}', 'Body: {"device_code":"SECRETX"', "device_code=SECRETX", "device-code: SECRETX"])
def test_device_code_is_a_credential(text) -> None:
    assert "SECRETX" not in str(redact_approval(text))


def test_guard_masks_a_whole_multiline_block_after_a_credential_label() -> None:
    shown = redact_approval('refresh_token:\n[\n  "SECRETX",\n  ["SECRETY"]\n]\nafter')
    assert "SECRETX" not in shown and "SECRETY" not in shown and shown.endswith("\nafter")
    assert "SECRETX" not in redact_approval("password=\n{\n  \"a\": \"SECRETX\"\n")  # unclosed: masks to the end
