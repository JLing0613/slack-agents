# slack-agents

Put an AI bot in your Slack channel. Tag it, and it answers in the thread.

The bot runs on your own computer, as a small program called `slack-listener`. It holds a line open to Slack, like a phone
that waits for a call, so you need no server and no public address. One program can run several bots, and each bot can use a
different model:

| `answer.type` | Who writes the answer | What it needs |
|---|---|---|
| `claude-code` | Claude Code on this computer, with your own sign-in | Claude Code, installed and signed in |
| `openai` | any service with an OpenAI-style API, or a local model in Ollama or LM Studio | the address, the model name and an API key (none for a local model) |
| `command` | any command-line tool that reads a question and prints an answer | the tool |
| `none` | another agent program of yours; the listener only says "Received" and can pass the job on | that program |

What it does for every tag:

1. It checks who sent the message. Strangers and unknown bots get no answer.
2. It posts `Received` in the thread, so you know that the bot heard you.
3. It asks the model and posts the answer in the same thread.

It also answers tags that came in while the computer slept, and it stops two bots from talking to each other without end.

## Start your first bot (about ten minutes)

You need a Mac or a Linux computer, Python 3.10 or newer, and a Slack workspace where you may add an app. The steps below use
Claude Code for the answers, so sign in to that first (`claude` in a terminal).

### 1. Make the Slack app

1. Open <https://api.slack.com/apps>, then **Create New App** > **From a manifest**, and pick your workspace.
2. Choose JSON, paste the text of [`slack-app-manifest.json`](slack-app-manifest.json), and create the app. To give the bot
   another name, change `MyBot` in the two places first.
3. **Install App** > **Install to Workspace**. Slack then shows the *Bot User OAuth Token* (`xoxb-...`). Keep the page open.
4. **Basic Information** > **App-Level Tokens** > **Generate Token and Scopes**: add `connections:write` and generate. This is
   the second token (`xapp-...`).
5. In Slack, invite the bot to a channel: `/invite @MyBot`.

A token is like a key to the bot. You type both in step 4 and never put them in a file here or in a chat.

### 2. Get the code

```bash
cd ~
git clone https://github.com/JLing0613/slack-agents.git
cd slack-agents
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp examples/simple.json agents.json
```

Keep the folder out of `Documents` on a Mac: macOS doesn't let background programs read there.

### 3. Fill in two IDs

Open `agents.json` and replace the two made-up IDs:

1. `channels`: open the channel's details in Slack. Its ID (`C...`) is at the bottom.
2. `allowed_users`: open your own profile > **⋯** > **Copy member ID** (`U...`). Only the people listed here get an answer.

`agents.json` stays on your computer: git ignores it.

### 4. Type the tokens and test

```bash
.venv/bin/python listener.py check --agent "MyBot"
```

It asks for the two tokens (you won't see them while you type), saves them in `~/.config/slack-listener/`, and tests them with
Slack and the model. It posts nothing.

### 5. Try it, then leave it running

```bash
.venv/bin/python listener.py run --agent "MyBot"
```

Tag the bot in your channel: `@MyBot hello`. You get `Received`, then the answer. Stop it with Ctrl-C. To keep it running in the
background, and after every restart of the computer:

```bash
.venv/bin/python listener.py install --agent "MyBot"
```

If the bot stays quiet, `.venv/bin/python listener.py status` says in one line what is wrong.

## Use another model

Only the `answer` part changes. For a service with an OpenAI-style API (`check` asks for the key):

```json
"answer": {"type": "openai", "base_url": "https://api.example.com/v1", "model": "model-name"}
```

For a model on your own computer through Ollama, use `"base_url": "http://localhost:11434/v1"` and press Enter when `check` asks
for a key.

For a second bot, make a second Slack app, add a second entry to `agents.json`, and run `check` and `install` with its name.

## A team of bots

[`config.example.json`](config.example.json) shows a team in which each bot has its own job. All names and IDs in it are made up:

1. **Leadbot** plans the work, hands out tasks and checks what comes back.
2. **Codebot** writes code. It is another agent program with its own Slack app.
3. **Testbot** runs tests in one project's folder, with a short list of allowed commands.

Bots can tag each other, but they never approve a merge, a delete, an install or spending: they tag a person for that. The whole
list of settings, and what else a bot can do (read pictures, read a GitHub repo, push checked files to a branch), is in
[docs/reference.md](docs/reference.md).

## Know the risks

1. A bot reads what people write in Slack, and somebody could write a trick into a message. Give a bot only the tools it needs.
   The example in step 2 gives it web search and nothing else.
2. A bot that may edit files and run tests can in effect do whatever your user account can do. Use that only in a channel with
   people you trust, and protect your main branch on GitHub.
3. Whoever has the tokens can post as the bot. See [SECURITY.md](SECURITY.md).

## Update

```bash
cd ~/slack-agents && .venv/bin/python listener.py update
```

This gets the newest code and restarts your bots. Your `agents.json` stays as it is.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

The tests use a fake Slack on your own computer and fake models. They need no token and post nothing.

## License

[Apache 2.0](LICENSE). This is a personal project. It isn't made or supported by Slack or by any of the model makers.
