#!/usr/bin/env python3
"""poster: lets a Claude chat post in Slack as one of the bots, over MCP.

It runs next to the bots on the same computer, as its own background job, and reads that bot's
token from the listener's own token file (~/.config/slack-listener/<bot>.json). Nothing is typed
again and the token is never printed. It listens on 127.0.0.1 only; a tunnel (Tailscale Funnel)
gives it a public HTTPS address. Every request needs the connector key, posts go only to the
channels listed under "poster" in that bot's entry in agents.json, and only listed members may
be tagged. @channel, @here and @everyone are refused.

Run through listener.py:  listener.py poster install|run|status|address|new-key|uninstall --agent NAME
"""

import sys

if sys.version_info < (3, 10):  # the MCP library needs Python 3.10 or newer
    sys.exit("claude-slack-bot needs Python 3.10 or newer; this is Python %d.%d." % sys.version_info[:2])

import collections
import hmac
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Optional

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp_types import ToolAnnotations
    from pydantic import Field
except ImportError as exc:  # pragma: no cover - depends on the local install
    raise ImportError(
        "The MCP library is missing (%s). Install it with: .venv/bin/pip install -r requirements-poster.txt" % exc
    ) from None

VERSION = "2.8.1"
MAIN_CHAT_EVENT = "claude_duet_main_chat"
HERE = Path(__file__).resolve().parent
MCP_PATH = "/mcp"
MAX_REQUEST_BYTES = 256 * 1024
SLACK_TIMEOUT_SECONDS = 15

log = logging.getLogger("slack-listener-poster")


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

_CHANNEL_ID = re.compile(r"^[CG][A-Z0-9]{8,}$")
_THREAD_TS = re.compile(r"^\d{9,11}\.\d{6}$")


class SettingsError(Exception):
    """A problem with the settings. The message never contains a secret value."""


@dataclass(frozen=True)
class Settings:
    slack_bot_token: str = field(repr=False)
    connector_key: str = field(repr=False)
    channels: dict  # channel name -> channel id; empty means any channel the bot was invited to
    mentions: tuple = ()  # member IDs that may be tagged as <@ID>; any other tag is refused
    host: str = "127.0.0.1"
    port: int = 8787
    max_posts_per_minute: int = 20
    max_message_chars: int = 4000
    key_in_address: bool = True
    allowed_networks: tuple = ()
    client_ip_header: str = ""
    slack_api_url: str = "https://slack.com/api"
    posts_log: str = ""  # the listener's watch reads which posts tagged whom (ts, channel, thread, tags)
    private_channels: bool = False  # also any private channel the bot was invited to (never public, never a DM)


def check_file_is_private(path: Path) -> None:
    """Refuse a settings file that other users of this machine can read."""
    if os.name != "posix":
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise SettingsError(
            f"{path} can be read by other users of this machine. "
            f"Make it private with:  chmod 600 {path}"
        )


def describe_channels(settings: "Settings", with_ids: bool = False) -> str:
    """Say in words where the bot may post."""
    if not settings.channels:
        return "any channel the bot has been invited to (no list is set)"
    extra = ", and any private channel the bot was invited to (by its ID)" if settings.private_channels else ""
    if with_ids:
        return ", ".join(f"#{name} ({cid})" for name, cid in settings.channels.items()) + extra
    return ", ".join("#" + name for name in settings.channels) + extra


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _plain_word(value) -> str:
    """Keep only harmless characters of a short value that Slack sent, for logs and messages."""
    return re.sub(r"[^A-Za-z0-9_.:-]", "?", str(value or ""))[:80]


def _error_code(value) -> str:
    """Slack's error codes are short lower-case words. Anything else is not passed on."""
    code = str(value or "")
    return code if re.fullmatch(r"[a-z0-9_]{1,60}", code) else "unknown_error"


class SlackError(Exception):
    """Slack refused a call or could not be reached. `code` is Slack's own error code."""

    def __init__(self, code: str, retry_after: str = ""):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the token must not travel to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


