# coco-cli

Terminal client for Coco, the GTM co-worker. Talks to the Coco backend over the same `/ws` protocol as the web app.

## Install

```bash
uv tool install git+https://github.com/cocogtm/coco-cli@<tag>
```

## Commands (planned)

- `coco login` / `coco logout` / `coco whoami` - browser PKCE login, revoke, identity
- `coco` - streaming chat REPL (`/new`, `/open <id>`, Ctrl-C cancels a turn; `--conversation <id>`)
- `coco open <page>` - open a Coco page in the browser (same-origin app paths only)

Credentials live in `~/.config/coco/credentials.json` (mode 0600); the access token is held in memory only.

## Develop

```bash
uv sync && uv run ruff check . && uv run pytest -q
```
