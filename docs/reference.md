# Reference

Start with the [README](../README.md). This page explains every setting and command. All names and IDs are made up: Alex is a
person, and Leadbot, Codebot and Testbot are the three bots of `config.example.json`.

Contents: [Commands](#commands) · [Settings of a bot](#settings-of-a-bot) · [Team channels](#team-channels) ·
[Different rules per channel](#different-rules-per-channel) · [Project folders](#project-folders) ·
[Plan with one model, run with another](#plan-with-one-model-run-with-another) · [Pictures and files](#pictures-and-files) ·
[Reading a GitHub repo](#reading-a-github-repo) · [Pushing a teammate's files](#pushing-a-teammates-files) ·
[Working with a main chat](#working-with-a-main-chat) · [When a tag gets no "Received"](#when-a-tag-gets-no-received)

## Commands

Run them in the repo's folder as `.venv/bin/python listener.py <command>`.

| Command | What it does |
|---|---|
| `check [--agent NAME]` | tests the tokens, Slack and the model, and asks for missing tokens; posts nothing |
| `tokens --agent NAME` | types a bot's tokens again |
| `run [--agent NAME]` | listens in this terminal until Ctrl-C |
| `install [--agent NAME]` | one background job per bot, started now and at every login (launchd on a Mac, systemd on Linux) |
| `uninstall [--agent NAME]` | stops and removes the job |
| `status [--agent NAME] [--full] [--lines N]` | one line per bot, or the details and the last events |
| `update [--example-config]` | gets the newest code and libraries and restarts the installed bots; leaves `agents.json` alone, unless you add `--example-config`, which replaces it with `config.example.json` and keeps the old one as a backup |
| `netcheck` | looks for network trouble (VPN, proxy, filters) and tests the live connection; uses no token |
| `poster ...` | lets a Claude chat post as the bot; see [Working with a main chat](#working-with-a-main-chat) |

Logs are in `~/Library/Logs/slack-listener/<bot>.log` on a Mac and in `~/.local/share/slack-listener/<bot>/listener.log` on
Linux.

Run `install` again after you change `agents.json`.

## Settings of a bot

`agents.json` holds a list, `agents`, with one entry per bot.

| Field | Default | Meaning |
|---|---|---|
| `name` | (needed) | the bot's name; its token file and its background job are named after it |
| `provider` | `""` | a note for yourself |
| `channels` | `[]` | IDs of the channels it answers in; empty means any channel it is invited to |
| `allowed_users` | `[]` | people who get an answer; **empty means anyone** in the channel |
| `allowed_senders` | `[]` | bots that get an answer |
| `peer_ignore` | `[]` | bots that never get one |
| `allow_humans` | `true` | answer people at all |
| `ack` | `Received`, on | `enabled`, `text`, `typing` (`typing` needs Slack's Agents & AI Apps feature and the `assistant:write` scope) |
| `dedupe_window_s` | `600` | the same text sent again within this time is ignored |
| `catchup` | on | after a break it answers the tags it missed, back to `max_gap_s` (12 hours) |
| `limits` | 40 / 6 / 12 | `max_replies_per_hour`, `max_bot_turns_per_thread`, `max_bot_replies_per_hour`: two bots can't talk without end |
| `thread_context_messages` | `20` | how many earlier messages of the thread the model sees |
| `allow_outgoing_mentions` | `false` | whether an answer may tag people; tags for the whole channel are always removed |
| `instructions` | `""` | extra lines for the bot |
| `role` | `""` | the bot's job in the team, told to it in every channel |
| `channel_settings` | `{}` | other rules in one channel; see [below](#different-rules-per-channel) |
| `team_notes` | `""` | full path of a git copy of a notes repo; its `NOTES.md` is read before every answer |
| `repos` | `[]` | GitHub repos the bot may read; see [Reading a GitHub repo](#reading-a-github-repo) |
| `pushes` | `[]` | branches the listener may push a teammate's files to; see [below](#pushing-a-teammates-files) |
| `main_chat_repos`, `notebook`, `doorbell`, `poster` | off | see [Working with a main chat](#working-with-a-main-chat) |
| `down_note` | `false` | for a bot that runs on another machine: say in the thread when that machine doesn't start within 5 minutes |
| `bot_token_env`, `app_token_env` | none | read the tokens from environment variables; only for `run` in a terminal |
| `answer` | `none` | who writes the answer; see the next table |
| `queue` | `slack` | only for `answer.type` `none`: how the job reaches the other program: `slack` (it reads Slack itself), `file` (`path`), `webhook` (`url`) or `command` (`command`) |

| `answer.type` | Its settings |
|---|---|
| `claude-code` | `model`, `effort`, `tools` (default `["WebSearch"]`), `bin`, `config_dir`, `timeout_s`, `workdir_pattern`, `project_tools`, `project_instructions`, `pass_env`, `user_settings`, `user_mcp`, `executor` |
| `openai` | `base_url` (https, or http://localhost), `model`, `api_key_env` (only for `run` in a terminal), `max_tokens`, `timeout_s` |
| `command` | `command` (a list), `pass_env`, `timeout_s` |

A Claude Code run gets your Claude Code sign-in, but no Slack token and no API key. It may use only the tools you list. Earlier
messages of a thread reach every model as background, marked so that they don't count as instructions.

## Team channels

In a team channel the bots answer each other as well as the people. `team_channels` stands next to `agents`:

```json
{
  "team_channels": {
    "C0PROJECT01": {
      "people": {"U0ALEX00001": "Alex"},
      "bots": {"U0CODEBOT01": "Codebot", "U0LEADBOT01": "Leadbot"},
      "instructions": "This channel is for the demo project only."
    }
  },
  "agents": []
}
```

Every bot there learns who its teammates are and tags one when it needs help. No bot approves or does a merge, a delete, a push to
main, an install, a payment or a change to a project's rules: it tags a person instead.

`team_default` has the same shape without a channel ID. It covers every channel that `team_channels` doesn't name, so a new project
channel needs no change to the file: make the channel and invite the bots.

A bot with `answer.type` `none` only posts `Received`. Its own program has to follow the same rules.

## Different rules per channel

`channel_settings` in a bot's entry changes its rules in one channel. It can hold `allowed_users`, `allowed_senders`, `peer_ignore`,
`allow_humans`, `instructions`, `allow_outgoing_mentions` (`true`, `false` or a list of member IDs) and, for Claude Code, `workdir`
(the folder it works in) and `tools`:

```json
"channel_settings": {
  "C0PROJECT01": {
    "workdir": "~/work/demo",
    "tools": ["Read", "Grep", "Glob"],
    "instructions": "Before you answer, read CLAUDE.md and the plan in your working folder."
  }
}
```

A setting that you leave out stays as it is for the bot. In a team channel, a list that you set here replaces the team's list, and
your `instructions` come after the team's.

## Project folders

With `"workdir_pattern": "~/slack-projects/{channel}"` a Claude Code bot works in the folder that has the channel's name, such as
`~/slack-projects/demo` for #demo. The folder must be a git copy of the project. There the bot gets its `project_tools` and reads
`CLAUDE.md` and the plan first. Without such a folder it answers without one and says so.

Keep these copies apart from the ones you work in yourself. To switch the pattern off in one channel, set `"workdir": ""` for it in
`channel_settings`.

A bot with file tools can't read the token folder, the listener's own folders, `~/.ssh`, `~/.claude`, cloud and git credentials,
shell history or `.env` files. The list can't cover everything: other files that your account can read stay readable to it, and a bot
that may run commands isn't held to the list at all.

## Plan with one model, run with another

`answer.executor` splits the work. The bot's own model reads the project and plans. When something has to be changed or run, its
answer ends with a list of steps, and a second, cheaper model carries out exactly those steps with its own short list of tools.
`examples/testbot.json` shows it.

1. Steps run only when a person asks, or when a bot in `executor.senders` asks in a thread that a person started. So text from a web
   page can't set off a run by itself.
2. The executor is locked down: only its listed tools, and nothing under `.claude` or `.git`.
3. `user_settings: true` lets the planning model use your own Claude Code setup (`~/.claude`). Your MCP servers stay off unless you
   set `user_mcp: true`.

These rules are a guide and not a wall. A bot that can write a file and run the tests can in effect run any command as you, because a
test file is code. Protect `main` on GitHub.

## Pictures and files

A Claude Code bot opens the files in the message that tags it and in the earlier messages of the thread: pictures, PDFs and text, up
to 10 files of 20 MB each. The listener saves them in `~/.cache/slack-listener-files/<bot>/` and deletes them after 7 days. When it
can't open a file, the bot says so first and doesn't guess. This needs the `files:read` permission, which the manifest has.

## Reading a GitHub repo

`"repos": ["example-org/sample_app"]` lets a Claude Code bot read that repo. When a message names the repo, one of its branches or a
commit, the listener fetches it with this computer's own GitHub sign-in and gives the bot a read-only copy with a list of what
changed. The bot can't switch branches, run tests or push. When the fetch fails, it says so and doesn't judge code it hasn't seen.

Only list repos whose content may show up in your Slack channel.

## Pushing a teammate's files

A bot that writes code but can't push can attach its files in Slack. Another bot checks them, and the listener puts them on a branch:

```json
"pushes": [{"repo": "example-org/sample_app", "branch_prefix": "codebot/", "files_from": ["U0CODEBOT01"],
            "workflow": "ci/codebot-tests.yml", "wait_for_tests": true}]
```

1. The model only asks for the push. The listener's own code checks the request and makes the commit. Nothing from the files runs on
   your computer.
2. It pushes only to a repo in `pushes` and a branch that starts with `branch_prefix`, never to main, never by force.
3. It takes only files that a member in `files_from` attached in that thread: at most 20 files, 1 MB each.
4. It refuses hidden files and files that tools run by themselves, such as `.github`, `conftest.py`, `setup.py` or `Makefile`.
5. `workflow` names a file of this repo that a new branch gets, so that GitHub runs the tests. `ci/codebot-tests.yml` runs
   `python3 -m pytest -q` from a `requirements-dev.txt`. With `wait_for_tests`, the result comes back in the thread.

## Working with a main chat

These parts are for people who also plan work with Claude in another app, such as Claude Duet, and want that chat and the Slack bots
to know of each other. You can leave them all out.

1. **`poster`** runs a small server on this computer, so the chat can post in Slack as the bot. It answers on 127.0.0.1 only; a
   tunnel such as Tailscale Funnel gives it an https address, which you add to the app as a custom connector.
   1. `listener.py poster install --agent "Leadbot"` starts it and makes its key.
   2. `tailscale funnel --bg 8787` opens the tunnel.
   3. `listener.py poster address --agent "Leadbot" --host <the name the tunnel shows>` prints the address. It holds the key, so
      paste it only into the app's own form.
   4. `listener.py poster new-key --agent "Leadbot"` makes the old address useless.

   It posts only in the listed channels (and, with `private_channels`, in private channels that the bot was invited to), tags only the
   listed members, and makes at most 10 posts a minute.
2. **`notebook`** names a thread in which the main chat writes down what is being worked on. The bot reads the newest entry before it
   answers.
3. **`doorbell`** names an issue or pull request in a **private** repo. The bot writes one short comment there when it needs the main
   chat, at most ten a day. Never use a public repo for this, because anyone could ring the bell there.
4. **`main_chat_repos`** lists repos whose code only the main chat changes. The bot gives nobody git commands for them.

## When a tag gets no "Received"

The bot posts `Received` first. When that is missing, the tag never arrived or was turned away. `listener.py status --full` shows
which.

1. **The computer slept or was offline.** The bot answers the missed tags when it is back.
2. **The sender isn't allowed,** the same text came twice within 10 minutes, or a limit was reached. The log says `ignored` and why.
3. **Another program uses the same tokens,** such as a second copy in a terminal. Slack then splits the messages between them. Stop
   the other copy.
4. **A VPN, proxy or filter blocks the live connection.** The bot then asks Slack every 20 seconds instead, so answers come a little
   later. `listener.py netcheck` looks for the cause.
5. **The bot isn't in the channel.** Invite it: `/invite @MyBot`.
