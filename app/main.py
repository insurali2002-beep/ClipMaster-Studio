"""
ClipMaster Studio — FastAPI + FFmpeg + yt-dlp backend (v3.0)

What it does
------------
- Paste a YouTube link of YOUR OWN video (confirmation checkbox required)
  -> server-side download with yt-dlp (max 1080p) in the background with
  progress, then split into parts of at most 10 minutes.
- Or upload a video file directly (MP4/MOV/MKV/WebM, streamed to disk).
- Every part keeps the original title verbatim + "Part 01, Part 02, ...".
- Horizontal 16:9 and/or Vertical 9:16 export. No upscaling: a 720p
  source stays 720p-class; vertical output is capped the same way.
- Horizontal/vertical flip, brightness, contrast, saturation and
  6 filters (Original, Warm, Cool, Vivid, Black & White, Vintage).
- Background render workers: at most 2 FFmpeg processes at once,
  idempotent render start (the same part never renders twice),
  progress polling, page reload resumes showing progress, stuck/failed
  renders can be retried with the "আবার render করুন" button.
- Stream-copy fast path when no effect requires re-encoding.
- Finished parts are kept 7 days; cleanup NEVER deletes a finished
  part early (it only removes whole jobs older than the retention
  period). The source file is deleted after all parts are done.
- Durable job store on disk (data/jobs/<id>.json) so status survives
  a server restart. Filename sanitisation + path-traversal protection.
- Honest Bengali error messages (private / age-restricted / bot-check /
  too-large YouTube failures, missing part files, render failures).

NOT included: Facebook "Share" upload. That needs a Meta developer app
+ App Review on your own hosting; it is not faked here.
"""
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CLIPMASTER_DATA_DIR", ROOT / "data"))
UPLOADS = DATA / "uploads"
OUTPUTS = DATA / "outputs"
JOBSTORE = DATA / "jobs"
for _p in (UPLOADS, OUTPUTS, JOBSTORE):
    _p.mkdir(parents=True, exist_ok=True)

# Conservative defaults for Render Free (512 MB RAM / ephemeral disk).
# Increase only after moving to persistent storage and a larger instance.
MAX_UPLOAD_MB = int(os.environ.get("CLIPMASTER_MAX_UPLOAD_MB", "512"))
MAX_DOWNLOAD_MB = int(os.environ.get("CLIPMASTER_MAX_DOWNLOAD_MB", "512"))
MAX_ACTIVE_JOBS = max(1, int(os.environ.get("CLIPMASTER_MAX_ACTIVE_JOBS", "2")))
RETENTION_DAYS = float(os.environ.get("CLIPMASTER_RETENTION_DAYS", "7"))
RENDER_TIMEOUT_SEC = int(os.environ.get("CLIPMASTER_RENDER_TIMEOUT_SEC", str(15 * 60)))
# One FFmpeg process is a safer default for the small Free instance.
MAX_PARALLEL_RENDERS = max(1, int(os.environ.get("CLIPMASTER_MAX_PARALLEL_RENDERS", "1")))
USE_NVENC_ENV = os.environ.get("CLIPMASTER_ENCODER", "auto").lower()
ALLOWED_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
ALLOWED_FILTERS = {"none", "warm", "cool", "vivid", "mono", "vintage"}
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com",
                 "music.youtube.com", "youtu.be", "www.youtube-nocookie.com"}

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s clipmaster: %(message)s")
log = logging.getLogger("clipmaster")

app = FastAPI(title="ClipMaster Studio API", version="3.1.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

_lock = threading.RLock()
_jobs: dict = {}
_active_renders: set = set()          # (job_id, part_id) currently rendering
_active_processes: dict = {}          # (job_id, part_id) -> FFmpeg Popen
_render_pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL_RENDERS,
                                  thread_name_prefix="render")
_download_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="download")


@app.middleware("http")
async def security_headers(request, call_next):
    path = request.url.path
    public_paths = {"/", "/login", "/register", "/history", "/admin", "/privacy", "/terms", "/contact", "/about", "/auth.html", "/api/health", "/api/config"}
    if not path.startswith("/static/") and path not in public_paths:
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        base = os.environ.get("SUPABASE_URL", "").rstrip("/")
        key = os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")
        if not token or not base or not key:
            if path in ("/", "/history"):
                from fastapi.responses import RedirectResponse
                return RedirectResponse("/login", status_code=302)
            return JSONResponse({"detail": "লগইন করুন।"}, status_code=401)
        try:
            import httpx
            async with httpx.AsyncClient(timeout=10) as client:
                res = await client.get(base + "/auth/v1/user", headers={"apikey": key, "Authorization": "Bearer " + token})
            user = res.json() if res.status_code == 200 else {}
            if not user.get("id"): raise ValueError("invalid session")
        except Exception:
            if path in ("/", "/history"):
                from fastapi.responses import RedirectResponse
                return RedirectResponse("/login", status_code=302)
            return JSONResponse({"detail": "সেশন শেষ হয়েছে। আবার লগইন করুন।"}, status_code=401)
        request.state.user = user
        match = re.search(r"/(?:api/jobs|download|download-zip)/([a-f0-9]{12})(?:/|$)", path)
        if match:
            job = load_job(match.group(1))
            if not job or job.get("user_id") != user["id"]:
                return JSONResponse({"detail": "এই কাজটি পাওয়া যায়নি।"}, status_code=404)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# ---------------------------------------------------------------- helpers
def sanitize_title(raw: str, fallback: str = "video") -> str:
    """Filesystem-safe version of a title. Keeps Bengali/other letters and
    spaces; only removes characters that are illegal in file names."""
    name = Path(str(raw or "")).name
    name = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if name.lower() in ("mp4", "mov", "mkv", "webm"):
        name = ""
    if name.lower().endswith(tuple(ALLOWED_EXTS)):
        name = name.rsplit(".", 1)[0].strip(" .")
    return (name[:120].strip() or fallback)


