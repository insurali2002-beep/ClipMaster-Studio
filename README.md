# ClipMaster Studio v3.0

নিজের লং ভিডিও থেকে সর্বোচ্চ ১০ মিনিটের পার্ট বানানোর ওয়েব অ্যাপ
(FastAPI + FFmpeg + yt-dlp)। নিজের PC-তে, নিজের সার্ভারে বা Docker-এ চলবে।

## কী কী আছে

- **YouTube লিংক** পেস্ট করে নিজের ভিডিও সার্ভার-সাইডে ডাউনলোড
  (yt-dlp, সর্বোচ্চ 1080p, ব্যাকগ্রাউন্ডে progress সহ)।
  ডাউনলোডের আগে **“এটা আমার নিজের ভিডিও”** ঘরে টিক দেওয়া বাধ্যতামূলক।
  Private / বয়স-সীমা / বট-চেক / অনেক বড় ভিডিও হলে বাংলায় কারণ দেখাবে।
- **সরাসরি ফাইল আপলোড** (MP4 / MOV / MKV / WebM, streamed to disk)।
- **সর্বোচ্চ ১০ মিনিটের পার্ট** (১ / ৩ / ৫ / ১০ মিনিটের pill + নিজের দৈর্ঘ্য)।
  প্রতিটি পার্টের নাম: আসল টাইটেল হুবহু + `Part 01`, `Part 02`, …
  (১ ঘণ্টা = ৬ পার্ট, ১ ঘণ্টা ২৫ মিনিট = ৯ পার্ট)।
- **Horizontal 16:9 ও Vertical 9:16** — দুটো একসঙ্গে বা আলাদা।
  ভিডিও upscale করা হয় না (720p সোর্স 720p-ই থাকে, vertical-ও cap করা)।
  Vertical-এ মাঝখান থেকে crop হয়।
- **Horizontal Flip, Vertical Flip, Brightness, Contrast, Saturation**
  এবং **৬টি ফিল্টার**: Original, Warm, Cool, Vivid, Black & White, Vintage।
  লাইভ প্রিভিউতে effect আনুমানিক দেখা যায়।
- **ব্যাকগ্রাউন্ড রেন্ডার**: একসঙ্গে সর্বোচ্চ ২টি FFmpeg, একই পার্ট দুবার
  রেন্ডার হয় না, progress polling, পেজ reload করলেও progress আবার ধরা পড়ে,
  আটকে যাওয়া/ব্যর্থ রেন্ডারে **“আবার render করুন”** বাটন।
  Effect না থাকলে **stream-copy** fast path (re-encode ছাড়া, অনেক দ্রুত)।
- **তৈরি পার্ট ৭ দিন থাকে**; cleanup কখনো তৈরি পার্ট আগে মুছে না
  (শুধু মেয়াদ-শেষ পুরো job মোছে)। সব পার্ট তৈরি হলে সোর্স ফাইল মুছে যায়।
  পার্টের ফাইল না থাকলে কার্ডেই বাংলায় কারণ লেখা থাকে।
- **Individual ডাউনলোড** (বাটনেই percent, connection ছিন্ন হলে chunk retry)
  এবং **সব পার্ট একসঙ্গে ZIP**।
- Job-এর অবস্থা disk-এ থাকে — সার্ভার restart হলেও হারায় না।

> ⚠️ **Facebook “Share” আপলোড এই সোর্সে নেই।**
> কাস্টমাররা “Login with Facebook” করে নিজের Page-এ সরাসরি আপলোড করবে —
> সেই ফিচারের জন্য নিজের hosting-এ Meta developer app বানিয়ে
> Page-এ পোস্ট করার permission-এর জন্য **App Review** পাস করতে হবে।
> সেটা না করে এই ফিচার বানানো/ভান করা হয়নি। এখনকার flow:
> ক্লিপ বানান → preview → ডাউনলোড (বা ZIP) → নিজে Page-এ আপলোড।

## দরকারি জিনিস

- **Python 3.11+**
- **FFmpeg + FFprobe** (PATH-এ থাকতে হবে)
- ইন্টারনেট (YouTube ডাউনলোডের জন্য; শুধু ফাইল আপলোড হলে লাগবে না)

## Windows PC-তে রান করা

