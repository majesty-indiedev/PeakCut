"""Original videos use the existing post queue without speech, AI or rendering. No real social posts are sent."""
import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.update(PEAKCUT_DATA=tempfile.mkdtemp(prefix="pc-original-"), DATABASE_URL="", PEAKCUT_ACCOUNTS="0",
                  PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="", PEAKCUT_AI_MODELS="", PEAKCUT_UPDATE_CHECK="0")
sys.path.insert(0, ".")
from fastapi import HTTPException
from fastapi.testclient import TestClient
from studio import accounts, auth, brain, config, ctx, db, jobs, media, posting, server


def check(name, ok):
    assert ok, name
    print("PASS " + name)


db.init()
user = auth.local_user().id
other, _ = auth._create("other@example.com", "Other", password_hash="x")
source = config.TMP_DIR / "silent.mp4"
source.parent.mkdir(parents=True, exist_ok=True)
media.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=10",
           "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)])
payload = source.read_bytes()
client = TestClient(server.app, base_url="http://127.0.0.1:8765")
headers = {"Origin": "http://127.0.0.1:8765"}

with patch.object(brain, "require_ai", side_effect=AssertionError("Originals must not require AI")), patch.object(jobs._q, "put") as queue:
    r = client.post("/api/upload", files={"file": ("my-listing.mp4", payload, "video/mp4")},
                    data={"options": '{"mode":"original"}'}, headers=headers)
    check("an original uploads without an AI key", r.status_code == 200)
    jid = r.json()["id"]
    check("original uploads enter the existing fair queue", queue.called and r.json()["kind"] == "original")
    r = client.post("/api/upload/start", json={"name": "large.mp4", "size": len(payload), "options": {"mode": "original"}}, headers=headers)
    check("multipart originals start without AI", r.status_code == 200)
    up = r.json()
    check("multipart original bytes are accepted", client.put(f'/api/upload/{up["id"]}/0', content=payload, headers=headers).status_code == 200)
    r = client.post(f'/api/upload/{up["id"]}/finish', headers=headers)
    check("multipart originals keep their mode", r.status_code == 200 and r.json()["kind"] == "original")

