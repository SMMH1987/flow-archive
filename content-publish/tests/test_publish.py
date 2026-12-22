"""آزمون با سرور ساختگی محلی؛ هیچ درخواستی به بیرون نمی‌رود.  اجرا: python3 -m unittest discover -s tests"""
import copy
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import publish  # noqa: E402

POST = json.loads((ROOT / "examples/post.json").read_text("utf-8"))


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        s = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name = self.path.rsplit("/", 1)[-1]
        s.calls.append((name, data))
        code, out = 200, {"message_id": 77}
        if name == "posts":
            code, out = s.wp_code, {"id": 5}
        elif name == "getUpdates":
            out = s.taps if "offset" not in data else []
        if name != "posts":
            out = {"ok": True, "result": out}
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(out).encode())

    def log_message(self, *a):
        pass


def tap(action="pub", user=1, sha=None, uid=9):
    return {"update_id": uid, "callback_query": {"id": "q", "from": {"id": user}, "data": f"{action}:{sha or publish.digest(POST)}"}}


class RunTest(unittest.TestCase):
    def setUp(self):
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.s.calls, self.s.taps, self.s.wp_code = [], [], 201
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        base, self.dir = f"http://127.0.0.1:{self.s.server_port}", tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "CP_TG_API": base, "CP_TG_TOKEN": "T", "CP_OWNER_ID": "1", "CP_CHANNEL": "@c", "CP_WP_URL": base,
            "CP_WP_USER": "u", "CP_WP_APP_PASSWORD": "p", "CP_STATE_DIR": self.dir.name, "CP_WAIT_MIN": "0.01"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.s.shutdown()
        self.s.server_close()
        self.dir.cleanup()

    def published(self):
        return [d for n, d in self.s.calls if n == "posts" or d.get("chat_id") == "@c"]

    def test_tap_publishes_once(self):
        self.s.taps = [tap()]
        publish.run(POST)
        publish.run(POST)
        self.assertEqual(len(self.published()), 2)
        self.assertEqual(self.published()[0]["status"], "draft")

    def test_silence_holds(self):
        publish.run(POST)
        self.assertEqual(self.published(), [])

    def test_hold_stranger_and_old_version_do_not_publish(self):
        for bad in (tap("hold"), tap(user=2), tap(sha="old")):
            self.s.taps = [bad]
            publish.run(POST)
        self.assertEqual(self.published(), [])

    def test_site_error_stops_before_channel_then_retries(self):
        self.s.taps, self.s.wp_code = [tap()], 500
        with self.assertRaises(publish.Stop):
            publish.run(POST)
        self.assertFalse(any(d.get("chat_id") == "@c" for _, d in self.s.calls))
        self.s.wp_code = 201
        publish.run(POST)
        self.assertEqual(sum(d.get("chat_id") == "@c" for _, d in self.s.calls), 1)

    def test_unknown_result_is_not_repeated(self):
        publish.State(POST["id"]).save(sha=publish.digest(POST), stage="approved", telegram={"status": "sending"})
        with self.assertRaises(publish.Stop):
            publish.run(POST)
        self.assertFalse(any(d.get("chat_id") == "@c" for _, d in self.s.calls))

    def test_changed_post_after_publish_is_refused(self):
        self.s.taps = [tap()]
        publish.run(POST)
        with self.assertRaises(publish.Stop):
            publish.run({**POST, "title": "دیگر"})


class CheckTest(unittest.TestCase):
    def test_example_is_valid(self):
        self.assertEqual(publish.check(POST), [])

    def test_bad_fields(self):
        bad = copy.deepcopy(POST)
        bad.update(id="../x", telegram="ا" * 801, refs=[], body=[{"script": "x"}])
        self.assertEqual(len(publish.check(bad)), 4)

    def test_html_is_escaped(self):
        self.assertNotIn("<script>", publish.site_html({**POST, "body": [{"p": "<script>"}]}))


if __name__ == "__main__":
    unittest.main()
