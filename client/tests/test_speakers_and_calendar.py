"""Speaker naming (speakers_ui.py, the notes wait in watcher.py) and Bitrix24 attendee lookups over MCP.

  python client\\tests\\test_speakers_and_calendar.py

Like test_single_pc.py, every scenario runs in its own Python process on a throwaway copy of client\\ with a
synthetic meeting. No windows are opened, no audio is played, no MCP server or Bitrix24 portal is contacted.
"""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

CLIENT = pathlib.Path(__file__).resolve().parents[1]
REC_NAME = "Meeting 2026-12-03_10-00-00"


def unit(i, dim=8):
    return [1.0 if k == i else 0.0 for k in range(dim)]


RESULT = {
    "duration_s": 120.0,
    "models": {"asr": {"ru": "gigaam-v3", "en": "whisper-large-v3"}, "diarization": "pyannote-community-1"},
    "speakers": {
        "SPEAKER_00": {"speech_s": 40.0, "channel_s": {"mic": 40.0, "system": 0.0}, "lang_s": {"ru": 40.0},
                       "embedding": unit(0)},
        "SPEAKER_01": {"speech_s": 45.0, "channel_s": {"mic": 0.0, "system": 45.0}, "lang_s": {"ru": 45.0},
                       "embedding": unit(1)},
        "SPEAKER_02": {"speech_s": 35.0, "channel_s": {"mic": 0.0, "system": 35.0}, "lang_s": {"ru": 35.0},
                       "embedding": unit(2)},
        "SPEAKER_03": {"speech_s": 10.0, "channel_s": {"mic": 0.0, "system": 10.0}, "lang_s": {"ru": 10.0},
                       "embedding": unit(3)},
    },
    "segments": [
        {"start": 0.0, "end": 4.0, "speaker": "SPEAKER_00", "lang": "ru", "text": "Начнём со сроков."},
        {"start": 4.0, "end": 12.0, "speaker": "SPEAKER_01", "lang": "ru", "text": "Образцы будут в пятницу."},
        {"start": 12.0, "end": 30.0, "speaker": "SPEAKER_02", "lang": "ru", "text": "Тогда тесты начнём в понедельник."},
        {"start": 30.0, "end": 31.0, "speaker": "SPEAKER_02", "lang": "ru", "text": "Да."},
        {"start": 31.0, "end": 33.0, "speaker": "SPEAKER_03", "lang": "ru", "text": "Я подключился."},
    ],
    "whisper_reference": [],
}

PRELUDE = r'''
import json, pathlib, subprocess, sys
sys.path.insert(0, ".")
spawned = []
class Recorder:
    def __init__(self, args, *a, **kw):
        spawned.append({"args": [str(x) for x in args], "flags": kw.get("creationflags", 0)})
def report(**kw):
    print("REPORT " + json.dumps(kw, ensure_ascii=False))
'''

SPEAKERS = PRELUDE + r'''
import speakers_ui
out = speakers_ui.resolve(sys.argv[1])
rows = speakers_ui.speaker_rows(out)
roster = speakers_ui.roster(out)
unnamed = [r["label"] for r in speakers_ui.unnamed(out)]
remembered, rendered = speakers_ui.save(out, {"SPEAKER_02": "Борис Иванов", "SPEAKER_03": " Гость ", "SPEAKER_01": ""})
report(out=str(out), rows=rows, roster=roster, unnamed=unnamed, remembered=remembered, rendered=rendered,
       speakers=json.loads((out / "speakers.json").read_text(encoding="utf-8")),
       profiles={k: v["meetings"] for k, v in speakers_ui.voices.load().items()},
       transcript=(out / "transcript.md").read_text(encoding="utf-8"),
       unnamed_after=[r["label"] for r in speakers_ui.unnamed(out)])
'''

WAIT = PRELUDE + r'''
import watcher
watcher.speakers_ui.subprocess.Popen = Recorder
state = watcher.load_state()
st = state[sys.argv[1]]
watcher.offer_speaker_names(sys.argv[1], st, pathlib.Path(st["out_dir"]))
st["status"] = "notes_pending"
waiting = len(watcher.notes_retries(state))
(pathlib.Path(st["out_dir"]) / watcher.speakers_ui.SKIP).touch()   # what «Позже» in the popup does
report(spawned=spawned, wait_set="names_wait_until" in st, waiting=waiting, after_later=len(watcher.notes_retries(state)))
'''

