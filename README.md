# coco-cli

Terminal client for Coco, the GTM co-worker. Talks to the Coco backend over the same `/ws` protocol as the web app.

## Install

```bash
uv tool install git+https://github.com/cocogtm/coco-cli@<tag>
```

## Commands

- `coco login [--no-browser]` / `coco logout` / `coco whoami` - browser PKCE login, revoke, identity
- `coco` - streaming chat REPL (`/new`, `/open <id>`, `/mode ask|autonomous`, `/attach [path]`, `/quit`; Ctrl-C cancels a turn; `--conversation <id>`). Approvals, choices, text questions and strategy cards are answered in the terminal on a TTY.
- `coco open <page>` - open a Coco page in the browser (same-origin app paths only)
- `coco strategies list [--status --include-archived] | show <id> | pause <id> [--reason --note] | resume <id> [--note] | run <id>`
- `coco tasks list [--board-status --source --owner --urgency --query --scheduled] | show <ref> | create <title> [--description --urgency --due] | execute <ref>`
- `coco chats list [--limit --offset] | show <id> | delete <id>`

Read commands take `--json`; write commands take `--yes` (they prompt otherwise). Global flags: `--app`, `--conversation`.

Credentials live in `~/.config/coco/credentials.json` (mode 0600); the access token is held in memory only.

## Develop

```bash
uv sync && uv run ruff check . && uv run pytest -q
```
