# coco-cli

Terminal client for Coco, the GTM co-worker. Talks to the Coco backend over the same `/ws` protocol as the web app.

## Install

```bash
uv tool install joinco   # or: pipx install joinco
uv tool install git+https://github.com/cocogtm/coco-cli@v0.1.4   # fallback, from git
```

The PyPI package is `joinco`; the command is `coco`.

Upgrade: `uv tool upgrade joinco` / `pipx upgrade joinco`. Uninstall: `uv tool uninstall joinco` / `pipx uninstall joinco`.

## First start

1. Run `coco login`. The browser opens; sign in there.
2. Run `coco`. A new user first gets the setup questions of the web app (the onboarding). Answer them in the terminal:
   - a choice: type its number;
   - several choices: type the numbers, for example `1,3`, then the number of the main one when the card asks for it;
   - a form: type each value; Enter skips a field that is optional;
   - the CRM: HubSpot or Salesforce open the sign-in page in the browser (the link is also printed), and the CLI waits until the connection works. Coco CRM is set up at once. Skip makes no CRM call.

   Each question shows `SETUP  question <n>`. The setup ends with `Onboarding complete` and the choice of a first strategy; press Enter to skip that choice, and type `/strategies` to see it again. Then the chat opens. Ctrl-C pauses the setup; type `continue onboarding` at `>` to go on. The admin of a new company workspace first fills in the company form of `/company-setup` (name, website, goal, then a review of what Coco read on the website).
3. Without a terminal (`coco ask`, a pipe) the CLI answers no setup question. It says so and prints the web link; `coco ask` then exits with 7.

## Commands

- `coco login [--no-browser]` / `coco logout` / `coco whoami [--json]` - browser PKCE login, revoke, identity (name, email, company, workspace)
- `coco workspace list [--json] | switch <name> [--json]` - your workspaces, and the one that the CLI works in
  - `list` marks the active workspace with `*` and shows the id, the name, the company and your role. `switch` takes the name in any letter case, or the id or its first characters (at least 4).
  - The choice is stored with your login: it stays after a restart and after each token refresh. `coco login` starts again in the workspace that you sign in to.
  - A chat that is open in another terminal keeps its workspace. Links open the web app in the workspace that is active in the browser, which can be another one.
  - If you lose the access to the workspace, the CLI says so and goes back to the workspace of your login. The command or message that was meant for the lost workspace is not sent.
  - If the server cannot open the workspace at the moment, the command fails. It never runs in another workspace.