class SlackClient:
    def __init__(self, token: str, api_url: str):
        self._token = token
        self._api_url = api_url
        self._opener = urllib.request.build_opener(_NoRedirect)

    def call(self, method: str, payload: dict, form: bool = False) -> dict:
        # Slack's read methods (conversations.info) take form fields only, not JSON.
        request = urllib.request.Request(
            f"{self._api_url}/{method}",
            data=urllib.parse.urlencode(payload).encode() if form else json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/x-www-form-urlencoded" if form else "application/json; charset=utf-8",
                "User-Agent": f"slack-listener-poster/{VERSION}",
            },
        )
        try:
            with self._opener.open(request, timeout=SLACK_TIMEOUT_SECONDS) as response:
                body = response.read(1_000_000)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise SlackError("ratelimited", exc.headers.get("Retry-After", "")) from None
            raise SlackError(f"http_{exc.code}") from None
        except TimeoutError:
            raise SlackError("timeout") from None
        except http.client.HTTPException:
            raise SlackError("bad_answer") from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError):
                raise SlackError("timeout") from None
            raise SlackError("unreachable") from None
        try:
            answer = json.loads(body)
        except ValueError:
            raise SlackError("bad_answer") from None
        if not isinstance(answer, dict):
            raise SlackError("bad_answer")
        if not answer.get("ok"):
            raise SlackError(_error_code(answer.get("error")))
        return answer

    def hide_token(self, text: str) -> str:
        """Blank out the token if an answer ever echoes it back."""
        return text.replace(self._token, "[token]")


def explain_slack_error(error: SlackError, channel_label: str = "") -> str:
    """Turn Slack's error code into a sentence that says what to do."""
    code = error.code
    where = channel_label or "that channel"
    if code == "not_in_channel":
        return f"The bot is not a member of {where}. Someone has to invite it there in Slack: /invite @bot-name"
    if code in ("channel_not_found", "is_archived"):
        return f"Slack can't post in {where} ({code}). Check the channel ID and that the bot was invited there."
    if code in ("invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"):
        return f"Slack rejected the bot token ({code}). The owner has to check SLACK_BOT_TOKEN in the server's settings."
    if code == "missing_scope":
        return "The Slack app lacks a permission (missing_scope). It needs the bot scope chat:write."
    if code in ("ratelimited", "rate_limited"):
        wait = f" Try again in {error.retry_after} seconds." if error.retry_after.isdigit() else " Try again in a minute."
        return "Slack says the bot is posting too fast." + wait
    if code in ("timeout", "bad_answer") or code.startswith("http_5"):
        return (
            f"Slack gave no clear answer ({code}), so the message may or may not have been posted. "
            "Check the channel before sending it again."
        )
    if code == "unreachable":
        return "The server could not reach Slack. Nothing was posted."
    if code == "thread_not_found":
        return "Slack found no message with that thread_ts in the channel. Nothing was posted."
    return f"Slack refused the call ({code}). Nothing was posted."


class PostLimiter:
    """Allow at most `limit` posts in any 60 seconds."""

    def __init__(self, limit: int, clock=time.monotonic):
        self._limit = limit
        self._clock = clock
        self._times = collections.deque()
        self._lock = threading.Lock()

    def seconds_until_allowed(self) -> int:
        """Return 0 and count one post, or the number of seconds to wait."""
        with self._lock:
            now = self._clock()
            while self._times and now - self._times[0] >= 60:
                self._times.popleft()
            if len(self._times) >= self._limit:
                return max(1, int(60 - (now - self._times[0])) + 1)
            self._times.append(now)
            return 0


# --------------------------------------------------------------------------
# The MCP tools
# --------------------------------------------------------------------------


# Any <!...> special mention except a date, and the plain words Slack may turn into a broadcast.
_SPECIAL = re.compile(r"<!(?!date\^)[^>]*>|(?<![\w<])@(channel|here|everyone)\b", re.I)
_USER_TAG = re.compile(r"<@([A-Za-z0-9]+)(\|[^>]*)?>")


def mention_problem(text: str, allowed) -> str:
    """Why a message may not go out because of whom it tags, or "" when it may."""
    if _SPECIAL.search(text):
        return "The message tags @channel, @here, @everyone or a user group, which this bot may not do."
    others = sorted({m.group(1).upper() for m in _USER_TAG.finditer(text)} - set(allowed))
    if others:
        return (f"The message tags {', '.join(others[:5])}, and this bot may tag only: "
                + (", ".join(allowed) or "nobody") + ".")
    return ""


