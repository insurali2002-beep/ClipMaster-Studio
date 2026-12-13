# ClipMaster Studio

A self-hosted starter web app for splitting uploaded videos into fixed-length clips, applying simple FFmpeg filters, and exporting horizontal (16:9), vertical (9:16), or both versions.

## Run with Docker (recommended)
1. Install Docker Desktop.
2. Extract this project folder.
3. Open a terminal in the folder and run: `docker compose up --build`
4. Visit `http://localhost:8000`.

## Run without Docker
Install FFmpeg and FFprobe and ensure both are on PATH. Then:

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Visit `http://localhost:8000`.

## Included
- Upload video files (MP4/MOV/MKV depending on local FFmpeg codecs)
- Split into 5, 10, 15, 20 or 30 minute parts
- Horizontal 16:9, vertical 9:16, or both exports
- Horizontal/vertical flip, brightness, contrast, saturation, warm/cool/vivid/mono/vintage filters
- Individual MP4 downloads and ZIP download
- Background job status polling

## Important limitations / production work
- The YouTube URL field only validates that a URL looks like a YouTube URL. It does not download YouTube videos. Upload a video you own or have permission to use. A future integration can accept authorized direct media URLs or an official source connector where permitted.
- This is a starter implementation, not a hardened public multi-user service. Before public deployment add authentication, per-user quotas, upload-size limits, storage cleanup, persistent job storage/queue, reverse-proxy upload limits, CSRF/security controls, and monitoring.
- Long videos and 4K exports need substantial disk space, CPU/GPU resources, and time. Current FFmpeg encoding uses CPU x264 for broad compatibility; NVIDIA NVENC acceleration can be added on a server with supported NVIDIA drivers and FFmpeg build.
- Vertical output currently center-crops to 9:16. Add a subject-aware reframing module if the main subject must remain centered.
- Job state is in memory and resets if the server restarts.
