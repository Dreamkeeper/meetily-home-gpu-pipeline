"""Single-PC mode: jobs go straight to 127.0.0.1, SSH is never started, cloud_text=false ends at the transcript.

  python client\\tests\\test_single_pc.py

Each scenario runs in its own Python process on a throwaway copy of client\\ (the modules read config.json at
import), with a fake GPU service on a free loopback port and a synthetic recording made by ffmpeg. Needs
ffmpeg/ffprobe on PATH and the client packages (requests, numpy, markdown). Touches no real recordings.
"""
import http.server
import json
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

CLIENT = pathlib.Path(__file__).resolve().parents[1]
TOKEN = "test-token-not-a-secret"
RESULT = {
    "duration_s": 6.0,
    "models": {"asr": {"ru": "gigaam-v3", "en": "whisper-large-v3"}, "diarization": "pyannote-community-1"},
    "speakers": {
        # owner detection needs >= 30 s on the mic (render.owner_clusters)
        "SPEAKER_00": {"speech_s": 40.0, "channel_s": {"mic": 40.0, "system": 0.0}, "lang_s": {"ru": 40.0}},
        "SPEAKER_01": {"speech_s": 40.0, "channel_s": {"mic": 0.0, "system": 40.0}, "lang_s": {"ru": 40.0}},
    },
    "segments": [
        {"start": 0.0, "end": 3.0, "speaker": "SPEAKER_00", "lang": "ru", "text": "Проверка микрофона."},
        {"start": 3.0, "end": 6.0, "speaker": "SPEAKER_01", "lang": "ru", "text": "Проверка звука системы."},
    ],
    "whisper_reference": [],
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeService(http.server.BaseHTTPRequestHandler):
    health = {"gpu": True}
    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, self.health)
        if not self._authorized():
            return self._send(401, {"detail": "bad token"})
        if self.path == "/jobs/j1":
            return self._send(200, {"id": "j1", "status": "done"})
        if self.path == "/jobs/j1/result":
            return self._send(200, RESULT)
        self._send(404, {})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/jobs":
            return self._send(200 if self._authorized() else 401, {"id": "j1", "status": "queued"})
        if self.path == "/v1/live/warmup":
            return self._send(200, {"ready": True})
        self._send(404, {})

    def log_message(self, *args):
        pass


# Runs inside the child process, with cwd = the throwaway client copy
SCENARIO = r'''
import json, pathlib, subprocess, sys
spawned = []
real_popen = subprocess.Popen
class Recorder:
    def __init__(self, args, *a, **kw):
        spawned.append(list(args))
        self.args = args
    def poll(self):
        return 1
    def terminate(self):
        pass
def popen(args, *a, **kw):
    if pathlib.Path(str(args[0])).stem.lower() == "ssh":
        return Recorder(args)
    return real_popen(args, *a, **kw)
subprocess.Popen = popen
sys.path.insert(0, ".")
import watcher
what = sys.argv[1]
report = {"mode": watcher.gpu.MODE, "base": watcher.gpu.BASE}
if what == "process":
    rec = pathlib.Path(watcher.CONFIG["recordings_dir"])
    state = watcher.load_state()
    found = list(watcher.candidates(state))
    report["candidates"] = len(found)
    for folder, meta in found:
        watcher.process(folder, meta, state)
    watcher.claude_steps(state)
    report["state"] = state
    report["rollups"] = len(watcher.rollup_retries(state))
    report["notes"] = len(watcher.notes_retries(state))
elif what == "service_down":
    try:
        with watcher.Tunnel():
            report["tunnel"] = "entered"
    except ConnectionError as e:
        report["tunnel"] = "ConnectionError: " + str(e)
    watcher.tunnel_keeper()   # must return at once on a single PC (in remote mode it loops forever)
    report["keeper"] = "returned"
report["spawned"] = spawned
print("REPORT " + json.dumps(report, ensure_ascii=False))
'''


class SinglePcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="single-pc-test-"))
        self.client = self.tmp / "client"
        shutil.copytree(CLIENT, self.client, ignore=shutil.ignore_patterns("state", "secrets", "tests", "config.json",
                                                                          "reminder_rules.json", "__pycache__"))
        (self.tmp / "server").mkdir()
        (self.tmp / "server" / "service_token.txt").write_text(TOKEN, encoding="ascii")  # shared with the client
        self.rec = self.tmp / "recordings"
        self.out = self.tmp / "transcripts"
        self.out.mkdir()
        self.port = free_port()
        self.server = None

    def tearDown(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_service(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), FakeService)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def write_config(self, **overrides):
        config = json.loads((CLIENT / "config.single_pc.example.json").read_text(encoding="utf-8"))
        config.update(service_port=self.port, local_port=self.port + 2, recordings_dir=str(self.rec),
                      output_dir=str(self.out), share_dir=str(self.tmp / "shares"), owner_name="Тест Тестов",
                      notes_cmd=["claude-not-installed-in-this-test"])
        config.update(overrides)
        (self.client / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def make_recording(self):
        folder = self.rec / "Meeting 2026-12-03_10-00-00"
        folder.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                        "-c:a", "aac", str(folder / "audio.mp4")], check=True)
        meta = {"status": "completed", "created_at": "2026-12-03T07:00:00.000000", "meeting_name": "Синтетический тест",
                "duration_seconds": 300}
        (folder / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    def run_scenario(self, what):
        (self.client / "scenario.py").write_text(SCENARIO, encoding="utf-8")
        r = subprocess.run([sys.executable, "scenario.py", what], cwd=self.client, capture_output=True, text=True,
                           encoding="utf-8", timeout=300)
        line = next((l for l in r.stdout.splitlines() if l.startswith("REPORT ")), None)
        self.assertIsNotNone(line, f"no report\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}")
        return json.loads(line[7:])

    def test_job_runs_locally_and_transcript_is_final(self):
        self.write_config()
        self.make_recording()
        self.start_service()
        report = self.run_scenario("process")
        self.assertEqual(report["mode"], "single_pc")
        self.assertEqual(report["base"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(report["candidates"], 1)
        st = report["state"]["Meeting 2026-12-03_10-00-00"]
        self.assertEqual(st["status"], "done", st)
        self.assertTrue(st["transcript_only"])
        self.assertEqual((report["rollups"], report["notes"]), (0, 0))   # nothing pending for Claude
        self.assertEqual(report["spawned"], [])
        transcript = (pathlib.Path(st["out_dir"]) / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("Проверка микрофона.", transcript)
        self.assertIn("Тест Тестов", transcript)   # mic-heavy cluster named after the owner
        self.assertFalse((pathlib.Path(st["out_dir"]) / "notes.md").exists())

    def test_cpu_mode_service_is_accepted(self):
        FakeService.health = {"gpu": None, "device": "cpu", "whisper": "small"}
        try:
            self.write_config()
            self.make_recording()
            self.start_service()
            report = self.run_scenario("process")
        finally:
            FakeService.health = {"gpu": True}
        st = report["state"]["Meeting 2026-12-03_10-00-00"]
        self.assertEqual(st["status"], "done", st)

    def test_service_down_never_starts_ssh(self):
        self.write_config()
        report = self.run_scenario("service_down")
        self.assertTrue(report["tunnel"].startswith("ConnectionError: GPU service on this PC is not running"),
                        report["tunnel"])
        self.assertEqual(report["keeper"], "returned")
        self.assertEqual(report["spawned"], [])

    def test_remote_mode_still_uses_the_tunnel(self):
        config = json.loads((CLIENT / "config.example.json").read_text(encoding="utf-8"))
        self.write_config(mode="remote", ssh_host="gpu-box-test", local_port=self.port,
                          **{k: config[k] for k in ("opus_bitrate",)})
        (self.client / "secrets").mkdir()
        (self.client / "secrets" / "service_token.txt").write_text(TOKEN, encoding="ascii")
        (self.client / "scenario.py").write_text(SCENARIO.replace("watcher.tunnel_keeper()", "pass"), encoding="utf-8")
        r = subprocess.run([sys.executable, "scenario.py", "service_down"], cwd=self.client, capture_output=True,
                           text=True, encoding="utf-8", timeout=300)
        report = json.loads(next(l for l in r.stdout.splitlines() if l.startswith("REPORT "))[7:])
        self.assertEqual(report["mode"], "remote")
        self.assertIn("SSH tunnel to GPU box failed", report["tunnel"])
        self.assertEqual(len(report["spawned"]), 1)
        self.assertEqual(report["spawned"][0][-1], "gpu-box-test")


if __name__ == "__main__":
    unittest.main(verbosity=2)