_PRIVATE_OK: dict = {}          # channel id -> when Slack last said it is private with the bot in it
PRIVATE_CHECK_S = 600


def private_channel(slack, channel_id: str) -> str:
    """The channel's ID when Slack says it is a private channel the bot was invited to; otherwise
    ToolError. Never a public channel, a DM or a group DM. Checked again every ten minutes."""
    now = time.time()
    if now - _PRIVATE_OK.get(channel_id, 0) < PRIVATE_CHECK_S:
        return channel_id
    try:
        info = slack.call("conversations.info", {"channel": channel_id}, form=True).get("channel") or {}
    except SlackError as error:
        if error.code == "missing_scope":
            raise ToolError("The bot's Slack app lacks the right to read private channels (groups:read), so "
                            "it posts only in its listed channels. Nothing was posted.") from None
        raise ToolError(f"Slack couldn't tell whether {channel_id} is a private channel the bot is in "
                        f"({error.code}). Nothing was posted.") from None
    if not (info.get("is_private") and not info.get("is_im") and not info.get("is_mpim")
            and info.get("is_member")):
        raise ToolError(f"{channel_id} isn't a private channel this bot was invited to, so it may not post there. "
                        "Nothing was posted.")
    _PRIVATE_OK[channel_id] = now
    return channel_id


def resolve_channel(settings: Settings, wanted: str, slack=None):
    """Return (label, id) for a channel the bot may post in.

    With a list in SLACK_CHANNELS, the channel must be on it, by name or ID, and the label is #name.
    Without a list, the channel is given by its Slack ID and Slack decides: the bot can post only
    where it was invited. The label is then the ID itself.
    """
    cleaned = wanted.strip().lstrip("#")
    if not settings.channels:
        if _CHANNEL_ID.match(cleaned):
            return cleaned, cleaned
        raise ToolError(
            f"{wanted.strip()[:80]!r} is not a Slack channel ID. Give the channel by its ID, which starts "
            "with C or G (in Slack: click the channel's name, the ID is at the bottom of the About tab). "
            "Nothing was posted."
        )
    for name, channel_id in settings.channels.items():
        if cleaned.lower() == name or cleaned == channel_id:
            return "#" + name, channel_id
    if settings.private_channels and slack is not None and _CHANNEL_ID.match(cleaned):
        return cleaned, private_channel(slack, cleaned)
    raise ToolError(
        f"This bot may not post in {wanted.strip()[:80]!r}. It may post only in: {describe_channels(settings)}"
    )


