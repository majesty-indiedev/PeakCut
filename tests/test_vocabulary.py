"""Vocabulary corrections preserve timing and originals, and cannot cross account boundaries."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.update(PEAKCUT_DATA=tempfile.mkdtemp(prefix="pc-vocabulary-"), DATABASE_URL="", PEAKCUT_ACCOUNTS="1",
                  PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0", PEAKCUT_VERIFY_EMAIL="0",
                  PEAKCUT_AI_PROVIDER="ollama", PEAKCUT_AI_MODELS="test-model", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient
from studio import auth, brain, ctx, db, jobs, media, server, vocabulary
import numpy as np

fails = []
def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        fails.append(name)

def rejects(value):
    try:
        vocabulary.clean(value)
    except ValueError:
        return True
    return False

spec = "Tsopoli\nChopoli => Tsopoli\nEstates Masters => Estate Masters"
check("names and explicit phrase mappings survive validation", vocabulary.clean(spec) == spec)
check("invalid input types are rejected", all(rejects(v) for v in (None, {}, [])))
check("facts and oversized vocabularies are rejected", all(rejects(v) for v in ("100 => 200", "a => ", "x" * 3001, "a\n" * 51)))
_, aliases = vocabulary.entries(spec)
words = [{"w": "CHOPOLI's,", "s": 1, "e": 2}, {"w": "Estates", "s": 2.1, "e": 2.4}, {"w": "Masters.", "s": 2.5, "e": 3}]
fixed, changes = vocabulary.enforce(words, aliases)
check("case and possessives are corrected", fixed[0]["w"] == "Tsopoli's,")
check("phrase corrections keep the complete original time span", fixed[1] == {"w": "Estate", "s": 2.1, "e": 2.4} and fixed[2] == {"w": "Masters.", "s": 2.5, "e": 3})
check("original input is not mutated", words[0]["w"] == "CHOPOLI's,")
check("unrelated substrings and numbers stay unchanged", vocabulary.replace("Chopolian costs 200", aliases) == "Chopolian costs 200")
check("compound hashtags use confirmed name spellings", vocabulary.tag("chopolieconomy", aliases) == "Tsopolieconomy")
check("hashtags inside descriptions are corrected without changing ordinary substrings", vocabulary.post_text("Chopolian #chopolieconomy", aliases) == "Chopolian #Tsopolieconomy")
check("each replacement has an audit record", len(changes) == 2 and changes[0]["before"] == "CHOPOLI's,")

saved_ask = brain.ask_ai
calls = []
def fake_ask(prompt, *a, **k):
    calls.append(prompt)
    return [{"heard": "Chopoli", "name": "Tsopoli", "confidence": "high"},
            {"heard": "costs", "name": "millions", "confidence": "high"}], "test", 10
brain.ask_ai = fake_ask
spoken = [{"w": "Chopoli", "s": 0, "e": 1}, {"w": "land", "s": 1, "e": 2}]
learned, pending = vocabulary.resolve(spoken, "Tsopoli")
check("AI can approve a close supplied name", learned == {"Chopoli": "Tsopoli"})
check("the model cannot invent additional substitutions", "costs" not in learned)
check("explicit corrections do not need an AI call", vocabulary.resolve(spoken, "Chopoli => Tsopoli")[0] == {"Chopoli": "Tsopoli"} and len(calls) == 1)
brain.ask_ai = lambda *a, **k: ([{"heard": "Chopoli", "name": "Tsopoli", "confidence": "uncertain"}], "test", 1)
learned, pending = vocabulary.resolve(spoken, "Tsopoli")
check("uncertain matches stay unchanged for review", not learned and pending == [{"before": "Chopoli", "after": "Tsopoli"}])
brain.ask_ai = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))
learned, pending = vocabulary.resolve(spoken, "Tsopoli")
check("AI failure preserves words and returns a review suggestion", not learned and bool(pending))
brain.ask_ai = saved_ask

check("upload options preserve vocabulary", jobs.clean_options({"vocabulary": spec})["vocabulary"] == spec)
check("blank vocabulary can clear existing settings", jobs.clean_options({"vocabulary": ""}) == {"vocabulary": ""})
db.init()
u, _ = auth._create("vocab@example.com", "Vocabulary", password_hash="x")
v, _ = auth._create("other-vocab@example.com", "Other", password_hash="x")
with ctx.as_user(u.id):
    job = jobs.create({"type": "file", "path": "", "name": "tour.mp4"}, {}, enqueue=False)
    job.update(status="done", clips=[{"id": "clip01", "start": 0, "end": 20, "status": "done", "title": "Chopoli tour", "hook": "Chopoli's future", "description": "Land in Chopoli", "hashtags": ["Chopoli"], "fixed_words": spoken}])
    folder = Path(job["dir"])
    (folder / "words.json").write_text(json.dumps(spoken), encoding="utf-8")
    jobs.save(job)
base = "https://clips.example.com"
client = TestClient(server.app, base_url=base)
client.cookies.set(auth.COOKIE, auth.start_session(u.id))
other = TestClient(server.app, base_url=base)
other.cookies.set(auth.COOKIE, auth.start_session(v.id))
headers = {"Origin": base}
queued = []
original_render = jobs.request_render
jobs.request_render = lambda *a: queued.append(a)
r = client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": "Chopoli => Tsopoli"}, headers=headers)
check("owner can apply corrections to an existing video", r.status_code == 200)
check("existing transcript spelling and timing are updated", json.loads((folder / "words.json").read_text())[0] == {"w": "Tsopoli", "s": 0, "e": 1})
backup = (folder / "words.original.json").read_bytes()
check("untouched transcript is preserved separately", json.loads(backup) == spoken)
clip = job["clips"][0]
check("all generated post text uses the confirmed name", clip["title"] == "Tsopoli tour" and clip["hook"] == "Tsopoli's future" and clip["description"] == "Land in Tsopoli" and clip["hashtags"] == ["Tsopoli"])
check("old caption caches are invalidated and clips queued", "fixed_words" not in clip and len(queued) == 1)
check("corrections are visible in the job audit", bool(r.json().get("vocabulary_changes")))
r = client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": "Chopoli => Tsopolly"}, headers=headers)
check("revising a correction updates all post text", r.status_code == 200 and clip["title"] == "Tsopolly tour" and clip["hook"] == "Tsopolly's future" and clip["description"] == "Land in Tsopolly" and clip["hashtags"] == ["Tsopolly"])
client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": "Chopoli => Tsopoli"}, headers=headers)
r = other.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": "Chopoli => Wrong"}, headers=headers)
check("another account cannot correct this transcript", r.status_code == 404)
r = client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": "100 => 200"}, headers=headers)
check("invalid corrections are rejected without changing originals", r.status_code == 400 and (folder / "words.original.json").read_bytes() == backup)
job["status"] = "running"
r = client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": ""}, headers=headers)
check("a running video cannot be edited", r.status_code == 400)
job["status"] = "done"
r = client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": ""}, headers=headers)
check("clearing vocabulary restores the original transcript", r.status_code == 200 and json.loads((folder / "words.json").read_text()) == spoken and (folder / "words.original.json").read_bytes() == backup)
check("clearing vocabulary restores original post text", clip["title"] == "Chopoli tour" and clip["hook"] == "Chopoli's future" and clip["description"] == "Land in Chopoli" and clip["hashtags"] == ["Chopoli"])
clip["title"] = "Headline written by the agent"
client.put(f"/api/jobs/{job['id']}/vocabulary", json={"vocabulary": "Chopoli => Tsopolly"}, headers=headers)
check("an agent's later text edits are retained", clip["title"] == "Headline written by the agent")
with ctx.as_user(u.id):
    legacy = jobs.create({"type": "file", "path": "", "name": "legacy.mp4"}, {"vocabulary": "Chopoli => Tsopoli"}, enqueue=False)
    legacy.update(status="done", vocabulary_aliases={"Chopoli": "Tsopoli"}, clips=[{"id": "clip01", "start": 0, "end": 20, "status": "done", "title": "Tsopoli tour", "hook": "Tsopoli's future", "description": "Land in Tsopoli", "hashtags": ["Tsopoli"]}])
    ld = Path(legacy["dir"])
    (ld / "words.json").write_text(json.dumps(spoken), encoding="utf-8")
    jobs.save(legacy)
r = client.put(f"/api/jobs/{legacy['id']}/vocabulary", json={"vocabulary": "Chopoli => Tsopolly"}, headers=headers)
check("already-corrected legacy clip text can be revised", r.status_code == 200 and legacy["clips"][0]["title"] == "Tsopolly tour")
jobs.request_render = original_render

resume_file = folder / "resume-originals.json"
resume_words = [{"w": "land", "s": float(i), "e": i + .8} for i in range(60)]
resume_file.write_text(json.dumps(resume_words), encoding="utf-8")
blocks = [(0, 30*16000), (30*16000, 60*16000)]
if hasattr(jobs, "resume_originals"):
    prefix = jobs.resume_originals(resume_file, blocks, 1, True)
    check("an unfinished original block is trimmed on resume", len(prefix) == 30 and prefix[-1]["s"] == 29)
    check("retranscribing the block cannot duplicate original words", len(prefix + resume_words[30:]) == 60)
    check("resume before the first checkpoint keeps no unfinished words", jobs.resume_originals(resume_file, blocks, 0, True) == [])
else:
    check("an unfinished original block is trimmed on resume", False)

# The same correction must reach clip selection on the real pipeline path.
media.probe = lambda p: {"duration": 60.0, "width": 1920, "height": 1080}
media.save_thumb = lambda *a, **k: False
media.extract_audio = lambda *a, **k: None
media.load_audio = lambda p: np.zeros(60 * 16000, dtype=np.float32)
media.loudness_per_second = lambda a: np.zeros(60)
seen = []
brain.find_clips = lambda words, *a, **k: (seen.append(words[0]["w"]) or [], {"model": "test", "tokens": 0})
jobs.slim = lambda *a, **k: 0
with ctx.as_user(u.id):
    pipeline = jobs.create({"type": "file", "path": "", "name": "pipeline.mp4"}, {"vocabulary": "Chopoli => Tsopoli"}, enqueue=False)
    d = Path(pipeline["dir"])
    src = d / "source.mp4"; src.write_bytes(b"x" * 1000)
    pipeline["source"]["path"] = str(src)
    pipeline["options"]["force"] = True
    original_words = [{"w": "Chopoli" if i == 0 else "land", "s": float(i), "e": i + .8} for i in range(60)]
    (d / "words.json").write_text(json.dumps(original_words), encoding="utf-8")
    jobs._run_job(pipeline)
check("clip selection receives corrected names", seen == ["Tsopoli"])
check("pipeline retains the original transcript", json.loads((d / "words.original.json").read_text())[0]["w"] == "Chopoli")
check("pipeline saves corrected timed words", json.loads((d / "words.json").read_text())[0] == {"w": "Tsopoli", "s": 0.0, "e": .8})
print("ALL PASSED" if not fails else f"{len(fails)} FAILED")
sys.exit(bool(fails))