def split_count(duration: float, chunk_seconds: float) -> int:
    if duration <= 0 or chunk_seconds <= 0:
        return 0
    return int(math.ceil(duration / chunk_seconds))


def even(n: float) -> int:
    n = int(round(n))
    return max(2, n - (n % 2))


def probe(path: Path) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration,size:format_tags=title:"
         "stream=width,height,codec_type,codec_name,avg_frame_rate,r_frame_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=120)
    if proc.returncode:
        raise RuntimeError("ভিডিও ফাইলটি পড়া যাচ্ছে না। ফাইলটি ঠিক আছে কিনা দেখুন।")
    data = json.loads(proc.stdout)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or 0)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fps = None
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            val = float(Fraction(video.get(key) or "0/1"))
            if val > 0:
                fps = round(val, 2)
                break
        except Exception:
            pass
    try:
        size = int(fmt.get("size") or 0)
    except Exception:
        size = 0
    if not size and Path(path).exists():
        size = Path(path).stat().st_size
    title = (fmt.get("tags") or {}).get("title") or Path(path).stem
    return {"duration": round(duration, 3), "width": video.get("width"),
            "height": video.get("height"), "fps": fps,
            "codec": video.get("codec_name"),
            "audio_codec": audio.get("codec_name"),
            "size_bytes": size, "title": title,
            "has_audio": bool(audio)}


def detect_nvenc() -> bool:
    """NVENC counts as available only if a real 1-frame test encode
    succeeds. (ffmpeg can LIST h264_nvenc on machines with no NVIDIA
    GPU at all — trusting the list alone breaks every job there.)"""
    if USE_NVENC_ENV == "cpu":
        return False
    try:
        listed = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                                capture_output=True, text=True, timeout=15).stdout
        if "h264_nvenc" not in listed:
            return False
        test = subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=black:s=64x64:d=0.1",
             "-c:v", "h264_nvenc", "-f", "null", "-"],
            capture_output=True, text=True, timeout=30)
        return test.returncode == 0
    except Exception:
        return False


NVENC_AVAILABLE = detect_nvenc()
log.info("encoder: %s", "h264_nvenc" if (NVENC_AVAILABLE and USE_NVENC_ENV != "cpu")
         else "libx264 (CPU)")


def encoder_args():
    if NVENC_AVAILABLE and USE_NVENC_ENV in ("auto", "nvenc"):
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22"]


FILTER_MAP = {"none": "", "warm": "colorbalance=rs=0.08:gs=0.02:bs=-0.05",
              "cool": "colorbalance=rs=-0.04:gs=0.01:bs=0.08",
              "vivid": "eq=saturation=1.35:contrast=1.08",
              "mono": "hue=s=0", "vintage": "curves=vintage"}


def canvas_size(fmt: str, src_w: int, src_h: int):
    """Output canvas without upscaling.
    Horizontal: 16:9 canvas whose height never exceeds the source
    height (capped at 1080) — a 1280x720 source gives 1280x720.
    Vertical: 9:16 canvas whose height never exceeds the source
    height (capped at 1920) — a 1280x720 source gives 404x720."""
    src_w = int(src_w or 1280)
    src_h = int(src_h or 720)
    if fmt == "horizontal":
        h = even(min(1080, src_h))
        w = even(h * 16 / 9)
        if w > 1920:
            w = 1920
            h = even(w * 9 / 16)
        return w, h
    h = even(min(1920, src_h))
    w = even(h * 9 / 16)
    return w, h