def build_mcp(settings: Settings, slack: SlackClient) -> MCPServer:
    limiter = PostLimiter(settings.max_posts_per_minute)
    info_limiter = PostLimiter(10)
    if settings.channels:
        channel_help = ("An allowed channel, by name (my-channel) or by Slack channel ID." +
                        (" A private channel the bot was invited to, by its ID (C...)." if settings.private_channels
                         else ""))
    else:
        channel_help = "The channel's Slack ID, like C0123ABCD. The bot can post only where it was invited."

    mcp = MCPServer(
        name="slack-listener-poster",
        title="Post in Slack as the bot",
        version=VERSION,
        log_level="WARNING",
        instructions=(
            "Posts messages in Slack as a bot that belongs to Claude, so that readers can tell Claude's "
            "messages from the owner's own. A posted message is seen by everyone in the channel and this "
            f"server cannot edit or delete it. It may post in: {describe_channels(settings)}."
        ),
    )

    @mcp.tool(
        name="slack_post_message",
        title="Post a Slack message as the bot",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
        ),
        structured_output=False,
    )
    def slack_post_message(
        channel: Annotated[str, Field(description=channel_help)],
        text: Annotated[
            str,
            Field(
                description=(
                    "The message. Slack formatting: *bold*, _italic_, `code`, <https://example.com|link text>. "
                    "Tag a teammate as <@USERID> (only these may be tagged: " + (", ".join(settings.mentions)
                    or "nobody") + "). @channel, @here and @everyone are refused. "
                    "Markdown such as **bold** is not rendered."
                )
            ),
        ],
        thread_ts: Annotated[
            Optional[str],
            Field(description="To reply in a thread: the ts of the thread's first message, like 1700000000.123456."),
        ] = None,
    ) -> str:
        """Post one message in Slack as the bot. Everyone in the channel sees it at once, and this
        server can't edit or delete it afterwards. Returns the message's ts, which is the thread_ts
        to use for replies in the same thread."""
        label, channel_id = resolve_channel(settings, channel, slack)
        if not text.strip():
            raise ToolError("The message is empty. Nothing was posted.")
        problem = mention_problem(text, settings.mentions)
        if problem:
            raise ToolError(problem + " Nothing was posted.")
        if len(text) > settings.max_message_chars:
            raise ToolError(
                f"The message has {len(text)} characters and the limit is {settings.max_message_chars}. "
                "Nothing was posted. Shorten it or send it in parts."
            )
        payload = {"channel": channel_id, "text": text, "link_names": False, "unfurl_links": False,
                   "unfurl_media": False,
                   # the bot's own listener tells these posts from its answers by this mark
                   "metadata": {"event_type": MAIN_CHAT_EVENT, "event_payload": {"from": "claude_duet_main_chat"}}}
        if thread_ts is not None and thread_ts.strip():
            if not _THREAD_TS.match(thread_ts.strip()):
                raise ToolError("thread_ts must look like 1700000000.123456. Nothing was posted.")
            payload["thread_ts"] = thread_ts.strip()
        wait = limiter.seconds_until_allowed()
        if wait:
            raise ToolError(
                f"This bot may post {settings.max_posts_per_minute} messages a minute and that limit is reached. "
                f"Nothing was posted. Try again in {wait} seconds."
            )
        try:
            answer = slack.call("chat.postMessage", payload)
        except SlackError as error:
            log.warning("post to %s failed: %s", label, error.code)
            raise ToolError(explain_slack_error(error, label)) from None
        ts = slack.hide_token(_plain_word(answer.get("ts")))
        log.info("posted to %s (%d characters, ts %s%s)", label, len(text), ts, ", in a thread" if "thread_ts" in payload else "")
        if settings.posts_log and re.fullmatch(r"\d+\.\d+", ts):
            try:
                Path(settings.posts_log).parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(settings.posts_log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as out:
                    out.write(json.dumps({"ts": ts, "channel": channel_id, "thread_ts": payload.get("thread_ts", ""),
                                          "mentions": sorted(set(re.findall(r"<@([UW][A-Z0-9]+)", text)))}) + "\n")
            except OSError:
                pass
        return f"Posted in {label} as the bot. ts: {ts}"

    @mcp.tool(
        name="slack_bot_info",
        title="Show the bot and its allowed channels",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
        ),
        structured_output=False,
    )
    def slack_bot_info() -> str:
        """Show which Slack bot this server posts as, its workspace, and the channels it may post in.
        Posts nothing. Use it to check that the bot is connected."""
        if info_limiter.seconds_until_allowed():
            raise ToolError("Asked too often; try again in a minute.")
        try:
            answer = slack.call("auth.test", {})
        except SlackError as error:
            log.warning("auth.test failed: %s", error.code)
            raise ToolError(explain_slack_error(error)) from None
        team = re.sub(r"[^\w .&'()-]", "?", str(answer.get("team") or "?"))[:80]
        lines = [
            f"Bot: @{_plain_word(answer.get('user')) or '?'} (user ID {_plain_word(answer.get('user_id')) or '?'})",
            f"Workspace: {team}",
            "May post in: " + describe_channels(settings, with_ids=True),
            f"Limits: {settings.max_posts_per_minute} posts a minute, {settings.max_message_chars} characters a message",
        ]
        return slack.hide_token("\n".join(lines))

    return mcp


# --------------------------------------------------------------------------
# The gate: nothing reaches the MCP endpoint without the connector key
# --------------------------------------------------------------------------


