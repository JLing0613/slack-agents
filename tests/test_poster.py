"""Tests for poster.py, the MCP server through which the main chat posts as a bot.
Skipped when the MCP library isn't installed (requirements-poster.txt)."""
import http.server
import json
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import listener as L  # noqa: E402

try:
    import poster as P  # noqa: E402
except ImportError:
    P = None

TOKEN = "xoxb-000000000000-FAKE-TOKEN-FOR-TESTS-ONLY"
KEY = "test-connector-key-0123456789abcdefghijklmnop"
CHANNEL = "C0GENERAL01"
CODEBOT = "U0CODEBOT01"


class FakeSlack:
    def __init__(self):
        self.calls = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                fake.calls.append((self.path.rsplit("/", 1)[-1], dict(self.headers), payload))
                body = json.dumps({"ok": True, "ts": "1766100000.000100", "user": "leadbot",
                                   "user_id": "U0LEADBOT01", "team": "Example team"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/api"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def posts(self):
        return [c for c in self.calls if c[0] == "chat.postMessage"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(url, method, params, rid=1):
    body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                          "Accept": "application/json, text/event-stream",
                                                          "MCP-Protocol-Version": "2025-06-18"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            text = r.read().decode()
            return r.status, json.loads(text) if text.startswith("{") else text
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def post(url, text, channel="bot-room", thread_ts=None):
    args = {"channel": channel, "text": text}
    if thread_ts:
        args["thread_ts"] = thread_ts
    status, answer = call(url, "tools/call", {"name": "slack_post_message", "arguments": args})
    result = answer.get("result", {}) if isinstance(answer, dict) else {}
    return status, result.get("isError", False), "".join(c.get("text", "") for c in result.get("content", []))


@unittest.skipIf(P is None, "the MCP library isn't installed (requirements-poster.txt)")
class PosterServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeSlack()
        cls.port = free_port()
        cls.log = tempfile.NamedTemporaryFile(delete=False)
        code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import poster as P; "
                f"s = P.Settings(slack_bot_token={TOKEN!r}, connector_key={KEY!r}, channels={{'bot-room': {CHANNEL!r}}}, "
                f"mentions=({CODEBOT!r},), port={cls.port}, max_posts_per_minute=3, "
                f"slack_api_url={cls.fake.url!r}); P.command_run(s, 'Leadbot')")
        cls.proc = subprocess.Popen([sys.executable, "-c", code], stdout=cls.log, stderr=subprocess.STDOUT)
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(200):
            try:
                with urllib.request.urlopen(cls.base + "/healthz", timeout=1):
                    break
            except OSError:
                time.sleep(0.1)
        cls.url = f"{cls.base}/mcp/{KEY}"

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)

    def setUp(self):
        self.fake.calls.clear()

    def test_1_a_tag_of_codebot_goes_out_as_a_real_tag(self):
        status, err, text = post(self.url, f"<@{CODEBOT}> please summarise the spec")
        self.assertEqual((status, err), (200, False), text)
        (_, headers, payload), = self.fake.posts()
        self.assertEqual(payload["text"], f"<@{CODEBOT}> please summarise the spec")
        self.assertEqual(payload["channel"], CHANNEL)
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)

    def test_2_wrong_or_missing_key_gets_404_and_never_reaches_slack(self):
        for path in ("/mcp", "/mcp/wrong" + "x" * 40, "/mcp/" + KEY + "x", "/"):
            status, body = call(self.base + path, "tools/list", {})
            self.assertEqual((status, body), (404, "Not found\n"))
        self.assertEqual(self.fake.calls, [])

    def test_3_broadcasts_other_people_and_other_channels_are_refused(self):
        for text in ("<!channel> hi", "<!here>", "hey @everyone", "<!subteam^S123> hi", "<@U0ALEX00001> hi",
                     "<!CHANNEL>", "<!usergroup^x>", "<@u0alex00001> hi"):
            status, err, _ = post(self.url, text)
            self.assertTrue(err, text)
        status, err, _ = post(self.url, "hi", channel="C0OTHER0001")
        self.assertTrue(err)
        self.assertEqual(self.fake.posts(), [])

    def test_4_posts_a_minute_are_limited(self):
        time.sleep(0)   # the limit is 3 a minute in this server; tests 1 and 5 may use some
        results = [post(self.url, f"message {i}")[1] for i in range(4)]
        self.assertIn(True, results)

    def test_5_the_token_never_appears_in_the_output(self):
        self.log.flush()
        self.assertNotIn(TOKEN, pathlib.Path(self.log.name).read_text(errors="replace"))
        self.assertNotIn(KEY, pathlib.Path(self.log.name).read_text(errors="replace"))