CALENDAR = PRELUDE + r'''
import watcher, bitrix
calls = []
def fake_mcp(request):
    calls.append(request)
    if "from" in request:   # Moscow times, as the MCP server returns them
        return [{"ID": 20, "NAME": "Later", "DATE_FROM": "03.12.2026 10:45:00", "DATE_TO": "03.12.2026 11:00:00", "IS_MEETING": True},
                {"ID": 10, "NAME": "Current", "DATE_FROM": "03.12.2026 10:00:00", "DATE_TO": "03.12.2026 10:40:00", "IS_MEETING": True},
                {"ID": 30, "NAME": "Обед", "DATE_FROM": "03.12.2026 10:00:00", "DATE_TO": "03.12.2026 11:00:00", "IS_MEETING": False}]
    return [{"name": "Анна Петрова", "position": None, "status": "Y"}]
bitrix._mcp = fake_mcp
meta = {"created_at": "2026-12-03T07:00:00", "duration_seconds": 3000}   # 10:00-10:50 Moscow, runs into "Later"
info = bitrix.find_participants(meta)

# an outage defers the lookup without touching the meeting; the retry writes into the renamed folder
outages = ["MCP_SIGN_IN_REQUIRED"]
def flaky(out, lookup):
    if outages:
        raise RuntimeError(outages.pop())
    return bitrix.save_participants(out, lookup)
watcher.bitrix = type("B", (), {"save_participants": staticmethod(flaky), "configured": staticmethod(lambda: True)})
state = watcher.load_state()
st = state[sys.argv[1]]
st["attendee_lookup"] = dict(meta)
watcher.claude_steps(state)   # cloud_text off: claude_steps still runs the calendar step
first = dict(st["attendee_lookup"])
renamed = pathlib.Path(st["out_dir"]).with_name("2026-12-03 Current")
pathlib.Path(st["out_dir"]).rename(renamed)
st["out_dir"] = str(renamed)
st["attendee_lookup"]["next_try"] = 0
watcher.claude_steps(state)
report(info=info, event_calls=[c for c in calls if "event_id" in c], first=first, status=st["status"],
       pending="attendee_lookup" in st, saved=json.loads((renamed / "participants.json").read_text(encoding="utf-8")))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="speakers-test-"))
        self.client = self.tmp / "client"
        shutil.copytree(CLIENT, self.client, ignore=shutil.ignore_patterns("state", "secrets", "tests", "config.json",
                                                                          "reminder_rules.json", "__pycache__"))
        (self.tmp / "server").mkdir()
        (self.tmp / "server" / "service_token.txt").write_text("test-token-not-a-secret", encoding="ascii")
        self.rec = self.tmp / "recordings" / REC_NAME
        self.rec.mkdir(parents=True)
        (self.rec / "metadata.json").write_text(json.dumps({
            "status": "completed", "created_at": "2026-12-03T07:00:00.000000", "meeting_name": "Синтетический тест",
            "duration_seconds": 120}, ensure_ascii=False), encoding="utf-8")
        self.out = self.tmp / "transcripts" / "2026-12-03 10-00"
        self.out.mkdir(parents=True)
        (self.out / "data.json").write_text(json.dumps(RESULT, ensure_ascii=False), encoding="utf-8")
        (self.client / "state").mkdir()
        (self.client / "state" / "state.json").write_text(json.dumps(
            {REC_NAME: {"status": "done", "out_dir": str(self.out), "attempts": 0}}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_config(self, **overrides):
        config = json.loads((CLIENT / "config.single_pc.example.json").read_text(encoding="utf-8"))
        config.update(recordings_dir=str(self.rec.parent), output_dir=str(self.out.parent),
                      share_dir=str(self.tmp / "shares"), owner_name="Тест Тестов",
                      notes_cmd=["claude-not-installed-in-this-test"])
        config.update(overrides)
        (self.client / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def run_child(self, script, *args):
        (self.client / "scenario.py").write_text(script, encoding="utf-8")
        r = subprocess.run([sys.executable, "scenario.py", *args], cwd=self.client, capture_output=True, text=True,
                           encoding="utf-8", timeout=120)
        line = next((l for l in r.stdout.splitlines() if l.startswith("REPORT ")), None)
        self.assertIsNotNone(line, f"no report\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}")
        return json.loads(line[7:])


class SpeakerNamingTest(Base):
    def setUp(self):
        super().setUp()
        (self.client / "state" / "voices.json").write_text(json.dumps(
            {"Анна Петрова": {"embedding": unit(1), "n": 1, "meetings": ["earlier"]}}, ensure_ascii=False), encoding="utf-8")
        (self.out / "participants.json").write_text(json.dumps({"event": "Синтетический тест", "participants": [
            {"name": "Борис Иванов", "status": "Y"}, {"name": "Вера Отказова", "status": "N"},
            {"name": "Анна Петрова", "status": "Q"}]}, ensure_ascii=False), encoding="utf-8")

    def test_rows_roster_and_save(self):
        self.write_config()
        r = self.run_child(SPEAKERS, REC_NAME)   # by recording name, as the watcher passes it
        self.assertEqual(pathlib.Path(r["out"]), self.out)
        rows = {row["label"]: row for row in r["rows"]}
        self.assertEqual([row["label"] for row in r["rows"]], ["SPEAKER_01", "SPEAKER_00", "SPEAKER_02", "SPEAKER_03"])
        self.assertEqual((rows["SPEAKER_00"]["name"], rows["SPEAKER_00"]["why"]), ("Тест Тестов", "ваш микрофон"))
        self.assertEqual(rows["SPEAKER_01"]["name"], "Анна Петрова")
        self.assertEqual(rows["SPEAKER_02"]["name"], "")
        self.assertEqual(rows["SPEAKER_02"]["samples"][0], "Тогда тесты начнём в понедельник.")   # longest first
        self.assertEqual(rows["SPEAKER_02"]["clip"], [12.0, 20.0])   # 8 s from its longest phrase
        self.assertFalse(rows["SPEAKER_03"]["enrollable"])
        self.assertEqual(r["unnamed"], ["SPEAKER_02"])   # SPEAKER_03 spoke too little to be remembered
        self.assertEqual(r["roster"], ["Тест Тестов", "Борис Иванов", "Анна Петрова"])   # declined attendee left out
        self.assertEqual(r["remembered"], ["Борис Иванов"])
        self.assertTrue(r["rendered"])
        self.assertEqual(r["speakers"], {"SPEAKER_02": "Борис Иванов", "SPEAKER_03": "Гость"})
        self.assertEqual(r["profiles"]["Борис Иванов"], [REC_NAME])   # recording name: survives folder renames
        self.assertNotIn("Гость", r["profiles"])
        self.assertIn("Борис Иванов", r["transcript"])
        self.assertIn("Гость", r["transcript"])
        self.assertEqual(r["unnamed_after"], [])

    def test_notes_wait_for_names_until_later(self):
        self.write_config(cloud_text=True, speaker_wait_min=10)
        r = self.run_child(WAIT, REC_NAME)
        self.assertEqual(len(r["spawned"]), 1)
        args = r["spawned"][0]["args"]
        self.assertEqual(pathlib.Path(args[0]).name.lower(), "pythonw.exe")   # no console window
        self.assertEqual(args[2:], ["popup", REC_NAME])
        self.assertEqual(r["spawned"][0]["flags"], subprocess.CREATE_NO_WINDOW)
        self.assertTrue(r["wait_set"])
        self.assertEqual((r["waiting"], r["after_later"]), (0, 1))

    def test_no_wait_without_cloud_text(self):
        self.write_config(cloud_text=False)
        r = self.run_child(WAIT, REC_NAME)
        self.assertEqual(len(r["spawned"]), 1)   # still offered
        self.assertFalse(r["wait_set"])

    def test_prompt_can_be_switched_off(self):
        self.write_config(cloud_text=True, speaker_prompt=False)
        r = self.run_child(WAIT, REC_NAME)
        self.assertEqual(r["spawned"], [])
        self.assertFalse(r["wait_set"])


class CalendarTest(Base):
    def test_mcp_matching_and_deferred_retry(self):
        self.write_config(cloud_text=False)
        (self.client / "secrets").mkdir()
        (self.client / "secrets" / "bitrix_mcp.json").write_text(json.dumps({"endpoint": "https://mcp.example.test/mcp"}),
                                                                 encoding="utf-8")
        r = self.run_child(CALENDAR, REC_NAME)
        self.assertEqual(r["info"]["event"], "Current")   # the later meeting does not win by overlapping the tail
        self.assertEqual(r["event_calls"][0], {"event_id": 10})
        self.assertEqual(r["first"]["attempts"], 1)   # MCP_SIGN_IN_REQUIRED deferred the lookup
        self.assertEqual(r["status"], "done")          # the meeting itself was not held back
        self.assertFalse(r["pending"])
        self.assertEqual(r["saved"]["participants"][0]["name"], "Анна Петрова")


if __name__ == "__main__":
    unittest.main(verbosity=2)
