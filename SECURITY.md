# Security

## Never put a token in this repo

Slack tokens (`xoxb-...`, `xapp-...`) and API keys are typed into `listener.py check`, which saves them in
`~/.config/slack-listener/<bot>.json`, readable only by you. Don't write them into `agents.json`, an issue, a pull request or a
chat.

If a token got out, make it useless first and tidy up later:

1. Slack bot token: on <https://api.slack.com/apps>, open your app > **OAuth & Permissions** > **Revoke Tokens**, then install the
   app again.
2. Slack app token: **Basic Information** > **App-Level Tokens** > the token > **Revoke**.
3. API key: delete it on the service's own page and make a new one.
4. Type the new ones with `listener.py tokens --agent "MyBot"`, then run `listener.py install --agent "MyBot"` again.

Deleting the file or the commit isn't enough, because somebody may already have copied it.

## Report a problem privately

If you find a way to make a bot do something it shouldn't, please don't open a public issue. Use **Security** > **Report a
vulnerability** on this repo's GitHub page. Only the owner sees that report. Leave real tokens out of it.

Only the newest version on `main` gets fixes.
