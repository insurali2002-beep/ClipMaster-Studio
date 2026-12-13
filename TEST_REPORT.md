# ClipMaster Studio v3.0 — Test Report

Date: 2026-12-13 · Environment: Linux VM (1.5 CPU), Python 3.12.3,
FFmpeg 8.1.2, yt-dlp 2026.12.12, FastAPI 0.115.6, CPU encoder (libx264;
no NVIDIA GPU in the test VM, NVENC detection correctly fell back).

All tests below were actually run against the code in this ZIP.
Nothing is claimed that was not tested.

## Unit tests (`python tests/test_unit.py`) — ALL PASSED

- Split maths: 3600s/600s = 6 parts, 5100s/600s = 9 parts, boundaries.
- Filename safety: path traversal stripped, illegal chars removed,
  Bengali title kept verbatim.
- Invalid settings rejected (minutes > 10, bad brightness/contrast/
  saturation/filter/format) with HTTP 400.
- No-upscale canvas: 1280×720 → horizontal 1280×720, vertical 404×720;
  3840×2160 → capped 1920×1080; 1080×1920 vertical stays 1080×1920.
- Filter chains for all 6 filters; flip flags present.
- Stream-copy decision: plain 16:9 H.264+AAC → copy; vertical/flip/
  filter/VP9 → re-encode.
- YouTube URL parsing (watch / youtu.be / shorts; non-YouTube rejected)
  and Bengali error mapping (private / age / bot-check).

## End-to-end: file upload (generated sample)

Sample: FFmpeg-generated 75.0s, 1280×720, 25fps, H.264 + AAC,
23,572,963 bytes, Bengali filename "আমার টেস্ট ভিডিও.mp4".
Settings: 0.5-minute parts, both formats, Horizontal Flip, Warm filter,
brightness 0.05 / contrast 1.05 / saturation 1.1.

- Job finished `done` in 133.7s (6 re-encode renders, max 2 at once,
  on a 1.5-CPU VM). Source file auto-deleted after all parts done.
- 6 parts, title verbatim + Part suffix, e.g.
  `আমার টেস্ট ভিডিও Part 01 16x9.mp4`:
  - Part 01/02 horizontal: 30.0s, 9,602,147 / 9,641,141 bytes
  - Part 01/02 vertical: 30.0s, 2,426,576 / 2,475,487 bytes
  - Part 03 horizontal: 15.0s, 4,786,742 bytes
  - Part 03 vertical: 15.0s, 1,217,854 bytes
- Full part downloads verified byte-exact (downloaded bytes ==
  recorded size_bytes) for p01-16x9, p01-9x16, p03-16x9.
  ffprobe of downloaded files: horizontal **1280×720** (no upscale),
  vertical **404×720**, durations 30.0/30.0/15.0s, AAC audio present.
- Range request `bytes=0-999` → HTTP 206, 1000 bytes,
  `Content-Range: bytes 0-999/9602147` (chunked download + retry works).
- ZIP download: HTTP 200, 30,151,157 bytes, exactly the 6 parts with
  correct Bengali filenames inside.
- Retry on an already-done part: idempotent no-op (200, still done,
  attempts stayed 1 — no double render).

## End-to-end: stream-copy fast path

Same sample, 1-minute parts, horizontal only, no effects:
job `done` in **2.0s** — Part 01 60.104s / 18,901,707 bytes,
Part 02 15.093s / 4,717,869 bytes (keyframe-aligned copy cuts).

## End-to-end: YouTube link download (owner's own channel video)

Video `hmNq8i0aoUA` (Sports Time Bangla), own-video checkbox ticked,
1-minute parts, horizontal only. Run twice on the final code:

- Download progress + Bengali stage labels polled correctly;
  real title fetched verbatim:
  "বাংলাদেশ বনাম দক্ষিণ আফ্রিকা: সিরিজের আগেই বড় ধাক্কা! | Bangladesh Vs South Africa | Coetzee Injury"
- Source: 83.963s, 1280×720, 25fps, AV1 + AAC, 3,969,327 bytes
  (yt-dlp picked AV1 ≤1080p, so parts re-encoded to H.264).
- Parts: Part 01 60.0s / 4,699,625 bytes; Part 02 23.963s / 1,166,380 bytes.
  Part names = title verbatim (only `|` removed, illegal in filenames)
  + `Part 01 16x9.mp4`.
- Whole flow (download → merge → render → done) 36s on final run;
  part download byte-exact (4,699,625 == recorded size).
- Without the own-video tick: HTTP 400 with Bengali message. ✅
- Note: forcing an H.264-only (avc1) format selector was tried and
  YouTube returned HTTP 403 for that format URL, so the proven
  selector is kept (documented in code).

## Restart persistence, missing part, retry

- Server stopped and restarted: all jobs still readable from disk.
- One finished part file deleted by hand → after restart the part shows
  status `missing` with Bengali reason on the card, and its download
  returns HTTP 410 with the same Bengali message (no dead button).
- A part forced to `failed` (source still present) → POST retry →
  re-rendered to `done` (attempts 1 → 2), job back to `done`.
- Path traversal (`/api/jobs/../../etc/passwd`) → 404, nothing leaked.
- Homepage serves the new design (pastel hero, "ক্লিপ বানান",
  "ফাইল আপলোড", "এটা আমার নিজের ভিডিও", 1/3/5/10 pills).

## Honest limitations (not tested / not included)

- **Facebook Share upload is NOT in this source** (needs Meta developer
  app + App Review on the owner's hosting). Not faked.
- A full 1-hour+ video was not rendered end-to-end in this test
  (split maths unit-tested; same code path exercised at 75s/84s).
  Effect re-encodes on a small CPU server are slow — measured above.
- Docker image was not built in the test VM (no Docker available);
  Dockerfile/compose are the previously shipped ones + yt-dlp in
  requirements. Windows `START_WINDOWS.bat` not run on a real Windows PC.
- NVENC encoding itself not tested (no NVIDIA GPU); detection +
  CPU fallback verified.
- UI verified by serving + markup checks, not eyeballed in a real
  browser in this run.
- YouTube may rate-limit/bot-check server IPs; the app shows an honest
  Bengali error in that case, and file upload remains the fallback.