with ctx.as_user(user):
    job = jobs.get(jid)
    with patch.object(media, "extract_audio", side_effect=AssertionError("No extraction")), \
            patch.object(brain, "find_clips", side_effect=AssertionError("No AI")), \
            patch.object(jobs, "render_one", side_effect=AssertionError("No render")):
        jobs._run_job(job)
    original = job["original"]
    check("even a silent video is ready for posting", job["status"] == "done" and original["status"] == "done")
    check("preparing originals makes no clips or transcript", job["clips"] == [] and not (Path(job["dir"]) / "words.json").exists())
    check("original media bytes are preserved", hashlib.sha256(jobs.post_path(job, original).read_bytes()).digest() == hashlib.sha256(payload).digest())
    public = jobs.public(job)
    check("the browser sees availability without server paths", public["original_available"] and "source_path" not in public and "path" not in public["source"])
    check("originals count against the active-job limit", jobs.busy_count() == 1)  # second multipart upload is still waiting
    with patch.object(config, "TIDY", True):
        check("automatic cleanup keeps original posting media", jobs.slim(job) == 0 and jobs.post_path(job, original).is_file())

    r = server.original_text(jid, {"title": "Tsopoli listing", "description": "See this property", "hashtags": "#Ghana #property"})
    check("the original has its own editable post text", r["original"]["title"] == "Tsopoli listing" and original["hashtags"] == ["Ghana", "property"])
    check("editing the original does not create clips", job["clips"] == [])
    for aid, platform in (("yt", "youtube"), ("ig", "instagram"), ("tt", "tiktok")):
        accounts._put({"id": aid, "name": platform + " account", "platform": platform, "added": time.time()})
    result = server.add_posts({"job": jid, "clip": "original", "accounts": ["yt", "ig", "tt"], "at": time.time() + 3600})
    check("the same original queues for all three platforms", result["queued"] == 3)
    queued = [p for p in posting._mine() if p["job"] == jid]
    check("queue status is mirrored to the original", len(original["posts"]) == 3)
    check("duplicates are suppressed per account", posting.enqueue(job, original, ["yt"]) == [])
    rows = posting.schedule(time.time(), time.time() + 7200)["posts"]
    check("originals appear in the schedule as originals", len(rows) == 3 and all(p["clip"] == "original" and p["clip_ok"] for p in rows))
    yt = next(p for p in queued if p["platform"] == "youtube")
    with patch.object(accounts, "youtube_upload", return_value=("remote", "https://youtube.example/video")) as upload:
        posting._post(yt)
    check("YouTube receives the full source file", upload.call_args.args[1] == jobs.post_path(job, original))
    check("original YouTube uploads are not labelled Shorts", "#Shorts" not in upload.call_args.args[3])
    check("posting uses the edited title and description", upload.call_args.args[2] == "Tsopoli listing" and "See this property" in upload.call_args.args[3])
    check("YouTube originals wait for processing confirmation", yt["status"] == "posting" and yt["processing"])
    for platform, method in (("instagram", "instagram_upload"), ("tiktok", "tiktok_upload")):
        p = next(p for p in queued if p["platform"] == platform)
        with patch.object(accounts, method, return_value=("remote", "https://example.com/post")) as upload:
            posting._post(p)
        check(platform + " receives the original and post text", upload.call_args.args[1] == jobs.post_path(job, original) and "Tsopoli listing" in upload.call_args.args[2])
    token_url = accounts.clip_link(jid, original["file"])
    token = token_url.rsplit("/", 1)[-1][:-4]
    check("a signed platform link serves original bytes", Path(server.public_clip(token).path).read_bytes() == payload)
    check("the owner can preview the original", Path(server.original_video(jid).path).read_bytes() == payload)
    clip = {"id": "clip01", "status": "done", "file": "clip01.mp4", "title": "Short clip"}
    job["clips"].append(clip)
    check("original and clip post text remain independent", clip["title"] == "Short clip" and original["title"] == "Tsopoli listing")
    p = posting.enqueue(job, clip, ["yt"], now=True)[0]
    with patch.object(accounts, "youtube_upload", return_value=("short", "https://example.com/short")) as upload:
        posting._post(p)
    check("existing clip uploads still include Shorts", "#Shorts" in upload.call_args.args[3] and upload.call_args.args[1].parent.name == "clips")
    before = len(job["clips"])
    server.prepare_original(jid)
    check("reopening keeps original text and makes no duplicate clips", original["title"] == "Tsopoli listing" and len(job["clips"]) == before)
    jobs.load_user(user)
    check("original post text survives reloading from disk", jobs.get(jid)["original"]["title"] == "Tsopoli listing")

with ctx.as_user(other.id):
    for name, call in (("preview", lambda: server.original_video(jid)), ("text editing", lambda: server.original_text(jid, {"title": "No"})),
                       ("preparation", lambda: server.prepare_original(jid)), ("posting", lambda: server.add_posts({"job": jid, "clip": "original", "accounts": ["yt"]}))):
        try:
            call()
            refused = False
        except HTTPException as e:
            refused = e.status_code == 404
        check("another user cannot access original " + name, refused)

with ctx.as_user(user):
    old = jobs.create({"type": "file", "name": "Existing upload.mp4"}, {}, enqueue=False)
    dest = Path(old["dir"]) / "source.mp4"
    dest.write_bytes(payload)
    old.update(status="done", source_path=str(dest))
    check("existing uploaded videos can be prepared too", server.prepare_original(old["id"])["original"]["status"] == "done")
    dest.unlink()
    try:
        server.prepare_original(old["id"])
        refused = False
    except HTTPException as e:
        refused = e.status_code == 409
    check("a missing source asks for another upload", refused)

print("ALL PASSED")