class Gate:
    """ASGI wrapper that lets a request through only with the connector key.

    The key is accepted in one of two places:
      - the header  Authorization: Bearer <key>   on the address /mcp
      - the address itself:  /mcp/<key>           (unless KEY_IN_ADDRESS=no)
    Anything else gets a plain 404, the same answer as for a page that does not exist.
    """

    def __init__(self, app, settings: Settings):
        self._app = app
        self._key = settings.connector_key.encode()
        self._key_in_address = settings.key_in_address
        self._networks = settings.allowed_networks
        self._ip_header = settings.client_ip_header.lower().encode()
        self._refused = 0
        self._last_refusal_log = 0.0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self._app(scope, receive, send)
        if scope["type"] != "http":
            return  # no websockets here
        path = scope.get("path", "")
        if path == "/healthz" and scope.get("method") in ("GET", "HEAD"):
            return await self._plain(send, 200, b"ok\n")

        headers = scope.get("headers", [])
        if self._networks and not self._client_allowed(scope, headers):
            return await self._refuse(send, "the caller's address is not in ALLOWED_CLIENT_NETWORKS")

        if path.endswith("/") and len(path) > 1:
            path = path[:-1]
        offered = b""
        if path == MCP_PATH:
            for name, value in headers:
                if name == b"authorization" and value[:7].lower() == b"bearer ":
                    offered = value[7:].strip()
        elif self._key_in_address and path.startswith(MCP_PATH + "/"):
            offered = path[len(MCP_PATH) + 1 :].encode("utf-8", "replace")
        else:
            return await self._refuse(send, "unknown address")
        if not offered or not hmac.compare_digest(offered, self._key):
            return await self._refuse(send, "wrong or missing connector key")

        if scope.get("method") != "POST":
            # This server never starts a message of its own, so it offers no stream to listen on.
            return await self._plain(send, 405, b"Use POST\n", [(b"allow", b"POST")])

        inner = dict(scope)
        inner["path"] = MCP_PATH
        inner["raw_path"] = MCP_PATH.encode()
        inner["headers"] = [(name, value) for name, value in headers if name != b"authorization"]
        await self._app(inner, receive, send)

    def _client_allowed(self, scope, headers) -> bool:
        peer = scope["client"][0] if scope.get("client") else ""
        text = peer
        if self._ip_header and _is_loopback(peer):
            # The header is believed only when the request comes from this machine, where the tunnel runs.
            text = ""
            for name, value in headers:
                if name == self._ip_header:
                    # the nearest proxy appends its view last
                    text = value.decode("latin-1").split(",")[-1].strip()
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            return False
        return any(address in network for network in self._networks)

    async def _refuse(self, send, why: str):
        self._refused += 1
        now = time.monotonic()
        if now - self._last_refusal_log >= 10:  # at most one line every 10 seconds
            log.warning("refused %d request(s); latest reason: %s", self._refused, why)
            self._refused = 0
            self._last_refusal_log = now
        await self._plain(send, 404, b"Not found\n")

    @staticmethod
    async def _plain(send, status: int, body: bytes, extra_headers=()):
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"),
                    *extra_headers,
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def build_app(settings: Settings, slack: Optional[SlackClient] = None):
    slack = slack or SlackClient(settings.slack_bot_token, settings.slack_api_url)
    mcp = build_mcp(settings, slack)
    inner = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        json_response=True,
        stateless_http=True,
        max_request_body_size=MAX_REQUEST_BYTES,
        # The library's Host/Origin check is for servers without a login. Here every request
        # must carry the connector key, and behind a tunnel the Host is the public name.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        host=settings.host,
    )
    return Gate(inner, settings)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.handlers[:] = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False


POSTER_DEFAULTS = {"channels": {}, "mentions": [], "port": 8787, "max_posts_per_minute": 10,
                   "max_message_chars": 4000, "private_channels": False}


