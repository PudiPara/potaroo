"""スポットを出す: what is sent, never without the confirmation, never twice in a row, and what each failure says.
Nothing here reaches pota.app: urlopen (GET) and _post_open (POST) are a fake that keeps what it was given."""
import glob
import http.server
import io
import json
import os
import socket
import sys
import tempfile
import threading
import types
import unittest
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("POTAROO_DATA", os.path.join(tempfile.mkdtemp(), "data"))   # another test module may own it
sys.modules.setdefault("webview", types.SimpleNamespace(OPEN_DIALOG=1, FOLDER_DIALOG=2))  # app.py imports it

import app  # noqa: E402
import potacommon  # noqa: E402
import spots  # noqa: E402

START = "2026-12-01T01:00:00Z"


class Answer(io.BytesIO):
    def __init__(self, body, url):
        super().__init__(body)
        self.url, self.headers = url, {}

    def geturl(self):
        return self.url


def qso(time_on, freq, mode, park="US-0001", date="20261201"):
    return {"QSO_DATE": date, "TIME_ON": time_on, "FREQ": freq, "MODE": mode, "MY_SIG": "POTA", "MY_SIG_INFO": park}


class OwnSpotTest(unittest.TestCase):
    def setUp(self):
        self._saved = (potacommon.DATA_DIR, potacommon.urllib.request.urlopen, potacommon.subprocess.run, potacommon._post_open,
                       app.qsolog.between, app.common_locations)
        potacommon.DATA_DIR = tempfile.mkdtemp()
        potacommon._down.clear()
        self.sent, self.reply, self.log = [], b"[]", []

        def urlopen(req, timeout=0):
            self.sent.append(req)
            if isinstance(self.reply, Exception):
                raise self.reply
            return Answer(self.reply, req.full_url)
        potacommon.urllib.request.urlopen = potacommon._post_open = urlopen
        potacommon.subprocess.run = lambda *a, **k: self.fail("curl is only for a certificate problem")
        app.qsolog.between = lambda *a: self.log
        app.common_locations = lambda parks: {"options": [{"code": "US-ME"}]}
        self.api = self.recording(["US-0001"])

    def tearDown(self):
        (potacommon.DATA_DIR, potacommon.urllib.request.urlopen, potacommon.subprocess.run, potacommon._post_open,
         app.qsolog.between, app.common_locations) = self._saved
        potacommon._down.clear()

    def recording(self, parks, on=True):
        api = app.Api.__new__(app.Api)
        api._lock, api._locs, api._own, api._confirming = threading.Lock(), {}, spots.OwnSpots(), None
        api._logger = types.SimpleNamespace(call="N0CALL", parks=parks, session={"start": START}, running=lambda: on)
        return api

    def body(self, i=-1):
        return json.loads(self.sent[i].data)

    def send(self, freq="14062", mode="CW", comment=""):
        self.api.spot_draft()
        return self.api.spot_send(freq, mode, comment)

    def refused(self, code):
        self.reply = urllib.error.HTTPError("https://api.pota.app/spot/", code, "no", None, None)

    # ---- what is sent
    def test_what_is_sent(self):
        self.assertEqual(self.send("14062.0", "cw", "  QRP\n 5W\x07\u202e "), {"ok": True})
        req = self.sent[0]
        self.assertEqual((req.get_method(), req.full_url), ("POST", "https://api.pota.app/spot/"))
        self.assertEqual(req.get_header("User-agent"), potacommon.USER_AGENT)
        self.assertEqual(self.body(), {"activator": "N0CALL", "spotter": "N0CALL", "frequency": "14062", "reference": "US-0001",
                                       "mode": "CW", "source": "Potaroo", "comments": "QRP 5W"})
        self.assertEqual(len(self.sent), 1)

    def test_2fer_is_one_spot_naming_both(self):
        self.api = self.recording(["US-0001", "US-0002"])
        self.assertTrue(self.send(comment="hi")["ok"])
        b = self.body()
        self.assertEqual((len(self.sent), b["reference"], b["comments"]), (1, "US-0001", "hi 2-fer: US-0001 US-0002"))
        self.assertEqual((b["otherReferences"], b["locationDesc"]), (["US-0002"], "US-ME"))

    def test_2fer_without_one_known_location(self):
        app.common_locations = lambda parks: {"options": [{"code": "US-ME"}, {"code": "US-NH"}]}
        self.api = self.recording(["US-0001", "US-0002"])
        self.assertTrue(self.send()["ok"])
        self.assertNotIn("otherReferences", self.body())
        self.assertEqual(self.body()["comments"], "2-fer: US-0001 US-0002")

    # ---- the confirmation
    def test_draft_sends_nothing_and_has_the_newest_qso_of_this_activation(self):
        self.log = [qso("005900", "7.030", "CW"), qso("010500", "14.0625", "CW"), qso("010100", "21.3", "SSB"),
                    qso("010900", "28.5", "SSB", park="US-0009")]
        d = self.api.spot_draft()
        self.assertEqual((d["call"], list(d["parks"]), d["freq"], d["mode"]), ("N0CALL", ["US-0001"], "14062.5", "CW"))
        self.assertEqual(self.sent, [])

    def test_draft_takes_a_qso_with_one_of_the_2fer_parks_or_none(self):
        self.api = self.recording(["US-0001", "US-0002"])
        self.log = [qso("010500", "14.0625", "CW"), dict(qso("010600", "7.03", "CW"), MY_SIG="", MY_SIG_INFO="")]
        self.assertEqual(self.api.spot_draft()["freq"], "7030")
        self.log = [qso("0105", "14.0625", "CW"), qso("0105", "14.07", "CW", park="US-0002")]      # the same minute
        self.assertEqual(self.api.spot_draft()["freq"], "14070")

    def test_draft_is_empty_when_only_the_activation_before_has_qsos(self):
        self.log = [qso("005900", "7.030", "CW"), qso("235900", "7.030", "CW", date="20261130")]
        d = self.api.spot_draft()
        self.assertEqual((d["freq"], d["mode"]), ("", ""))

    def test_nothing_goes_out_without_the_confirmation(self):
        self.assertFalse(self.api.spot_send("14062", "CW")["ok"])
        self.api.spot_draft()
        self.api._logger.session = {"start": "2026-12-01T05:00:00Z"}       # another activation has begun since
        self.assertFalse(self.api.spot_send("14062", "CW")["ok"])
        self.assertTrue(self.send()["ok"])
        self.assertFalse(self.api.spot_send("7030", "CW")["ok"])           # one confirmation, one spot
        self.assertEqual(len(self.sent), 1)

    def test_not_recording(self):
        self.api = self.recording(["US-0001"], on=False)
        self.assertFalse(self.api.spot_draft()["ok"])
        self.assertFalse(self.api.spot_send("14062", "CW")["ok"])
        self.api._logger = None
        self.assertFalse(self.api.spot_draft()["ok"])
        self.assertEqual(self.sent, [])

    def test_bad_input_is_not_sent(self):
        for freq, mode in (("", "CW"), ("abc", "CW"), ("15000", "CW"), ("14.062", "CW"), ("nan", "CW"), ("-7030", "CW"),
                           ("14062", ""), ("14062", "XYZ")):
            r = self.send(freq, mode)
            self.assertFalse(r["ok"], (freq, mode))
            self.assertTrue(r["error"])
        self.api._logger.call = ""
        self.assertFalse(self.send()["ok"])
        self.assertEqual(self.sent, [])

    # ---- not twice in a row
    def test_hold(self):
        self.assertTrue(self.send()["ok"])
        self.assertFalse(self.send("14070", "CW")["ok"])                   # same band and mode
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.send("7030", "CW")["ok"])
        self.assertTrue(self.send("14250", "SSB")["ok"])
        for k in self.api._own._sent:
            self.api._own._sent[k] -= spots.SPOT_HOLD
        self.assertTrue(self.send()["ok"])

    # ---- failures
    def test_refused_may_be_sent_again(self):
        self.refused(400)
        r = self.send()
        self.assertEqual((r["ok"], r["unsure"], len(self.sent)), (False, False, 1))
        self.reply = b"[]"
        self.assertTrue(self.send()["ok"])

    def test_too_many_stays_held(self):
        self.refused(429)
        self.assertIn("HTTP 429", self.send()["error"])
        self.reply = b"[]"
        self.assertFalse(self.send()["ok"])
        self.assertEqual(len(self.sent), 1)

    def test_two_unsure_spots_are_looked_up_apart(self):
        self.assertEqual(self.api.spot_check(), {"ok": True, "found": False})     # nothing to look up
        self.assertEqual(self.sent, [])
        self.reply = TimeoutError("timed out")
        self.send("14062")
        self.send("7030")
        self.reply = b"[]"
        self.assertTrue(self.send("21050")["ok"])                          # says nothing about the two
        now = spots.now_utc().strftime("%Y-%m-%dT%H:%M:%S")
        on = lambda freq, mode="CW": {"spotter": "N0CALL", "frequency": freq, "mode": mode, "spotTime": now}
        for seen, found in (([on("14062")], False), ([on("7030", "SSB"), None], False), ([on("7030")], True)):
            self.reply = json.dumps(seen).encode()
            self.assertEqual(self.api.spot_check(), {"ok": True, "found": found}, seen)
        self.assertFalse(self.api.spot_draft()["unsure"])

    def test_unsure_is_held_and_can_be_looked_up(self):
        for reply in (urllib.error.URLError(TimeoutError("timed out")), socket.timeout("timed out"), b"<html>", b"", b'"no"',
                      b'{"error": "x"}', b"{}", b"null", b'{"success": false}', b'[{"error": "x"}]',
                      urllib.error.HTTPError("u", 302, "moved", None, None), urllib.error.HTTPError("u", 502, "bad", None, None)):
            self.api, self.sent, self.reply = self.recording(["US-0001"]), [], reply
            r = self.send()
            self.assertEqual((r["ok"], r["unsure"], len(self.sent)), (False, True, 1), reply)
            self.assertFalse(self.send()["ok"])
            self.assertEqual(len(self.sent), 1, reply)                     # held, and never repeated by itself
            self.assertTrue(self.api.spot_draft()["unsure"])
        self.reply = b"[]"
        self.assertEqual(self.api.spot_check(), {"ok": True, "found": False})
        self.assertEqual(self.sent[-1].get_method(), "GET")
        for self.reply in (b"{}x", b"null", b"{}"):
            self.assertFalse(self.api.spot_check()["ok"])
        old = {"spotter": "N0CALL", "frequency": "14062", "spotTime": "2020-01-01T00:00:00"}
        self.reply = json.dumps([old]).encode()
        self.assertFalse(self.api.spot_check()["found"])
        self.reply = json.dumps([dict(old, spotTime=spots.now_utc().strftime("%Y-%m-%dT%H:%M:%S"))]).encode()
        self.assertTrue(self.api.spot_check()["found"])
        self.assertFalse(self.api.spot_draft()["unsure"])

    def test_a_redirect_is_not_followed(self):
        asked = []

        class Moved(http.server.BaseHTTPRequestHandler):
            def answer(self):
                asked.append(self.command)
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
            do_GET = do_POST = answer

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), Moved)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        potacommon._post_open, potacommon.API, api = self._saved[3], "http://127.0.0.1:%d" % srv.server_port, potacommon.API
        try:
            self.assertRaises(potacommon.Unsure, potacommon.post_json, "spot/", {})
        finally:
            potacommon.API = api
            srv.shutdown()
            srv.server_close()
        self.assertEqual(asked, ["POST"])

    def test_no_connection(self):
        self.reply = urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))
        r = self.send()
        self.assertEqual((r["ok"], r["unsure"], len(self.sent)), (False, False, 1))
        self.assertFalse(self.send()["ok"])
        self.assertEqual(len(self.sent), 1)                                # the host is left alone for a while

    def test_offline_mode_asks_nothing(self):
        potacommon.save_settings({"offline": True})
        r = self.send()
        self.assertEqual((r["ok"], r["unsure"], self.sent), (False, False, []))

    # ---- texts
    def test_every_language_has_the_texts(self):
        files = glob.glob(os.path.join(ROOT, "ui", "i18n", "*.json"))
        words = {os.path.basename(f): json.load(open(f, encoding="utf-8")) for f in files}
        keys = {k for k in words["ja.json"] if k.startswith(("own.", "api.spot"))}
        self.assertGreater(len(keys), 20)
        for name, d in words.items():
            self.assertEqual([k for k in sorted(keys) if not d.get(k)], [], name)
            self.assertIn("api.pota.app", d["terms.body"], name)
            self.assertIn("Potaroo", d["terms.body"], name)


if __name__ == "__main__":
    unittest.main()