1. [python.org](https://www.python.org) থেকে Python 3.11+ install করুন,
   install-এর সময় **“Add Python to PATH”** টিক দিন।
2. [ffmpeg.org](https://ffmpeg.org) থেকে FFmpeg নামিয়ে তার `bin` ফোল্ডার
   PATH-এ যোগ করুন (অথবা Docker ব্যবহার করুন, নিচে দেখুন)।
3. ZIP extract করে **`START_WINDOWS.bat`** ডাবল-ক্লিক করুন।
   প্রথমবার নিজে থেকে venv বানিয়ে dependencies install করবে।
4. ব্রাউজারে খুলবে: <http://localhost:8000>

## Linux / নিজের সার্ভারে (hosting) রান করা

```bash
sudo apt update && sudo apt install -y python3 python3-venv ffmpeg
unzip ClipMaster_Studio_Source_v3.zip && cd clipmaster-studio
./run_local.sh            # http://127.0.0.1:8000
```

সার্ভারে সবার জন্য চালু করতে (নিজের domain/hosting-এ):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

তারপর Nginx/Caddy দিয়ে domain-এর পেছনে বসান (HTTPS সহ)।
বড় ভিডিওর জন্য reverse-proxy-র upload size limit বাড়িয়ে নিন
(Nginx: `client_max_body_size 4096m;` এবং timeout বাড়ান)।
systemd service দিয়ে চালালে restart-এও নিজে উঠবে; job-এর অবস্থা
`data/` ফোল্ডারে থাকে বলে restart-এ কাজ হারায় না
(মাঝপথে বন্ধ হওয়া রেন্ডার “আবার render করুন” দিয়ে আবার চালানো যায়)।

## Docker দিয়ে

```bash
docker compose up --build     # http://localhost:8000
```

FFmpeg image-এর ভিতরেই থাকে; `data/` volume-এ job/পার্ট থাকে।

## Configuration (.env.example দেখুন)

| Variable | Default | কাজ |
|---|---|---|
| `CLIPMASTER_MAX_UPLOAD_MB` | 4096 | সরাসরি আপলোডের সর্বোচ্চ সাইজ |
| `CLIPMASTER_MAX_DOWNLOAD_MB` | 4096 | YouTube ডাউনলোডের সর্বোচ্চ সাইজ |
| `CLIPMASTER_RETENTION_DAYS` | 7 | তৈরি পার্ট কতদিন থাকবে |
| `CLIPMASTER_ENCODER` | auto | `auto` = NVENC থাকলে GPU, নাহলে CPU; `cpu` = সবসময় CPU |
| `CLIPMASTER_MAX_PARALLEL_RENDERS` | 2 | একসঙ্গে কয়টি FFmpeg চলবে |
| `CLIPMASTER_RENDER_TIMEOUT_SEC` | 900 | এক পার্টের রেন্ডারের সর্বোচ্চ সময় |
| `CLIPMASTER_DATA_DIR` | `./data` | uploads/outputs/job record কোথায় থাকবে |

NVIDIA GPU থাকলে NVENC নিজে থেকে ধরা পড়ে (আসল test encode করে যাচাই করা হয়;
GPU না থাকলে CPU libx264-এ চলে)।

## ফোল্ডার গঠন

```
clipmaster-studio/
├── app/main.py          # FastAPI backend (সব logic)
├── static/index.html    # বাংলা UI (একটাই ফাইল)
├── tests/test_unit.py   # unit test
├── requirements.txt
├── Dockerfile / docker-compose.yml
├── START_WINDOWS.bat    # Windows launcher
├── run_local.sh         # Linux/macOS launcher
├── .env.example
├── README.md
└── TEST_REPORT.md
```

`data/` ফোল্ডার প্রথম রানেই তৈরি হয় (uploads, outputs, jobs) —
এটা backup/মুছতে চাইলে সার্ভার বন্ধ করে করুন।

## টেস্ট

```bash
python tests/test_unit.py     # unit test
```

End-to-end টেস্টের ফলাফল `TEST_REPORT.md`-তে আছে।


## v3.1 — Upload-first processing controls

For uploaded files, the workflow is now deliberately two-stage:
1. Upload the source file. The server stores it and marks the job `ready`.
2. Choose output format and editing settings in the page, then press **Start Processing**. The settings are submitted at Start time, so changing the format after upload is respected.

The job panel includes Pause, Resume, and Stop/Cancel controls. Pause/Resume use Linux process signals and are supported on the Render Linux service; on Windows-hosted deployments the API reports that pause/resume is unsupported. Stop/Cancel terminates active FFmpeg processes and marks queued parts as cancelled.

The upload API no longer begins rendering automatically. Existing YouTube job behavior remains separate; YouTube downloading may fail due to platform-side restrictions or extractor changes. Use client-provided original files or an authorized direct media source when YouTube download is unavailable.