def poster_config(agent: dict) -> dict:
    """The "poster" part of a bot's entry in agents.json, checked."""
    raw = agent.get("poster")
    if not isinstance(raw, dict):
        raise SettingsError(f"{agent['name']} has no \"poster\" section in agents.json, so it posts for nobody.")
    unknown = sorted(set(raw) - set(POSTER_DEFAULTS))
    if unknown:
        raise SettingsError(f"poster: unknown setting(s) {', '.join(unknown)}")
    cfg = {**POSTER_DEFAULTS, **raw}
    channels = cfg["channels"]
    if not isinstance(channels, dict) or not channels or not all(
            isinstance(k, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", k) and isinstance(v, str)
            and _CHANNEL_ID.match(v) for k, v in channels.items()):
        raise SettingsError("poster.channels must list at least one channel as \"name\": \"C0123ABCD\"")
    if not isinstance(cfg["mentions"], list) or not all(
            isinstance(u, str) and re.fullmatch(r"[UW][A-Z0-9]{5,}", u) for u in cfg["mentions"]):
        raise SettingsError("poster.mentions takes member IDs like U0CODEBOT01")
    if not isinstance(cfg["private_channels"], bool):
        raise SettingsError("poster.private_channels is true or false")
    for name, low, high in (("port", 1024, 65535), ("max_posts_per_minute", 1, 60), ("max_message_chars", 100, 4000)):
        if type(cfg[name]) is not int or not low <= cfg[name] <= high:
            raise SettingsError(f"poster.{name} must be a whole number from {low} to {high}")
    return cfg


def key_file(agent: dict) -> Path:
    import listener as L
    return L.TOKEN_DIR / f"{L.slug(agent['name'])}-connector.key"


def read_or_make_key(agent: dict, new: bool = False) -> str:
    """The connector key, kept beside the bot's tokens (readable only by you). Made on first use."""
    path = key_file(agent)
    if path.exists() and not new:
        check_file_is_private(path)
        key = path.read_text(encoding="utf-8").strip()
        if len(key) >= 32:
            return key
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    key = secrets.token_urlsafe(32)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(key + "\n")
    os.replace(tmp, path)
    return key


def settings_from_agent(agent: dict) -> Settings:
    """Settings for this bot: its token from the listener's token file, never typed again."""
    import listener as L
    cfg = poster_config(agent)
    try:
        tokens = L.resolve_tokens(agent, interactive=False)
    except L.SetupError as exc:
        raise SettingsError(f"{agent['name']}'s token isn't set up yet ({exc}). Run: listener.py check "
                            f"--agent \"{agent['name']}\"") from None
    if not str(tokens.get("bot_token", "")).startswith("xoxb-"):
        raise SettingsError(f"{agent['name']}'s bot token is missing or isn't a bot token (xoxb-).")
    return Settings(slack_bot_token=tokens["bot_token"], connector_key=read_or_make_key(agent),
                    channels={k.lower(): v for k, v in cfg["channels"].items()}, mentions=tuple(cfg["mentions"]),
                    host="127.0.0.1", port=cfg["port"], max_posts_per_minute=cfg["max_posts_per_minute"],
                    max_message_chars=cfg["max_message_chars"], key_in_address=True,
                    posts_log=str(L.STATE_ROOT / L.slug(agent["name"]) / "poster-posts.jsonl"),
                    private_channels=cfg["private_channels"])


def command_address(settings: Settings, public_host: str) -> int:
    host = re.sub(r"^https?://", "", public_host.strip()).strip("/")
    if not host or not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        print("Give the host name Tailscale Funnel showed, like: --host your-mac.tail1234.ts.net")
        return 1
    print("This address holds the key: anyone who has it can post in Slack as the bot.")
    print("Paste it ONLY into the app's own Add custom connector form. Never paste it into a chat,")
    print("a message, a task or a file. If it leaks: listener.py poster new-key, then add the connector again.\n")
    print(f"  https://{host}{MCP_PATH}/{settings.connector_key}")
    return 0


def command_run(settings: Settings, name: str) -> int:
    import uvicorn

    setup_logging()
    app = build_app(settings)
    log.info("poster %s for %s listening on http://127.0.0.1:%d, may post in: %s, may tag: %s", VERSION, name,
             settings.port, describe_channels(settings), ", ".join(settings.mentions) or "nobody")
    uvicorn.run(
        app,
        host="127.0.0.1",          # never another address: the tunnel on this computer is the only way in
        port=settings.port,
        access_log=False,  # the access log would write the address, which holds the key
        proxy_headers=False,
        server_header=False,
        log_level="error",  # its warnings can be triggered by anyone, so they stay out of the log
        timeout_keep_alive=5,
        limit_concurrency=50,
    )
    return 0