def build_vf(fmt, src_w, src_h, hflip, vflip,
             brightness, contrast, saturation, filter_name) -> str:
    chain = []
    if hflip:
        chain.append("hflip")
    if vflip:
        chain.append("vflip")
    chain.append(f"eq=brightness={brightness}:contrast={contrast}:saturation={saturation}")
    extra = FILTER_MAP.get(filter_name, "")
    if extra:
        chain.append(extra)
    w, h = canvas_size(fmt, src_w, src_h)
    if fmt == "horizontal":
        # Fit inside the canvas (never upscale), pad to exact 16:9.
        chain += [f"scale={w}:{h}:force_original_aspect_ratio=decrease",
                  f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    else:
        # Fill the 9:16 canvas, center-crop (disclosed in the UI).
        chain += [f"scale={w}:{h}:force_original_aspect_ratio=increase",
                  f"crop={w}:{h}", "setsar=1"]
    return ",".join(chain)


def needs_reencode(settings: dict, fmt: str, info: dict) -> bool:
    if (settings["hflip"] or settings["vflip"]
            or abs(settings["brightness"]) > 1e-9
            or abs(settings["contrast"] - 1) > 1e-9
            or abs(settings["saturation"] - 1) > 1e-9
            or settings["filter"] != "none"):
        return True
    w, h = info.get("width") or 0, info.get("height") or 0
    if not w or not h:
        return True
    ar = w / h
    target = 16 / 9 if fmt == "horizontal" else 9 / 16
    if abs(ar - target) / target > 0.02:
        return True
    if info.get("codec") != "h264":
        return True
    if info.get("has_audio") and info.get("audio_codec") != "aac":
        return True
    return False


def validate_settings(minutes, brightness, contrast, saturation,
                      filter_name, formats) -> dict:
    try:
        minutes = float(minutes)
    except Exception:
        raise HTTPException(400, "ক্লিপের দৈর্ঘ্য সংখ্যা হতে হবে।")
    if not (0.1 <= minutes <= 10):
        raise HTTPException(400, "প্রতিটি পার্ট সর্বোচ্চ ১০ মিনিট হতে পারে "
                                 "(০.১ থেকে ১০ মিনিটের মধ্যে দিন)।")
    out = {"minutes": minutes}
    for label, val, lo, hi, key in (
            ("Brightness", brightness, -1.0, 1.0, "brightness"),
            ("Contrast", contrast, 0.5, 2.0, "contrast"),
            ("Saturation", saturation, 0.0, 2.0, "saturation")):
        try:
            v = float(val)
        except Exception:
            raise HTTPException(400, f"{label} সংখ্যা হতে হবে।")
        if not (lo <= v <= hi):
            raise HTTPException(400, f"{label} {lo} থেকে {hi}-এর মধ্যে হতে হবে।")
        out[key] = v
    if filter_name not in ALLOWED_FILTERS:
        raise HTTPException(400, "অজানা ফিল্টার।")
    if formats not in ("both", "horizontal", "vertical"):
        raise HTTPException(400, "ভুল আউটপুট ফরম্যাট।")
    out["filter"] = filter_name
    out["formats"] = (["horizontal", "vertical"] if formats == "both"
                      else [formats])
    return out


# ---------------------------------------------------------------- job store
def save_job(job_id: str):
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        job["updated_at"] = time.time()
        tmp = JOBSTORE / f"{job_id}.json.tmp"
        tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        tmp.replace(JOBSTORE / f"{job_id}.json")


def load_job(job_id: str):
    with _lock:
        if job_id in _jobs:
            return _jobs[job_id]
    p = JOBSTORE / f"{job_id}.json"
    if p.exists():
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
            with _lock:
                _jobs[job_id] = job
            return job
        except Exception:
            return None
    return None


def update_job(job_id: str, **fields):
    with _lock:
        if job_id in _jobs:
            _jobs[job_id].update(fields)
    save_job(job_id)


def part_path(job_id: str, part: dict) -> Path:
    return OUTPUTS / job_id / Path(part["file"]).name


def reconcile(job: dict):
    """Fix up part states against reality on disk:
    - a 'rendering' part whose file is actually complete -> done
    - a 'rendering' part with no live worker (e.g. after a restart)
      and no complete file -> failed, so the retry button appears
    - a 'done' part whose file vanished -> missing, with a Bengali
      reason on the card instead of a dead Download button."""
    job_id = job["job_id"]
    changed = False
    for part in job.get("parts", []):
        path = part_path(job_id, part)
        if part["status"] == "rendering":
            complete = False
            if path.exists() and path.stat().st_size > 0:
                try:
                    info = probe(path)
                    complete = abs(info["duration"] - part["duration"]) <= 2.0
                    if complete:
                        part["size_bytes"] = path.stat().st_size
                        part["real_duration"] = info["duration"]
                except Exception:
                    complete = False
            if complete:
                part.update(status="done", progress=100, error=None)
                changed = True
            elif (job_id, part["id"]) not in _active_renders:
                part.update(status="failed", progress=0,
                            error="রেন্ডার মাঝপথে বন্ধ হয়ে গেছে। "
                                  "“আবার render করুন” চাপ দিন।")
                changed = True
        elif part["status"] == "done":
            if not path.exists() or path.stat().st_size == 0:
                part.update(status="missing",
                            error="এই পার্টের ফাইলটি সার্ভারে আর নেই "
                                  "(মেয়াদ শেষ বা সার্ভার রিস্টার্ট)। "
                                  "ভিডিওটি আবার দিয়ে নতুন করে বানান।")
                changed = True
    if job.get("parts") and job.get("status") != "cancelled":
        statuses = [p["status"] for p in job["parts"]]
        if all(s == "done" for s in statuses):
            if job.get("status") != "done":
                job.update(status="done", progress=100, stage="সম্পন্ন")
                changed = True
        elif job.get("status") == "done" and any(
                s in ("failed", "missing", "pending", "rendering")
                for s in statuses):
            job.update(status="processing", stage="কিছু পার্ট বাকি আছে")
            changed = True
    if changed:
        save_job(job_id)
    return job


def public_job(job: dict) -> dict:
    reconcile(job)
    out = {k: v for k, v in job.items() if k != "source_path"}
    return out


def cleanup_old_jobs():
    """Retention: remove WHOLE jobs older than RETENTION_DAYS.
    A finished part of a younger job is never deleted early."""
    if RETENTION_DAYS <= 0:
        return
    cutoff = time.time() - RETENTION_DAYS * 86400
    removed = 0
    for p in JOBSTORE.glob("*.json"):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if float(job.get("created_at") or 0) >= cutoff:
            continue
        job_id = job.get("job_id") or p.stem
        shutil.rmtree(OUTPUTS / job_id, ignore_errors=True)
        (OUTPUTS / f"{job_id}.zip").unlink(missing_ok=True)
        src = job.get("source_path")
        if src:
            Path(src).unlink(missing_ok=True)
        p.unlink(missing_ok=True)
        with _lock:
            _jobs.pop(job_id, None)
        removed += 1
    if removed:
        log.info("retention cleanup removed %d whole old jobs", removed)


def _cleanup_loop():
    while True:
        time.sleep(3600)
        try:
            cleanup_old_jobs()
        except Exception:
            log.exception("cleanup failed")


# ---------------------------------------------------------------- rendering
def plan_parts(job: dict, info: dict):
    settings = job["settings"]
    duration = info["duration"]
    chunk = max(1.0, settings["minutes"] * 60.0)
    count = split_count(duration, chunk)
    base = sanitize_title(job["title"])
    parts = []
    for idx in range(count):
        start = idx * chunk
        length = min(chunk, duration - start)
        for fmt in settings["formats"]:
            suffix = "16x9" if fmt == "horizontal" else "9x16"
            name = f"{base} Part {idx + 1:02d} {suffix}.mp4"
            parts.append({
                "id": f"p{idx + 1:02d}-{suffix}",
                "part": idx + 1, "format": fmt,
                "label": "16:9 Horizontal" if fmt == "horizontal"
                         else "9:16 Vertical",
                "start": round(start, 3), "duration": round(length, 3),
                "name": name, "file": name,
                "status": "pending", "progress": 0,
                "size_bytes": None, "real_duration": None,
                "error": None, "attempts": 0,
            })
    job["parts"] = parts
    job["total_parts"] = count


def start_renders(job_id: str):
    """Idempotent: parts already rendering/done are never re-queued."""
    job = load_job(job_id)
    if job is None:
        return
    reconcile(job)
    for part in job.get("parts", []):
        if part["status"] in ("pending", "failed"):
            with _lock:
                key = (job_id, part["id"])
                if key in _active_renders:
                    continue
                _active_renders.add(key)
                part["status"] = "rendering"
                part["progress"] = 0
                part["error"] = None
                part["attempts"] = int(part.get("attempts") or 0) + 1
            save_job(job_id)
            _render_pool.submit(_render_part, job_id, part["id"])


def _render_part(job_id: str, part_id: str):
    try:
        job = load_job(job_id)
        if not job or job.get("status") == "cancelled":
            return
        part = next(p for p in job["parts"] if p["id"] == part_id)
        settings = job["settings"]
        info = job["source_info"]
        source = Path(job["source_path"])
        if not source.exists():
            raise RuntimeError("সোর্স ভিডিও ফাইলটি সার্ভারে আর নেই। "
                               "ভিডিওটি আবার দিন।")
        outdir = OUTPUTS / job_id
        outdir.mkdir(parents=True, exist_ok=True)
        target = part_path(job_id, part)
        tmp = target.with_suffix(".part.mp4")
        start, length = part["start"], part["duration"]

        if needs_reencode(settings, part["format"], info):
            vf = build_vf(part["format"], info.get("width"), info.get("height"),
                          settings["hflip"], settings["vflip"],
                          settings["brightness"], settings["contrast"],
                          settings["saturation"], settings["filter"])
            cmd = ["ffmpeg", "-y", "-ss", str(start), "-i", str(source),
                   "-t", str(length), "-vf", vf, *encoder_args(),
                   "-c:a", "aac", "-b:a", "160k",
                   "-movflags", "+faststart",
                   "-progress", "pipe:1", "-nostats", str(tmp)]
        else:
            # Stream-copy fast path: no effects, matching aspect/codec.
            cmd = ["ffmpeg", "-y", "-ss", str(start), "-i", str(source),
                   "-t", str(length), "-c", "copy",
                   "-avoid_negative_ts", "make_zero",
                   "-movflags", "+faststart",
                   "-progress", "pipe:1", "-nostats", str(tmp)]

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        with _lock:
            _active_processes[(job_id, part_id)] = proc
        deadline = time.time() + RENDER_TIMEOUT_SEC
        last_save = 0.0
        timed_out = False
        assert proc.stdout is not None
        for line in proc.stdout:
            if time.time() > deadline:
                timed_out = True
                proc.kill()
                break
            m = re.match(r"out_time_ms=(\d+)", line.strip())
            if m and length > 0:
                pct = min(99, int(int(m.group(1)) / 1e6 / length * 100))
                if pct != part["progress"] and time.time() - last_save > 1:
                    part["progress"] = pct
                    _update_overall_progress(job)
                    save_job(job_id)
                    last_save = time.time()
        proc.wait(timeout=60)
        latest = load_job(job_id)
        if latest and latest.get("status") == "cancelled":
            tmp.unlink(missing_ok=True)
            return
        if timed_out:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(
                f"রেন্ডার {RENDER_TIMEOUT_SEC // 60} মিনিটের বেশি সময় নিচ্ছিল, "
                "তাই বন্ধ করা হয়েছে। “আবার render করুন” চাপ দিন।")
        if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            tail = ""
            try:
                tail = (proc.stderr.read() or "").strip().splitlines()[-1:]
                tail = tail[0] if tail else ""
            except Exception:
                pass
            log.error("render failed job %s part %s: %s", job_id, part_id, tail)
            tmp.unlink(missing_ok=True)
            raise RuntimeError("রেন্ডার ব্যর্থ হয়েছে। “আবার render করুন” চাপ দিন।")
        tmp.replace(target)
        real = probe(target)
        part.update(status="done", progress=100, error=None,
                    size_bytes=target.stat().st_size,
                    real_duration=real["duration"])
        log.info("job %s part %s done (%d bytes)", job_id, part_id,
                 part["size_bytes"])
    except Exception as e:
        log.exception("render error job %s part %s", job_id, part_id)
        try:
            job = load_job(job_id)
            part = next(p for p in job["parts"] if p["id"] == part_id)
            if job.get("status") == "cancelled":
                part.update(status="cancelled", progress=0,
                            error="ব্যবহারকারী কাজটি বন্ধ করেছেন।")
            else:
                part.update(status="failed", progress=0, error=str(e)[:300])
        except Exception:
            pass
    finally:
        with _lock:
            _active_renders.discard((job_id, part_id))
            _active_processes.pop((job_id, part_id), None)
        job = load_job(job_id)
        if job is not None:
            _update_overall_progress(job)
            reconcile(job)
            save_job(job_id)
            _maybe_delete_source(job)


def _update_overall_progress(job: dict):
    parts = job.get("parts") or []
    if not parts:
        return
    total = sum(100 if p["status"] == "done" else p.get("progress", 0)
                for p in parts)
    job["progress"] = int(total / len(parts))
    done = sum(1 for p in parts if p["status"] == "done")
    job["stage"] = f"রেন্ডার হচ্ছে… {done}/{len(parts)} পার্ট তৈরি"


def _maybe_delete_source(job: dict):
    """Source may be deleted once every part is done (parts stay)."""
    parts = job.get("parts") or []
    if parts and all(p["status"] == "done" for p in parts):
        src = job.get("source_path")
        if src and Path(src).exists():
            Path(src).unlink(missing_ok=True)
            job["source_deleted"] = True
            save_job(job["job_id"])
            log.info("job %s source deleted after all parts done",
                     job["job_id"])


def prepare_and_render(job_id: str):
    """Probe the source, plan parts, start background renders."""
    job = load_job(job_id)
    try:
        if job.get("status") == "cancelled":
            return
        info = probe(Path(job["source_path"]))
        if info["duration"] <= 0:
            raise RuntimeError("ভিডিওর দৈর্ঘ্য পড়া যাচ্ছে না।")
        job["source_info"] = info
        if job.get("source_type") == "upload" and not job.get("title_locked"):
            job["title"] = job.get("title") or info["title"]
        plan_parts(job, info)
        if job.get("status") == "cancelled":
            return
        job.update(status="processing", progress=0, stage="রেন্ডার শুরু হচ্ছে…")
        save_job(job_id)
        start_renders(job_id)
    except Exception as e:
        log.exception("prepare failed job %s", job_id)
        update_job(job_id, status="error", stage="ব্যর্থ",
                   error=str(e)[:300])


# ---------------------------------------------------------------- YouTube
def youtube_video_id(url: str):
    """Accept common YouTube watch, short, live and embed URL variants."""
    try:
        u = urlparse((url or "").strip())
    except Exception:
        return None
    host = (u.hostname or "").lower().rstrip(".")
    canonical_host = host[4:] if host.startswith("www.") else host
    if canonical_host not in {
            "youtube.com", "m.youtube.com", "music.youtube.com",
            "youtu.be", "youtube-nocookie.com"}:
        return None
    if canonical_host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    else:
        qs = parse_qs(u.query)
        vid = (qs.get("v") or [None])[0]
        if not vid:
            match = re.match(r"/(shorts|live|embed)/([A-Za-z0-9_-]{11})(?:/|$)",
                             u.path)
            vid = match.group(2) if match else None
    return vid if vid and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
def bengali_youtube_error(msg: str) -> str:
    m = (msg or "").lower()
    if "private" in m:
        return "এই ভিডিওটি Private — ডাউনলোড করা যাবে না। নিজের ভিডিও হলে Public/Unlisted করে আবার চেষ্টা করুন।"
    if "age" in m or "confirm your age" in m:
        return "এই ভিডিওতে বয়স-সীমা (age restriction) আছে — লগইন ছাড়া ডাউনলোড করা যাচ্ছে না।"
    if "sign in" in m or "bot" in m or "login" in m:
        return "YouTube এই সার্ভার থেকে স্বয়ংক্রিয় ডাউনলোড ব্লক করেছে (sign in/bot check)। এই লিংক দিয়ে এখন পার্ট তৈরি করা যাচ্ছে না। নিজের/অনুমতিপ্রাপ্ত ভিডিওটি YouTube Studio থেকে ডাউনলোড করে নিচের “ফাইল আপলোড” বাটনে দিন।"
    if "unavailable" in m or "not available" in m or "removed" in m:
        return "ভিডিওটি পাওয়া যাচ্ছে না (মুছে ফেলা হয়েছে বা এই অঞ্চলে পাওয়া যাচ্ছে না)। লিংকটি ঠিক আছে কিনা দেখুন।"
    if "too large" in m or "filesize" in m or "max-filesize" in m:
        return f"ভিডিওটি অনেক বড় — সর্বোচ্চ {MAX_DOWNLOAD_MB} MB পর্যন্ত ডাউনলোড করা যাবে।"
    if "url" in m or "unsupported" in m:
        return "এই লিংকটি সঠিক YouTube ভিডিও লিংক মনে হচ্ছে না।"
    return "ডাউনলোড ব্যর্থ হয়েছে। লিংকটি ঠিক আছে কিনা দেখে আবার চেষ্টা করুন।"


def download_youtube(job_id: str, url: str):
    job = load_job(job_id)
    try:
        import yt_dlp
    except ImportError:
        update_job(job_id, status="error", stage="ব্যর্থ",
                   error="সার্ভারে yt-dlp ইনস্টল করা নেই। "
                         "pip install -r requirements.txt চালান।")
        return
    dest_base = UPLOADS / job_id
    last = {"t": 0.0}

    def hook(d):
        now = time.time()
        if d.get("status") == "downloading" and now - last["t"] > 1:
            last["t"] = now
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            pct = int(done / total * 100) if total else 0
            update_job(job_id, status="downloading",
                       download_progress=min(99, pct),
                       stage=f"YouTube থেকে ডাউনলোড হচ্ছে… {pct}%")
        elif d.get("status") == "finished":
            update_job(job_id, download_progress=100,
                       stage="ডাউনলোড শেষ, অডিও-ভিডিও জোড়া লাগানো হচ্ছে (merge)…")

    opts = {
        # NOTE: forcing vcodec^=avc1 was tested and YouTube returned
        # HTTP 403 for that format's URL; this selector is the proven one.
        # (It may pick AV1/VP9, which then re-encodes to H.264 parts.)
        "format": ("bv*[height<=1080][ext=mp4]+ba[ext=m4a]"
                   "/b[height<=1080][ext=mp4]"
                   "/bv*[height<=1080]+ba/b[height<=1080]/b"),
        "merge_output_format": "mp4",
        "outtmpl": str(dest_base) + ".%(ext)s",
        "noplaylist": True,
        "quiet": True, "no_warnings": True,
        "progress_hooks": [hook],
        "max_filesize": MAX_DOWNLOAD_MB * 1024 * 1024,
        "retries": 3, "fragment_retries": 3,
        "socket_timeout": 30,
    }
    try:
        update_job(job_id, status="downloading", download_progress=0,
                   stage="ভিডিওর তথ্য আনা হচ্ছে…")
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            title = info.get("title") or "video"
            approx = info.get("filesize") or info.get("filesize_approx") or 0
            if approx and approx > MAX_DOWNLOAD_MB * 1024 * 1024:
                raise RuntimeError("too large")
            update_job(job_id, title=title, title_locked=True,
                       channel=info.get("channel") or info.get("uploader"))
            ydl.download([url])
        candidates = sorted(UPLOADS.glob(job_id + ".*"))
        candidates = [c for c in candidates
                      if c.suffix.lower() in ALLOWED_EXTS and c.stat().st_size > 0]
        if not candidates:
            raise RuntimeError("download produced no file")
        source = max(candidates, key=lambda c: c.stat().st_size)
        for c in candidates:
            if c != source:
                c.unlink(missing_ok=True)
        update_job(job_id, source_path=str(source), download_progress=100,
                   stage="ডাউনলোড সম্পন্ন, ক্লিপ বানানো শুরু হচ্ছে…")
        prepare_and_render(job_id)
    except Exception as e:
        log.exception("youtube download failed job %s", job_id)
        for c in UPLOADS.glob(job_id + ".*"):
            c.unlink(missing_ok=True)
        update_job(job_id, status="error", stage="ব্যর্থ",
                   error=bengali_youtube_error(str(e)))


# ---------------------------------------------------------------- API
@app.get("/")
def home():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/login")
@app.get("/register")
def auth_page():
    return FileResponse(ROOT / "static" / "auth.html")


@app.get("/history")
def history_page():
    return FileResponse(ROOT / "static" / "history.html")


@app.get("/admin")
def admin_page():
    return FileResponse(ROOT / "static" / "admin.html")


@app.get("/about")
def about_page():
    return FileResponse(ROOT / "static" / "about.html")


@app.get("/privacy")
def privacy_page():
    return FileResponse(ROOT / "static" / "privacy.html")


@app.get("/terms")
def terms_page():
    return FileResponse(ROOT / "static" / "terms.html")


@app.get("/contact")
def contact_page():
    return FileResponse(ROOT / "static" / "contact.html")


ADMIN_EMAIL = "insurali2002@gmail.com"


async def _supabase_rpc(name: str, token: str):
    base = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")
    if not base or not key:
        raise HTTPException(status_code=503, detail="Supabase configuration missing")
    import httpx
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            base + "/rest/v1/rpc/" + name,
            headers={"apikey": key, "Authorization": "Bearer " + token,
                     "Content-Type": "application/json"}, json={})
    if response.status_code >= 400:
        log.error("Supabase RPC %s failed: %s", name, response.text[:500])
        raise HTTPException(status_code=503, detail="Analytics database is not ready. Run the supplied SQL setup.")
    return response.json()


