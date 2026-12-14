# coco-cli

Terminal client for Coco, the GTM co-worker. Talks to the Coco backend over the same `/ws` protocol as the web app.

## Install

```bash
uv tool install joinco   # or: pipx install joinco (after the first PyPI release)
uv tool install git+https://github.com/cocogtm/coco-cli@v0.1.1   # fallback, from git
```

The PyPI package is `joinco`; the command is `coco`.

Upgrade: `uv tool upgrade joinco` / `pipx upgrade joinco`. Uninstall: `uv tool uninstall joinco` / `pipx uninstall joinco`.

## Commands

- `coco login [--no-browser]` / `coco logout` / `coco whoami` - browser PKCE login, revoke, identity (name, email, company)
- `coco` - streaming chat REPL (`/new`, `/open <id>`, `/mode ask|autonomous`, `/attach [path]`, `/stop-run`, `/quit`; Ctrl-C cancels a turn; global `--conversation <id>`). Approvals, choices, text questions and strategy cards, company-profile reviews and run approvals are answered in the terminal on a TTY. When an approval card cuts a long value, it says how many characters are hidden; answer `v` to see the full text before you decide.
- `coco open <page>` - open a Coco page in the browser (same-origin app paths only)
- `coco strategies list [--status <status>] [--include-archived] | show <id> | pause <id> [--reason <text>] [--note <text>] | resume <id> [--note <text>] | run <id>`
- `coco tasks list [--board-status <s>]... [--source <s>]... [--owner <o>] [--urgency <u>] [--query <text>] [--scheduled] | show <ref> | create <title> [--description <text>] [--urgency <u>] [--due <date>] | execute <ref>`
- `coco chats list [--limit <n>] [--offset <n>] | show <id> | delete <id>`

Read commands take `--json`; write commands prompt for confirmation; `--yes` skips the prompt only when stdin is not a terminal (on a terminal it always prompts). Global flags: `--app <url>`, `--conversation <id>`.

Credentials live in `~/.config/coco/credentials.json` (mode 0600); the access token is held in memory only.

## Develop

```bash
uv sync && uv run ruff check . && uv run pytest -q
```

## License

MIT. See [LICENSE](LICENSE).