- `coco` - streaming chat REPL (`/help`, `/new`, `/chats`, `/open [<id>]`, `/mode [safe|ask|autonomous]`, `/model [<name or id>|default]`, `/attach [path|--library|--clear]`, `/download [number|name]`, `/review`, `/credits`, `/retry`, `/stop-run`, `/strategies`, `/quit`; Ctrl-C cancels a turn; global `--conversation <id>`, `--model <name>`, `--strategy <id>`). Approvals, choices, text questions and strategy cards, company-profile reviews and run approvals are answered in the terminal on a TTY.
  - On a terminal, Coco's answer is formatted line by line: words wrap at the terminal width, and bold, headings, lists and code get terminal styles. A table that is too wide prints as `label: value` rows. Piped output, `coco ask`, `NO_COLOR` and `TERM=dumb` keep the plain text that Coco sent.
  - `/help` prints the chat commands, the keys and the words for Coco. It sends nothing and costs nothing.
  - A line that starts with `/` is a command and is never sent to Coco. For a typing error such as `/moed ask`, the CLI names the nearest command, or `/help`. A command that takes no text, such as `/new`, does not run when text follows it. Two exceptions are sent as a message: `/strategy`, `/research` and `/clear`, as in the web app, and a first word with a second `/` in it, such as `/Users/me/file.csv please read` or `/api/v1 gives 500`. To send other text that starts with `/`, put a word before it. Piped input follows the same rule.
  - On a terminal, the first line shows your company and your workspace (as in `coco whoami`), the mode, and `type /help`. With `--conversation` it has no company.
  - A session that waits at `>` does not renew its login by itself. When the login token expires, or the server closes the connection after 30 minutes without use, the CLI says nothing; your next message connects again. A revoke from the web app still ends the session at once (exit code 2).
  - At the start, `coco` waits at most about 5 seconds for Coco (the onboarding check and the connection together). When Coco is slow or cannot be reached, the CLI prints one line about it (such as `connection timed out`) and shows `>` anyway; your first message connects again. Ctrl-C during this wait also shows `>` at once (no exit code 130); your first message then connects.
  - `/attach <file.csv>` adds a CSV file of this computer to the next message. `/attach --library` lists the CSV files that are in Coco already; type a number to add one, or press Enter to cancel. Without a terminal it only prints the list. `/attach --clear` removes the added files, and deletes the ones that `/attach <file.csv>` uploaded for this message; a file from the library, or one that an earlier message has, stays in Coco. The same file is uploaded once in a session. `/attach` alone lists the files that wait for the next message, or says how to use it.
  - After `File ready`, `/download` saves the last file that Coco made in this chat in the current folder, and says where it is. `/download 2` or `/download leads.csv` saves another file of the chat. This also works after `/open`. The rules are those of `coco files download` below. Ctrl-C stops the download, not the session.
  - When an approval card cuts a long value, it says how many characters are hidden. Answer `v` to see the full text before you decide.
  - A write in another tool, for example the CRM, waits 45 seconds for your answer. The card shows this limit. After that the request expires and does not run.
  - What you can answer on the other cards:

    | Card | Answers |
    |---|---|
    | Strategy draft that repeats (it has a schedule) | `r` run now, `m` monitor, `l` later. `l` puts the draft away, like "Not now" in the web app. |
    | Other strategy draft | `y` approve, `n` no. |
    | Run | `a` approve, `e` lower the limits, `d` deny. |
    | Question | A number from the list, your own words, or `/skip`. A number that is not in the list is asked again. |

    On a strategy draft you can add a note to each answer, for example `y keep it short`. After you approve a run, the CLI starts it once, when the current turn ends. It does not start the run if you cancel that turn, or if the server does not show the run as active; the CLI then says so.
  - `/review` shows the beliefs and the meta proposals that wait for your answer, one after the other: what Coco believes or proposes, the present value, and where it comes from.

    | Answer | What it does |
    |---|---|
    | `c` (belief) or `a` (meta proposal) | Confirm or approve it. |
    | `r` | Reject it; nothing changes. |
    | `e` | Type a new statement or value. It is saved only when you then confirm or approve. An autonomy level cannot be changed here. |
    | `s` | Skip it; it stays open. |
    | `q` | Stop; the other reviews stay open. |
    | `v` | Show the full text, when a value is cut. |

    At the start and after `/new`, one line says how many reviews wait, and how many other items `coco pending list` shows. Without such items there is no line. A review that Coco sends during a turn is asked after the answer of that turn. If a save fails, the CLI says `not saved` and the review does not count as answered. Without a terminal, the CLI prints the web link.
  - `/open <id>` and `--conversation <id>` print the last 10 messages of the chat and its `web:` link; `coco chats show <id>` prints all of them. If the history cannot be loaded (or Ctrl-C stops the load), the chat still opens.
  - `/chats`, or `/open` without an id, lists the 10 most recent chats; type a number to open one, or press Enter to cancel. Without a terminal it only prints the list.
  - The mode says what Coco may do without a question. `coco`, `/new`, `/open` and `/mode` show the mode and where it comes from, for example `mode: autonomous (account default)`.

    | Mode | What it means |
    |---|---|
    | `safe` | Research and drafts only; Coco asks before external actions. |
    | `ask` | Coco asks before actions that write. |
    | `autonomous` | CRM updates, lists, notes and drafts run without asking; sending or launching outreach still asks. |

    `/mode <value>` saves the mode for the open chat at once. A new chat gets it with its first message, and `/new` keeps it. `/open` uses the mode of the opened chat. In Safe and Ask, each message also saves the shown mode for its chat, so a change of the account default does not make that chat less strict. If the server does not answer, the CLI shows `mode: unknown` and the reason; the chat still works in the mode that the server has. Without a terminal, the mode goes to stderr.
  - `/model` lists the models with the names, groups and order of the web app, and marks the active one with `*`. A locked model shows the reason of the server. `/model <name or id>` sets a model for your next messages, in any letter case; `coco --model <name or id>` does this at the start. `/model default` removes your choice: Coco then uses the model saved with the chat, or your default.
    - Without a choice the CLI sends no model, as the web app: Coco uses the model saved with the chat, or your default. `/new` keeps your choice. `/open` drops it, and the opened chat uses its own saved model.
    - An unknown or locked model changes nothing. If the server refuses the model of a message, the CLI says that the message was not sent, goes back to the model before it, and does not send the message again by itself.
    - Without a terminal, a wrong `--model` or a refused model ends the run with code 1, so that no message goes to another model.
  - `coco --strategy <id>` starts a chat about one strategy; `<id>` can be its first characters (at least 4). The start line names the strategy, and each message of the chat carries it. An unknown or archived strategy, or one of another user, gives an error and no chat. `/new` and `/open` drop the strategy. With `--conversation <id>` you continue an existing chat about the strategy.
  - Keys on a terminal:

    | Key | What it does |
    |---|---|
    | Enter | Send the message, or answer the question. |
    | `\` then Enter, or Alt+Enter | Start a new line in the message. `\` then Enter always works. On a Mac, Alt+Enter is Option+Enter, and it starts a new line only when the terminal sends Option as Meta: in Terminal.app turn on "Use Option as Meta key" (Settings, Profiles, Keyboard); in iTerm2 set the Option key to "Esc+" (Settings, Profiles, Keys). Without this setting, Option+Enter can send the message. |
    | Left, Right, Home, End, Backspace, Delete | Move and correct. |
    | Up, Down | Move between the lines of a message, then through the messages and commands of this session. |
    | Ctrl-C | End the session at `> ` and at the chat list; cancel the turn while Coco works or asks (your next message stays in the same chat; if the server did not give the id of a new chat yet, the CLI says that a new chat starts); stop `/review`, `/download` and `/attach --library`. |
    | Ctrl-D on an empty line | End the session at `> `; close the chat list; cancel the turn at a question; stop `/review`, `/download` and `/attach --library`. |

    A pasted text with several lines is one message, and only Enter sends it. Text that you type or paste before a question appears never answers it. The history is not saved to disk, and answers to questions are not in it. With piped input, with `TERM=dumb` or when the output goes to a file, there is no editor: each line is one message. With piped input the CLI writes no `> ` prompt, so stdout has only the text of Coco. For one message from a script, use `coco ask`.
  - If Coco cannot find the open chat any more, the CLI says that your message was not sent, and the next message starts a new chat. A mode that you chose with `/mode` stays, and attached files stay ready.
  - `/credits` shows your balance and the billing link. Below 100 and below 25 credits the CLI prints one warning line at the start of a chat, and after a turn that crosses a limit.
  - `/retry` runs a failed or paused turn again, with the same text, files, mode, model and strategy, and not as a second message. The CLI names `/retry` only when the server allows it. A new message, `/new`, `/open` or a new connection ends this. A turn that already changed something cannot be retried. A turn that stopped because of low credits continues only when your balance is high enough; the CLI checks this. Without a terminal, nothing is retried by itself.
  - A tool line starts with `ok`, `failed`, `not run` (with the reason), `waiting` (for your approval) or `unclear` (the result is not readable).
  - An unknown id gives `no such chat` and the current chat stays open. `coco --conversation <unknown id>` starts a new chat on a terminal and exits with code 1 without one.
- `coco ask [<question>] [--conversation <id>] [--mode safe|ask|autonomous] [--attach <file.csv>]... [--json]` - one message from a script: the CLI sends it, prints only the answer on stdout and ends
  - Without `<question>`, the CLI reads stdin to its end. All lines are one message: `git log -5 | coco ask`. Without a question there is no message, and the exit code is 64.
  - The mode line, the web link, tool lines and errors go to stderr. `--json` prints `answer`, `conversationId`, `files` (what Coco made, with `fileId`) and `status` (`complete`, `error`, `stopped` or `refused`). When no message was sent, for example without a login, there is no JSON.
  - `--conversation` continues a chat; the global `coco --conversation <id> ask ...`, `--model` and `--strategy` also work. An unknown chat sends nothing. `--mode` sets the mode of the message; with `--conversation` it is saved for the chat, as `/mode`. If the CLI cannot set the mode or attach a file, it sends nothing.
  - `coco ask` never answers a card, also on a terminal. It refuses a write approval and the answer goes on. A question for a person (a choice, a text question, a run approval, a site check) stops the answer. In both cases the CLI prints the web link and the exit code is 7. Ctrl-C stops the answer (exit code 130).
- `coco credits [--json]` - credit balance and billing link; `--json` also has the last 10 transactions
- `coco open <page>` - open a Coco page in the browser (same-origin app paths only): `coco`, `chats`, `tasks`, `runs`, `dashboard`, `assets`, `insights`, `strategies`, `skills`, `integrations`, `account`, `marketplace`, `members`, `relationships`, `notifications`, or a path such as `/strategies/<id>`. An unknown page lists these names.
- `coco open crm` - open your CRM / Database, signed in. The CLI asks the server for a sign-in link and opens it in the browser. The link is valid for 8 hours and works like a password, so the CLI does not print it. Only when no browser opens, the CLI prints the link with one warning line. CRM / Database must be connected first: `coco integrations connect crm`.
- `coco strategies list [--status <status>] [--include-archived] | show <id> [--full] | runs <id> [--limit <n>] [--offset <n>] | versions <id> | run <id> | pause <id> [--reason <text>] [--note <text>] | resume <id> [--note <text>] | stop <id> | schedule <id> [--cron <expression>] [--scheduled-actions on|off] | rename <id> <name> | duplicate <id> | archive <id> | unarchive <id> | restore <id> <version>`
  - `<id>` is the id that `list` shows, or its first characters (at least 4). When several strategies match, the CLI lists them and changes nothing.
  - Each command that changes something names the strategy in its question. The CLI offers the same actions for a status as the web app:

    | Status | Commands |
    |---|---|
    | `pending_approval` (a draft) | `run`, `restore` |
    | `monitored` | `run`, `pause`, `stop`, `schedule` |
    | `paused` | `resume`, `stop` |
    | each status | `rename`, `duplicate`, `archive` |
    | archived | only `unarchive` and `duplicate` |

  - `run` on a draft also approves the draft, and the question says so. The CLI approves a draft only after this question in a terminal: without a terminal it refuses, also with `--yes`.
  - `stop` cannot be undone. `archive` stops the scheduled runs until you `unarchive` the strategy.
  - `show` prints the plan as on the strategy card of the chat. It says what is cut or not shown; `--full` prints each field.
  - `schedule <id>` shows the schedule. `--cron '0 9 * * 1-5'` changes it; the time zone stays the same. `--scheduled-actions on` lets scheduled runs take the steps that the policy permits; `off` only monitors. If the strategy changed in the meantime, nothing is saved and the CLI says so.
- `coco shares list [--json] | create <strategy id> [--uses <n>] [--expires <date>] [--yes] [--json] | revoke <id> [--yes] [--json] | accept <link> [--again] [--yes] [--json]` - links with which others copy a strategy to their own workspace
  - `create` asks first and then prints only the link. The server shows the link once. Without options it permits 5 copies and has no end date, as in the web dialog. `--expires` is the last day of the link in UTC. Only a draft with steps can be shared. When your plan does not include share links, the CLI says so and prints the billing page.
  - `list` shows the id, the state (`active`, `ended`, `used up`, `revoked`), the uses, the end, the kind and the name. `revoke` ends a link; copies that exist stay.
  - `accept` shows the owner, the content and the tools that it needs, then asks. The copy is a private draft. The same command again makes no second copy; `--again` makes one. The CLI opens only links of the server that it is signed in to.
- `coco tasks list [--board-status <s>]... [--source <s>]... [--owner <o>] [--urgency <u>] [--query <text>] [--scheduled] | show <ref> | runs <ref> [<run>] [--follow] | create <title> [--description <text>] [--urgency <u>] [--due <date>] [--impact <0-100>] [--effort S|M|L|XL] [--repeat <when>] [--timezone <zone>] | execute <ref> | done <ref> | decline <ref> | owner <ref> coco|user | pause <ref> | resume <ref> | delete <ref>`
  - `<ref>` is the ref that `list` shows, or the first characters of its id (at least 4). When several tasks match, the CLI lists them and changes nothing.
  - `--repeat` takes `daily`, `weekdays`, `weekly on Tue` or `monthly on 15`, each with an optional `at 14:30` (default 09:00). The time zone is UTC, as in the web app, unless you give `--timezone Europe/Berlin`.
  - `pause`, `resume` and `delete` are for your own repeating tasks, as in the web app. `delete` also removes the schedule and the run history and cannot be undone. `execute`, `done` and `decline` are for tasks that do not repeat. The CLI refuses `done`, `decline` and `pause` before the question when the status of the task does not permit them.
  - `show` also prints the last 5 runs with state, time and error. `runs <ref>` lists all runs of the task, newest first.
  - `runs <ref> <run>` prints the steps of one run, each with its result or error. `<run>` can be the first characters of the id (at least 4). A scheduled run has no steps on the server. A long value is cut, and the CLI says so; `--json` has all of it.
  - `--follow` prints each new step once and waits for the end of the run; without `<run>` it takes the newest one. A step of a strategy is printed when it has its result. Ctrl-C stops only the wait, not the run (exit code 130). The exit code is 0 when the run ended, also when it ended as failed; the last line says how it ended.
- `coco runs list [--kind strategy|play|cron] [--limit <n>] [--offset <n>]` - what ran: strategies, plays and scheduled jobs, newest first, as on the Runs page of the web app
  - Each line has the id, the state, the kind, the name, start, end, duration, the task, and the error when the run failed. `coco tasks runs <task> <id>` shows the steps. The CLI says when there are more runs. Times are in UTC.
- `coco pending list | show <id> | approve <id> | reject <id>` - what waits for your decision outside a chat ("Waiting on you" in the web app)
  - `list` shows the id, the kind, the age, the end time and the title. `<id>` can be its first characters (at least 4). When several items match, the CLI lists them and changes nothing.

    | Kind | `approve` | `reject` |
    |---|---|---|
    | strategy draft | Approves the draft and starts one run now. | Closes the draft; this cannot be undone. |
    | action approval (a step of a strategy run) | Records the approval. At present the server does not do the action after it, and the run ends as failed. | The run ends as failed. |
    | belief proposal, meta proposal | Confirms or applies it, as in `/review`. | Nothing changes. |
    | captured write (of a task) | Coco executes the write. | Coco does not make the change. |
    | paused strategy | Use `coco strategies resume <id>`. | - |
    | other kinds | Only in the web app; the CLI prints the link. | - |

  - `show` prints the full content and cuts nothing. If the server itself cut a value of a captured write, the CLI says so.
  - `approve` and `reject` print the same content and then always ask. Without a terminal the CLI refuses both, also with `--yes`.
  - The CLI reads the item again after your answer. If it changed or no longer waits, nothing is sent. If the server does not do what you said, the CLI shows the answer of the server and exits with code 1.
- `coco inbox [--archived] [--kind approval|completion|signal|alert|system]... [--limit <n>] [--json] | read <id> | archive <id> | read-all` - your notifications, as in the inbox of the web app
  - The list has the id, the kind, the age, `read` or `unread`, and the text, newest first. `completion` is a finished run. The server gives at most 100. The list changes nothing.
  - `read` shows one notification with its web link and marks it read. `archive` also marks it read; the server has no way to bring it back from the archive. `read-all` leaves out the archived ones. These commands do not ask first, as in the web app.
  - `<id>` can be its first characters (at least 4). To decide what waits for you, use `coco pending`.
- `coco chats list [--limit <n>] [--offset <n>] | show <id> | delete <id>`
- `coco actions list [--limit <n>] [--json] | undo <id> [--yes] [--json]` - what Coco did without a question in Autonomous mode, and the undo button of the web app
  - `list` shows the id, the state, the age, the tool and the text, newest first; the server gives at most 100. The states: `can undo`, `no undo`, `undone`, `failed`, and `not done` when Coco decided against the action.
  - `undo` names the action and asks first. The server then reverses it in the connected tool, for example it deletes the Gmail draft. It refuses when the record changed after the action, or when the undo is too old; the CLI prints its reason. After a timeout, `coco actions list` shows if the action is undone.
- `coco beliefs list [--pending] [--json] | confirm <id> | reject <id>` - what Coco learned from your runs and uses
  - `list` shows the active beliefs with their confidence and evidence. `--pending` shows the beliefs that wait for your answer; `coco pending list` and `/review` in a chat have them too.
  - `confirm` and `reject` show the belief with its evidence and ask first. They work only in a terminal, as `coco pending`. To change the text of a belief before you confirm it, use `/review` in a chat.
- `coco files list | download <id> [-o <path>] | rename <id> <name> | delete <id>`
  - `<id>` is the id that `list` shows, or its first characters (at least 4). When several files match, the CLI lists them and changes nothing.
  - `download` saves the file in the current folder under its name in Coco, without a path, control characters or a dot in front. `-o` gives another name or folder.
  - An existing file is replaced only after a question. Without a terminal the CLI refuses, and `-o` gives the file another name.
  - The file appears only when it is complete. Ctrl-C, a lost connection or a wrong size leaves no file.
  - `delete` removes the file from your workspace and cannot be undone.
- `coco skills show <name> [--json] | versions <name> [--json] | restore <name> <version> [--yes] [--json] | set <name> <field> <value> [--json]` - the skill page of the web app
  - `show` prints the text that Coco uses, your own values, and the values from your profile. `set` changes one of your own values; only you get it. The server cannot clear a value, so the CLI refuses an empty one.
  - `restore` asks first and works only for your own skills. Your values are kept.
- `coco marketplace search [<text>] [--kind skill|strategy] [--category <c>] [--tag <t>] [--official] [--sort installs|recent] [--limit <n>] [--cursor <c>] [--json] | show <id> [--json] | install <id> [--again] [--yes] [--json]`
  - `install` shows the listing and the tools that it needs, then asks. The same command again installs nothing a second time; `--again` makes another copy. To publish your own skill or strategy, use the web app: `coco open marketplace`.
- `coco integrations list | connect <name> | disconnect <name>` - the tools that Coco can use
  - `<name>` is the name that `list` shows first, or the display name, in any letter case. An unknown name lists the near ones.
  - `list` shows the name, the state, the display name, who can use the connection, and the reason when a tool needs attention. The states are those of the web app: `Working`, `Needs attention`, `Not connected`, and `Coming soon` for a tool that the server does not let you connect yet. `--json` has the same fields and nothing else of the server's answer.
  - `connect` prints the link of the connect page, opens it in the browser, and waits until the tool works, at most 10 minutes (then exit code 3). You sign in or type the key only in the browser. Ctrl-C ends the wait; you can still finish in the browser. Without a terminal it only prints the link.
  - `connect crm` (or `connect coco_crm`) connects CRM / Database without the browser when the server offers it as self-serve: the same as "Use CRM / Database" in the web app. The server creates your CRM account; you type no token. The CLI waits until the tool works, at most 1 minute (then exit code 3), and prints the CRM account and CRM tenant. If the server refuses, the CLI prints its reason and exits with code 1. When CRM / Database is not self-serve for your account, `connect crm` opens the connect page as for the other tools.
  - `disconnect` removes only your own connection. A connection that is shared with your workspace stays; the CLI prints the link to the web app.
  - When a tool in a chat needs a new sign-in, the CLI names the command after the turn, for example `coco integrations connect gmail`.
- `coco ai-accounts list [--json] | connect chatgpt | set-key openai|anthropic [--stdin] | remove chatgpt|openai|anthropic [--yes]` - your own AI accounts, as "Your personal account" on the AI accounts page of the web app
  - `list` shows the name for the commands, the account, its state and the last 4 characters of a key, with the words of the web page: `Connected · <label>`, `Not connected`, `Needs reconnect`, `Rate limited · until HH:MM` (local time), `Disabled by your admin` and `Not allowed for your workspace`. The CLI shows only the accounts that the workspace allows, and the ones that you still have. `--json` has the same fields.
  - `connect chatgpt` signs in with your ChatGPT account (device code). The CLI prints the code and the link to ChatGPT sign-in, opens the link in the browser, and waits until you approve, at most 15 minutes (then exit code 3). It opens and prints only an https link on `auth.openai.com`. Ctrl-C stops the wait (exit code 130); the account is then not connected. An expired code or a refusal prints the reason and exits with code 1. Without a terminal the browser does not open, but the CLI waits.
  - `set-key openai` and `set-key anthropic` ask for the key on the terminal and do not show it. The key is never an argument or an environment variable, and the CLI never prints it, also not in an error. A script pipes the key and adds `--stdin`; without a terminal and without `--stdin` the CLI refuses (exit code 64). The CLI sends the key once. A wrong key prints the reason, for example `That key was rejected by OpenAI.`
  - `remove` asks first. `--yes` skips the question only without a terminal.
  - After a connect, `/model` in a chat lists the models of your account under "Your accounts".
  - The AI accounts of the workspace, for all members, stay in the web app: only an admin changes them there (`coco open account`).
- `coco settings show [--json] | set mode safe|ask|autonomous [--yes] | set model <name or id>|default | set notifications [--email on|off] [--digest off|daily|weekly] [--dm on|off] [--quiet-hours <hours>|off] [--timezone <zone>]` - the defaults of your account, as on the Account page of the web app
  - `set mode` changes the mode of new chats and of chats without a mode of their own. `/mode` in a chat changes only that chat. The CLI asks before it sets `autonomous`, also when that is the mode already; it does not ask before the other changes.
  - `set model` takes the names and ids that `/model` lists in a chat. `default` goes back to the system default. A locked or unknown model changes nothing.
  - `set notifications` changes only the options that you name. `--quiet-hours 22-7` takes whole hours in the time zone of `--timezone`. Direct messages arrive only after you connect Slack or Telegram.

`coco --help` and `coco <command> --help` explain each command and option. On a terminal, an empty list prints one line, for example `no tasks found`; in a pipe it prints nothing.

Read commands take `--json`; write commands prompt for confirmation (`coco settings set` only before `autonomous`); `--yes` skips the prompt only when stdin is not a terminal (on a terminal it always prompts, except for `coco chats delete`), and never for `coco pending` or for `run` on a draft. Global flags: `--app <url>`, `--conversation <id>`, `--model <name>`, `--strategy <id>`.

Credentials live in `~/.config/coco/credentials.json` (mode 0600); the access token is held in memory only.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Done. For `coco ask`: the answer is complete. |
| `1` | Coco or the server gave an error, or the server refused the request. |
| `2` | Not signed in, or the login expired or was revoked. Run `coco login`. |
| `3` | A wait timed out. |
| `4` | The server sent an answer that the CLI cannot read. |
| `5` | A wrong value or setting: the app address, a page name, a file to attach. |
| `6` | `coco ask`: the answer stopped before its end (stopped in the web app, or the connection was lost). |
| `7` | `coco ask`: a card was refused, or it needs a person. The CLI prints the web link. |
| `64` | A wrong option or argument. Until version 0.1.1 this was `2`, the same code as "not signed in". |
| `130` | Ctrl-C. |

## Develop

```bash
uv sync && uv run ruff check . && uv run pytest -q
```

## License

MIT. See [LICENSE](LICENSE).
