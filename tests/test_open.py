"""Same-origin page aliases and browser open."""

import pytest

from coco.openpage import ALIASES, open_page, resolve


def test_resolve_aliases_and_open_page(capsys) -> None:
    assert resolve("tasks") == "/tasks"
    assert ALIASES["tasks"] == "/tasks"
    for name, path in ALIASES.items():
        assert path == f"/{name}"
        assert resolve(name) == path
    assert resolve("/chats/abc?x=1") == "/chats/abc?x=1"

    rejected = (
        "//evil.com",
        "/\\evil",
        "https://evil.com",
        "evil",
        "/a\nb",
        "",
        "javascript:alert(1)",
        "/a\x7fb",
    )
    for bad in rejected:
        with pytest.raises(ValueError):
            resolve(bad)

    calls: list[str] = []

    def opener(url: str) -> bool:
        calls.append(url)
        return False

    app = "https://app.example"
    assert open_page(app, "//evil.com", opener=opener) == 5
    assert calls == []
    assert open_page(app, "tasks", opener=opener) == 0
    assert calls == [f"{app}/tasks"]
    assert f"{app}/tasks" in capsys.readouterr().out