@app.post("/api/track-visit")
async def track_visit(request: Request):
    user = getattr(request.state, "user", {})
    token = request.headers.get("authorization", "")[7:].strip()
    await _supabase_rpc("clipmaster_track_visit", token)
    return {"ok": True}


@app.get("/api/admin/stats")
async def admin_stats(request: Request):
    user = getattr(request.state, "user", {})
    if (user.get("email") or "").lower() != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Admin access only")
    token = request.headers.get("authorization", "")[7:].strip()
    return await _supabase_rpc("clipmaster_admin_stats", token)


@app.get("/api/config")
def public_config():
    return {"supabase_url": os.environ.get("SUPABASE_URL", ""),
            "supabase_anon_key": os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")}


@app.get("/api/health")
def health():
    return {"ok": True, "version": "3.0.0"}


@app.get("/api/info")
def info():
    def ver(tool):
        try:
            return subprocess.run([tool, "-version"], capture_output=True,
                                  text=True, timeout=10).stdout.splitlines()[0]
        except Exception:
            return None
    try:
        import yt_dlp
        ytdlp_v = yt_dlp.version.__version__
    except Exception:
        ytdlp_v = None
    return {"ffmpeg": ver("ffmpeg"), "ffprobe": ver("ffprobe"),
            "yt_dlp": ytdlp_v,
            "nvenc_available": bool(NVENC_AVAILABLE and USE_NVENC_ENV != "cpu"),
            "encoder": "h264_nvenc" if (NVENC_AVAILABLE and USE_NVENC_ENV != "cpu")
                       else "libx264",
            "max_upload_mb": MAX_UPLOAD_MB,
            "max_download_mb": MAX_DOWNLOAD_MB,
            "max_active_jobs": MAX_ACTIVE_JOBS,
            "retention_days": RETENTION_DAYS,
            "max_parallel_renders": MAX_PARALLEL_RENDERS}


def _active_job_count(exclude_job_id: str | None = None) -> int:
    """Count jobs currently consuming or waiting for processing capacity."""
    active_statuses = {"queued", "downloading", "preparing", "processing", "paused"}
    count = 0
    for path in JOBSTORE.glob("*.json"):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if job.get("job_id") != exclude_job_id and job.get("status") in active_statuses:
            count += 1
    return count


def _ensure_job_capacity(exclude_job_id: str | None = None):
    active = _active_job_count(exclude_job_id)
    if active >= MAX_ACTIVE_JOBS:
        raise HTTPException(
            status_code=429,
            detail=(f"সার্ভারে এখন {active}টি ভিডিওর কাজ চলছে বা অপেক্ষায় আছে। "
                    "একটি কাজ শেষ হলে আবার চেষ্টা করুন।"))


def _settings_from_form(minutes, formats, hflip, vflip,
                        brightness, contrast, saturation, filter_name):
    s = validate_settings(minutes, brightness, contrast, saturation,
                          filter_name, formats)
    s["hflip"] = bool(hflip)
    s["vflip"] = bool(vflip)
    return s


def _new_job(source_type: str, title: str, settings: dict, user_id: str) -> dict:
    job_id = uuid.uuid4().hex[:12]
    job = {"job_id": job_id, "user_id": user_id, "created_at": time.time(),
           "updated_at": time.time(), "source_type": source_type,
           "title": title, "title_locked": False, "channel": None,
           "status": "queued", "stage": "অপেক্ষা করছে…",
           "progress": 0, "download_progress": 0,
           "settings": settings, "source_info": None,
           "source_path": None, "source_deleted": False,
           "parts": [], "total_parts": 0, "error": None}
    with _lock:
        _jobs[job_id] = job
    save_job(job_id)
    return job


def _check_extension(filename: str) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTS:
        raise HTTPException(400, "শুধু MP4, MOV, MKV ও WebM ভিডিও ফাইল দেওয়া যাবে।")
    return suffix


@app.post("/api/jobs/upload")
async def create_upload_job(
        request: Request, file: UploadFile = File(...), minutes: float = Form(10),
        formats: str = Form("both"), hflip: bool = Form(False),
        vflip: bool = Form(False), brightness: float = Form(0),
        contrast: float = Form(1), saturation: float = Form(1),
        filter_name: str = Form("none")):
    settings = _settings_from_form(minutes, formats, hflip, vflip,
                                   brightness, contrast, saturation,
                                   filter_name)
    suffix = _check_extension(file.filename or "")
    _ensure_job_capacity()
    title = sanitize_title(Path(file.filename or "video").stem)
    job = _new_job("upload", title, settings, request.state.user["id"])
    job_id = job["job_id"]
    source = UPLOADS / f"{job_id}{suffix}"
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    written = 0
    try:
        with source.open("wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(
                        413, f"ফাইলটি অনেক বড়। সর্বোচ্চ {MAX_UPLOAD_MB} MB দেওয়া যাবে।")
                f.write(chunk)
    except HTTPException:
        source.unlink(missing_ok=True)
        update_job(job_id, status="error", stage="ব্যর্থ",
                   error=f"ফাইলটি অনেক বড়। সর্বোচ্চ {MAX_UPLOAD_MB} MB দেওয়া যাবে।")
        raise
    if written == 0:
        source.unlink(missing_ok=True)
        raise HTTPException(400, "আপলোড করা ফাইলটি খালি।")
    update_job(job_id, source_path=str(source), status="ready",
               settings=None, stage="আপলোড সম্পন্ন। সেটিংস বেছে Start Processing চাপুন।")
    return {"job_id": job_id, "status": "ready"}


@app.post("/api/jobs/{job_id}/start")
def start_upload_job(
        request: Request, job_id: str, minutes: float = Form(10), formats: str = Form("both"),
        hflip: bool = Form(False), vflip: bool = Form(False),
        brightness: float = Form(0), contrast: float = Form(1),
        saturation: float = Form(1), filter_name: str = Form("none")):
    job = _get_job_or_404(job_id)
    if job.get("source_type") != "upload":
        raise HTTPException(400, "এই Start control শুধু আপলোড করা ভিডিওর জন্য।")
    if job.get("status") != "ready":
        raise HTTPException(409, "এই কাজটি এখন Start করার অবস্থায় নেই।")
    _ensure_job_capacity(exclude_job_id=job_id)
    source = Path(job.get("source_path") or "")
    if not source.exists():
        raise HTTPException(410, "আপলোড করা ভিডিওটি আর সার্ভারে নেই। আবার Upload করুন।")
    settings = _settings_from_form(minutes, formats, hflip, vflip,
                                   brightness, contrast, saturation, filter_name)
    update_job(job_id, settings=settings, status="preparing",
               stage="সেটিংস সংরক্ষিত। ভিডিও প্রস্তুত হচ্ছে…", error=None)
    _download_pool.submit(prepare_and_render, job_id)
    return {"ok": True, "status": "preparing"}


@app.post("/api/jobs/{job_id}/pause")
def pause_job(request: Request, job_id: str):
    job = _get_job_or_404(job_id)
    if job.get("status") not in ("processing", "preparing"):
        raise HTTPException(409, "এই কাজটি Pause করা যাচ্ছে না।")
    if os.name == "nt":
        raise HTTPException(501, "এই সার্ভারে Pause সমর্থিত নয়। Stop/Cancel ব্যবহার করুন।")
    paused = 0
    for key, proc in list(_active_processes.items()):
        if key[0] == job_id and proc.poll() is None:
            try:
                proc.send_signal(19)  # SIGSTOP on Linux
                paused += 1
            except Exception:
                pass
    if paused:
        update_job(job_id, status="paused", stage="প্রসেসিং Pause করা হয়েছে। Resume চাপুন।")
        return {"ok": True, "status": "paused"}
    raise HTTPException(409, "এখন Pause করার মতো কোনো FFmpeg কাজ চলছে না।")


@app.post("/api/jobs/{job_id}/resume")
def resume_job(request: Request, job_id: str):
    job = _get_job_or_404(job_id)
    if job.get("status") != "paused":
        raise HTTPException(409, "এই কাজটি Pause অবস্থায় নেই।")
    if os.name == "nt":
        raise HTTPException(501, "এই সার্ভারে Resume সমর্থিত নয়।")
    resumed = 0
    for key, proc in list(_active_processes.items()):
        if key[0] == job_id and proc.poll() is None:
            try:
                proc.send_signal(18)  # SIGCONT on Linux
                resumed += 1
            except Exception:
                pass
    update_job(job_id, status="processing",
               stage="আবার প্রসেসিং শুরু হয়েছে।")
    return {"ok": True, "status": "processing", "resumed": resumed}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    job = _get_job_or_404(job_id)
    if job.get("status") in ("done", "error", "cancelled"):
        raise HTTPException(409, "এই কাজটি ইতিমধ্যে শেষ হয়েছে বা বন্ধ আছে।")
    update_job(job_id, status="cancelled", stage="কাজটি Cancel করা হয়েছে।")
    for part in job.get("parts", []):
        if part.get("status") in ("pending", "rendering"):
            part.update(status="cancelled", progress=0,
                        error="ব্যবহারকারী কাজটি বন্ধ করেছেন।")
    for key, proc in list(_active_processes.items()):
        if key[0] == job_id and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
    save_job(job_id)
    return {"ok": True, "status": "cancelled"}


@app.post("/api/jobs/youtube")
async def create_youtube_job(
        request: Request, url: str = Form(...), own_video: bool = Form(False),
        minutes: float = Form(10), formats: str = Form("both"),
        hflip: bool = Form(False), vflip: bool = Form(False),
        brightness: float = Form(0), contrast: float = Form(1),
        saturation: float = Form(1), filter_name: str = Form("none")):
    settings = _settings_from_form(minutes, formats, hflip, vflip,
                                   brightness, contrast, saturation,
                                   filter_name)
    if not own_video:
        raise HTTPException(400, "আগে “এটা আমার নিজের ভিডিও” ঘরে টিক দিন।")
    _ensure_job_capacity()
    if not youtube_video_id(url or ""):
        raise HTTPException(400, "এই লিংকটি সঠিক YouTube ভিডিও লিংক মনে হচ্ছে না।")
    job = _new_job("youtube", "YouTube ভিডিও", settings, request.state.user["id"])
    job["youtube_url"] = url.strip()
    save_job(job["job_id"])
    _download_pool.submit(download_youtube, job["job_id"], url.strip())
    return {"job_id": job["job_id"], "status": "downloading"}


@app.get("/api/jobs")
def list_jobs(request: Request, limit: int = 20):
    jobs = []
    for p in sorted(JOBSTORE.glob("*.json"),
                    key=lambda x: x.stat().st_mtime, reverse=True):
        job = load_job(p.stem)
        if job and job.get("user_id") == request.state.user["id"]:
            jobs.append(public_job(job))
        if len(jobs) >= max(1, min(limit, 50)):
            break
    return {"jobs": jobs}


def _get_job_or_404(job_id: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{12}", job_id or ""):
        raise HTTPException(404, "Job পাওয়া যায়নি।")
    job = load_job(job_id)
    if job is None:
        raise HTTPException(404, "Job পাওয়া যায়নি।")
    return job


@app.get("/api/jobs/{job_id}")
def job_status(request: Request, job_id: str):
    return public_job(_get_job_or_404(job_id))


@app.post("/api/jobs/{job_id}/parts/{part_id}/retry")
def retry_part(request: Request, job_id: str, part_id: str):
    job = _get_job_or_404(job_id)
    reconcile(job)
    part = next((p for p in job.get("parts", []) if p["id"] == part_id), None)
    if part is None:
        raise HTTPException(404, "পার্ট পাওয়া যায়নি।")
    if part["status"] == "done":
        return {"ok": True, "status": "done"}
    if part["status"] == "missing":
        raise HTTPException(410, part.get("error") or "ফাইলটি আর নেই।")
    if job.get("source_deleted") or not job.get("source_path") \
            or not Path(job["source_path"]).exists():
        raise HTTPException(410, "সোর্স ভিডিও ফাইলটি সার্ভারে আর নেই। "
                                 "ভিডিওটি আবার দিয়ে নতুন করে বানান।")
    part["status"] = "pending"
    job["status"] = "processing"
    save_job(job_id)
    start_renders(job_id)   # idempotent — never double-renders
    return {"ok": True, "status": "rendering"}


@app.get("/download/{job_id}/{part_id}")
def download_part(request: Request, job_id: str, part_id: str):
    job = _get_job_or_404(job_id)
    reconcile(job)
    part = next((p for p in job.get("parts", []) if p["id"] == part_id), None)
    if part is None:
        raise HTTPException(404, "পার্ট পাওয়া যায়নি।")
    path = part_path(job_id, part)
    if part["status"] != "done" or not path.exists():
        return JSONResponse(
            status_code=410,
            content={"error": part.get("error") or
                     "এই পার্টটি এখনো তৈরি হয়নি।"})
    # FileResponse honours Range requests, so the page can download in
    # chunks, show percent, and retry a dropped chunk.
    return FileResponse(path, filename=part["name"], media_type="video/mp4")


@app.get("/download-zip/{job_id}")
def download_zip(request: Request, job_id: str):
    job = _get_job_or_404(job_id)
    reconcile(job)
    done = [p for p in job.get("parts", []) if p["status"] == "done"
            and part_path(job_id, p).exists()]
    if not done:
        raise HTTPException(404, "ZIP বানানোর মতো তৈরি পার্ট এখনো নেই।")
    zip_path = OUTPUTS / f"{job_id}.zip"
    newest = max(part_path(job_id, p).stat().st_mtime for p in done)
    if not zip_path.exists() or zip_path.stat().st_mtime < newest:
        tmp = OUTPUTS / f"{job_id}.zip.tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
            for p in done:
                z.write(part_path(job_id, p), p["name"])
        tmp.replace(zip_path)
    zip_name = f"{sanitize_title(job['title'])} - সব পার্ট.zip"
    return FileResponse(zip_path, filename=zip_name,
                        media_type="application/zip")


# Startup: retention cleanup (whole old jobs only), reconcile any job
# that was mid-render when the server last stopped, hourly cleanup.
cleanup_old_jobs()
for _p in JOBSTORE.glob("*.json"):
    _job = load_job(_p.stem)
    if _job:
        reconcile(_job)
threading.Thread(target=_cleanup_loop, daemon=True,
                 name="cleanup").start()
