"""Runs the real server and the real Google library against a fake YouTube. Nothing leaves this computer."""
import json
import os
import pickle
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import anyio
import httplib2
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from mcp.client import Client

from youtube_mcp import server

CHANNEL = {
    "id": "UC1", "snippet": {"title": "Test", "customUrl": "@test"}, "statistics": {"videoCount": "0"},
    "status": {"selfDeclaredMadeForKids": False},
    "brandingSettings": {"channel": {"title": "Test", "description": "old", "keywords": "keep me", "country": "NL"}},
}


class FakeYouTube:
    """Stands in for the network: remembers every change that is sent and answers like YouTube."""

    def __init__(self, fail=None):
        self.sent, self.fail = [], fail
        self.videos = [{"id": name, "snippet": {"title": "Same title"}, "status": {
            "privacyStatus": privacy, "uploadStatus": "processed", "license": "youtube", "embeddable": False,
            "publicStatsViewable": True, "madeForKids": False, "selfDeclaredMadeForKids": False}}
            for name, privacy in (("a_1", "private"), ("b_2", "private"), ("seen", "public"))]

    def request(self, uri, method="GET", body=None, headers=None, **_):
        url = urlparse(uri)
        name = url.path.split("/v3/")[-1]
        if method == "GET":
            ids = parse_qs(url.query).get("id", [""])[0].split(",")
            return self.answer({"items": [v for v in self.videos if v["id"] in ids] if name == "videos" else [CHANNEL]})
        if self.fail == name:
            return self.answer({"error": {"message": "not allowed", "code": 403}}, 403)
        if "upload_id" in url.query:
            self.sent.append(("bytes", body.read() if hasattr(body, "read") else body, {}))
            last, total = headers["Content-Range"].split("-")[1].split("/")
            if int(last) + 1 < int(total):
                return self.answer({}, 308, {"range": f"0-{last}"})
            return self.answer({"id": "vid", "status": self.sent[0][1]["status"]})
        is_json = "json" in (headers or {}).get("content-type", "")
        self.sent.append((name, json.loads(body) if is_json else body, parse_qs(url.query)))
        if method == "PUT" and name == "videos":
            return self.answer(json.loads(body))
        if name == "videos":
            return self.answer({}, 200, {"location": uri + "&upload_id=1"})
        return self.answer({})

    @staticmethod
    def answer(data, status=200, headers=None):
        return httplib2.Response({"status": status, "content-type": "application/json"} | (headers or {})), json.dumps(data).encode()

    def close(self):
        pass


class ServerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.video = self.folder / "clip.mp4"
        self.video.write_bytes(b"video")
        self.args = {"file": str(self.video), "title": "Title", "description": "Line 1\nLine 2", "visibility": "public",
                     "made_for_kids": False, "ai_content": True, "tags": ["a", "b c"]}

    def call(self, tool, args, youtube, window="print('yes')"):
        """Call a tool like a real client. The code in window plays the user in the approval window."""
        (self.folder / "window.py").write_text(window)

        async def run():
            async with Client(server.server) as client:
                return await client.call_tool(tool, args)

        with patch.object(server, "service", lambda channel: build("youtube", "v3", http=youtube, cache_discovery=False)), \
                patch.object(server, "__file__", str(self.folder / "server.py")):
            result = anyio.run(run)
        return result.is_error, "".join(part.text for part in result.content)

    def test_upload_sends_what_was_approved(self):
        youtube = FakeYouTube()
        window = "import sys, pathlib; pathlib.Path(__file__).with_name('shown').write_bytes(sys.stdin.buffer.read()); print('yes')"
        error, text = self.call("upload_video", self.args, youtube, window)
        self.assertFalse(error, text)
        self.assertEqual(json.loads(text)["url"], "https://youtu.be/vid")
        (name, body, query), (_, sent, _) = youtube.sent
        self.assertEqual((name, sent), ("videos", b"video"))
        self.assertEqual(body["snippet"], {"title": "Title", "description": "Line 1\nLine 2", "tags": ["a", "b c"], "categoryId": "22"})
        self.assertEqual(body["status"], {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True})
        shown = json.loads((self.folder / "shown").read_text())
        self.assertEqual((shown["channel"], shown["fields"]["title"], shown["fields"]["visibility"]), ("Test (@test)", "Title", "public"))

    def test_large_video_goes_in_parts(self):
        content = os.urandom(20_000_000)
        self.video.write_bytes(content)
        youtube = FakeYouTube()
        error, text = self.call("upload_video", self.args, youtube)
        self.assertFalse(error, text)
        parts = [body for name, body, _ in youtube.sent if name == "bytes"]
        self.assertEqual((len(parts), b"".join(parts) == content), (3, True))

    def test_nothing_is_sent_without_a_click(self):
        for window in ("", "print('no')", "raise SystemExit(1)", "print('yes, but no')"):
            for tool, args in (("upload_video", self.args), ("update_channel", {"description": "new"}),
                               ("schedule_videos", {"times": {"a_1": "2999-01-01T18:00:00Z"}, "ai_content": False})):
                youtube = FakeYouTube()
                error, text = self.call(tool, args, youtube, window)
                self.assertTrue(error)
                self.assertIn("did not approve", text)
                self.assertEqual(youtube.sent, [])

    def test_time_runs_out(self):
        youtube = FakeYouTube()
        with patch.object(server, "APPROVAL_SECONDS", 1):
            error, _ = self.call("upload_video", self.args, youtube, "import time; time.sleep(4); print('yes')")
        self.assertTrue(error)
        self.assertEqual(youtube.sent, [])

    def test_file_swapped_after_the_window_opened(self):
        youtube = FakeYouTube()
        swap = "import pathlib; pathlib.Path(__file__).with_name('clip.mp4').write_bytes(b'something else'); print('yes')"
        error, text = self.call("upload_video", self.args, youtube, swap)
        self.assertTrue(error)
        self.assertIn("file changed", text)
        self.assertEqual(youtube.sent, [])

    def test_planned_video_stays_private_until_then(self):
        youtube = FakeYouTube()
        self.call("upload_video", self.args | {"publish_at": "2027-01-31T18:00:00+01:00"}, youtube)
        status = youtube.sent[0][1]["status"]
        self.assertEqual((status["privacyStatus"], status["publishAt"]), ("private", "2027-01-31T18:00:00+01:00"))
        error, _ = self.call("upload_video", self.args | {"publish_at": "2027-01-31T18:00:00"}, FakeYouTube())
        self.assertTrue(error, "a time without a time zone is unclear")

    def test_schedule_shows_every_video_and_keeps_its_settings(self):
        youtube = FakeYouTube()
        window = "import sys, pathlib; pathlib.Path(__file__).with_name('shown').write_bytes(sys.stdin.buffer.read()); print('yes')"
        times = {"a_1": "2999-01-02T18:00:00+01:00", "b_2": "2999-01-01T18:00:00+01:00"}
        error, text = self.call("schedule_videos", {"times": times, "ai_content": True}, youtube, window)
        self.assertFalse(error, text)
        self.assertEqual(json.loads(text), times)
        self.assertEqual([body for _, body, _ in youtube.sent], [{"id": name, "status": {
            "privacyStatus": "private", "license": "youtube", "embeddable": False, "publicStatsViewable": True,
            "selfDeclaredMadeForKids": False, "publishAt": times[name], "containsSyntheticMedia": True}} for name in ("b_2", "a_1")])
        shown = json.loads((self.folder / "shown").read_text())["fields"]
        self.assertEqual([value[-3:] for value in shown.values() if "youtu.be" in str(value)], ["b_2", "a_1"])

    def test_schedule_refuses_what_would_surprise(self):
        for name, time, reason in (("seen", "2999-01-01T18:00:00Z", "is public"), ("gone", "2999-01-01T18:00:00Z", "no video"),
                                   ("a_1", "2020-01-01T18:00:00Z", "in the past"), ("a_1", "2999-01-01T18:00:00", "timezone")):
            youtube = FakeYouTube()
            error, text = self.call("schedule_videos", {"times": {name: time}, "ai_content": False}, youtube)
            self.assertTrue(error)
            self.assertIn(reason, text)
            self.assertEqual(youtube.sent, [])

    def test_video_survives_a_failed_thumbnail(self):
        error, text = self.call("upload_video", self.args | {"thumbnail": str(self.video)}, FakeYouTube(fail="thumbnails/set"))
        self.assertFalse(error, text)
        self.assertEqual(json.loads(text)["id"], "vid")
        self.assertIn("not allowed", json.loads(text)["thumbnail"])

    def test_channel_keeps_what_was_not_changed(self):
        youtube = FakeYouTube()
        error, text = self.call("update_channel", {"description": "new", "made_for_kids": False}, youtube)
        self.assertFalse(error, text)
        self.assertEqual([name for name, *_ in youtube.sent], ["channels"])
        self.assertEqual(youtube.sent[0][1]["brandingSettings"]["channel"],
                         {"title": "Test", "description": "new", "keywords": "keep me", "country": "NL"})

    def test_channel_says_how_far_it_got(self):
        error, text = self.call("update_channel", {"keywords": ["ai", "two words"], "banner": str(self.video)},
                                FakeYouTube(fail="channelBanners/insert"))
        self.assertTrue(error)
        self.assertIn("Changed: settings. Stopped at banner.", text)

    def test_logins(self):
        with patch.object(server, "TOKENS", self.folder / "tokens"):
            with patch.object(server, "build", lambda *_, **__: build("youtube", "v3", http=FakeYouTube(), cache_discovery=False)):
                server.save(Credentials("access", refresh_token="refresh", client_id="id", client_secret="secret"))
            path = self.folder / "tokens" / "test.pickle"
            self.assertEqual(pickle.loads(path.read_bytes()).refresh_token, "refresh")
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for name in (None, "@test", "Test"):
                self.assertTrue(server.service(name))
            path.rename(self.folder / "outside.pickle")
            for name in (None, "../outside", str(self.folder / "outside")):
                with self.assertRaises(server.ToolError):
                    server.service(name)

    def test_expired_login(self):
        def expired():
            raise RefreshError("invalid_grant")
        with self.assertRaisesRegex(server.ToolError, "login again"):
            anyio.run(server.google, expired)

    def test_protocol(self):
        """A real client starts the real program. Anything printed to stdout by accident would break this."""
        from mcp.client.stdio import StdioServerParameters, stdio_client

        async def run():
            async with Client(stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "youtube_mcp.server"]))) as client:
                return {tool.name for tool in (await client.list_tools()).tools}
        self.assertEqual(anyio.run(run), {"login", "channels", "update_channel", "upload_video", "schedule_videos"})

    def test_window(self):
        """Opens the real window for a moment, once with a click on the button and once closed."""
        code = ("import json, sys; from youtube_mcp.window import create; "
                "root = create({'action': 'Upload video', 'channel': 'Test', 'fields': {'title': 'é'}, 'file': None}, lambda: print('yes'));"
                "root.after(300, root.yes.invoke if sys.argv[1] == 'click' else root.destroy); root.mainloop()")
        for way, answer in (("click", "yes"), ("close", "")):
            window = subprocess.run([sys.executable, "-c", code, way], capture_output=True, text=True)
            if "no display" in window.stderr:
                self.skipTest("no screen")
            self.assertEqual(window.stdout.strip(), answer, window.stderr)


if __name__ == "__main__":
    unittest.main()