@unittest.skipIf(P is None, "the MCP library isn't installed (requirements-poster.txt)")
class PosterSetupTests(unittest.TestCase):
    def agent(self, **poster):
        cfg = {"agents": [{"name": "Leadbot", "answer": {"type": "claude-code"},
                           "poster": {"channels": {"bot-room": CHANNEL}, "mentions": [CODEBOT], **poster}}]}
        path = pathlib.Path(tempfile.mkdtemp()) / "agents.json"
        path.write_text(json.dumps(cfg))
        return L.load_agents(path)[0]

    def test_settings_come_from_the_bots_own_token_file_and_the_key_is_private(self):
        home = pathlib.Path(tempfile.mkdtemp())
        with mock.patch.object(L, "TOKEN_DIR", home), \
                mock.patch.object(L, "resolve_tokens", return_value={"bot_token": TOKEN, "app_token": "xapp-x"}):
            s = P.settings_from_agent(self.agent())
            key = (home / "leadbot-connector.key")
            self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
            self.assertEqual(s.connector_key, key.read_text().strip())
            self.assertEqual(s.host, "127.0.0.1")
            self.assertEqual(s.channels, {"bot-room": CHANNEL})
            again = P.settings_from_agent(self.agent())
            self.assertEqual(again.connector_key, s.connector_key)          # kept, not remade
            self.assertNotEqual(P.read_or_make_key(self.agent(), new=True), s.connector_key)

    def test_bad_poster_settings_are_refused(self):
        for bad in ({"channels": {}}, {"channels": {"x": "not-an-id"}}, {"mentions": ["codebot"]},
                    {"port": 80}, {"extra": 1}, {"max_posts_per_minute": 1000}):
            with self.assertRaises(P.SettingsError):
                P.poster_config(self.agent(**bad))

    def test_a_date_and_a_codebot_tag_pass_the_filter(self):
        self.assertEqual(P.mention_problem("<!date^1700000000^{date}|today> <@U0CODEBOT01>", [CODEBOT]), "")

    def test_address_warns_and_holds_the_key(self):
        s = P.Settings(slack_bot_token=TOKEN, connector_key=KEY, channels={"bot-room": CHANNEL})
        with mock.patch("sys.stdout") as out:
            P.command_address(s, "https://mac.tail1234.ts.net/")
        printed = "".join(c.args[0] for c in out.write.call_args_list)
        self.assertIn(f"https://mac.tail1234.ts.net/mcp/{KEY}", printed)
        self.assertIn("ONLY into the app's own Add custom connector form", printed)


class OwnPostsTests(unittest.TestCase):
    """The poster posts as Leadbot: Leadbot's listener must not answer its own post, but must answer
    Codebot's tag in the thread that post started."""

    def test_own_post_is_ignored_and_codebots_reply_is_answered(self):
        cfg = L.load_agents(ROOT / "config.example.json")
        lead = [a for a in cfg if a["name"] == "Leadbot"][0]
        lst = L.AgentListener(lead, {"bot_token": "xoxb-test-000000", "app_token": "xapp-test-000000"},
                              backend=None, state_dir=pathlib.Path(tempfile.mkdtemp()))
        lst.bot_user = "U0LEADBOT01"
        lst.api = lambda *a, **k: {"ok": True, "messages": []}
        own = {"type": "message", "channel": CHANNEL, "user": "U0LEADBOT01", "bot_id": "B0TESTBOT01",
               "text": f"<@{CODEBOT}> please summarise", "ts": "1000000001.1", "via": "socket"}
        self.assertEqual(lst.handle(own), "not for me")
        reply = {"type": "app_mention", "channel": CHANNEL, "user": CODEBOT, "bot_id": "B0CODEBOT01",
                 "text": "<@U0LEADBOT01> done: here is the summary", "ts": "1000000002.1",
                 "thread_ts": "1000000001.1", "via": "socket"}
        self.assertIn(lst.handle(reply), ("queued", "answering"))


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(P is None, "the MCP library isn't installed")
class PrivateChannelTests(unittest.TestCase):
    """One private channel per repo. The poster may post in any private channel the bot was
    invited to, by its ID, and never in a public channel or a DM."""

    class Slack:
        def __init__(self, info=None, error=None):
            self.info, self.error, self.calls = info or {}, error, []

        def call(self, method, payload, form=False):
            self.calls.append((method, payload, form))
            if self.error:
                raise P.SlackError(self.error)
            return {"ok": True, "channel": self.info}

    def setUp(self):
        P._PRIVATE_OK.clear()
        self.s = P.Settings(slack_bot_token=TOKEN, connector_key=KEY, channels={"bot-room": CHANNEL},
                            private_channels=True)

    def test_a_private_channel_the_bot_is_in_passes_and_is_checked_once(self):
        slack = self.Slack({"id": "C0PRIVATE01", "is_private": True, "is_member": True})
        self.assertEqual(P.resolve_channel(self.s, "C0PRIVATE01", slack), ("C0PRIVATE01", "C0PRIVATE01"))
        P.resolve_channel(self.s, "C0PRIVATE01", slack)
        self.assertEqual(slack.calls, [("conversations.info", {"channel": "C0PRIVATE01"}, True)])
        self.assertEqual(P.resolve_channel(self.s, "bot-room", slack)[1], CHANNEL)   # the list still works

    def test_public_dm_group_dm_or_not_a_member_are_refused(self):
        for info in ({"is_private": False, "is_member": True}, {"is_private": True, "is_im": True, "is_member": True},
                     {"is_private": True, "is_mpim": True, "is_member": True}, {"is_private": True, "is_member": False}):
            P._PRIVATE_OK.clear()
            with self.assertRaises(P.ToolError):
                P.resolve_channel(self.s, "C0PRIVATE02", self.Slack(info))
        with self.assertRaises(P.ToolError) as caught:
            P.resolve_channel(self.s, "C0PRIVATE02", self.Slack(error="missing_scope"))
        self.assertIn("groups:read", str(caught.exception))

    def test_off_unless_set(self):
        s = P.Settings(slack_bot_token=TOKEN, connector_key=KEY, channels={"bot-room": CHANNEL})
        with self.assertRaises(P.ToolError):
            P.resolve_channel(s, "C0PRIVATE01", self.Slack({"is_private": True, "is_member": True}))

    def test_the_example_config_turns_it_on_for_leadbot(self):
        cfg = L.load_agents(ROOT / "config.example.json")
        lead = [a for a in cfg if a["name"] == "Leadbot"][0]
        self.assertIs(P.poster_config(lead)["private_channels"], True)
