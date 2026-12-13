import os, uuid, json, shutil, subprocess, zipfile, threading
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
UPLOADS = DATA / 'uploads'
OUTPUTS = DATA / 'outputs'
for p in (UPLOADS, OUTPUTS): p.mkdir(parents=True, exist_ok=True)
app = FastAPI(title='ClipMaster Studio API', version='1.0.0')
app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')
jobs = {}
lock = threading.Lock()

@app.get('/')
def home():
    return FileResponse(ROOT / 'static' / 'index.html')


def run(cmd):
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-2500:] or 'FFmpeg processing failed')
    return proc.stdout


def probe(path):
    raw = run(['ffprobe','-v','error','-show_entries','format=duration:format_tags=title:stream=width,height,codec_type','-of','json',str(path)])
    data = json.loads(raw)
    duration = float(data.get('format',{}).get('duration',0))
    streams = data.get('streams',[])
    video = next((s for s in streams if s.get('codec_type') == 'video'), {})
    title = data.get('format',{}).get('tags',{}).get('title') or Path(path).stem
    return {'duration':duration,'width':video.get('width'),'height':video.get('height'),'title':title}


def process_job(job_id, source, title, minutes, formats, hflip, vflip, brightness, contrast, saturation, filter_name):
    try:
        info = probe(source)
        duration = info['duration']
        if duration <= 0: raise RuntimeError('Could not read video duration.')
        chunk = max(1, int(minutes) * 60)
        count = (int(duration) + chunk - 1) // chunk
        outdir = OUTPUTS / job_id
        outdir.mkdir(parents=True, exist_ok=True)
        outputs = []
        base = Path(title).stem or 'video'
        filter_map = {
            'none':'', 'warm':'colorbalance=rs=0.08:gs=0.02:bs=-0.05',
            'cool':'colorbalance=rs=-0.04:gs=0.01:bs=0.08',
            'vivid':'eq=saturation=1.35:contrast=1.08',
            'mono':'hue=s=0', 'vintage':'curves=vintage'
        }
        for idx in range(int(count)):
            start = idx * chunk
            length = min(chunk, duration - start)
            common = []
            if hflip: common.append('hflip')
            if vflip: common.append('vflip')
            common.append(f'eq=brightness={float(brightness)}:contrast={float(contrast)}:saturation={float(saturation)}')
            if filter_map.get(filter_name): common.append(filter_map[filter_name])
            for fmt in formats:
                if fmt == 'horizontal':
                    vf = ','.join(common + ['scale=1920:1080:force_original_aspect_ratio=decrease','pad=1920:1080:(ow-iw)/2:(oh-ih)/2'])
                    suffix = '16x9'
                else:
                    vf = ','.join(common + ['scale=1080:1920:force_original_aspect_ratio=increase','crop=1080:1920'])
                    suffix = '9x16'
                name = f'{base}_Part_{idx+1:02d}_{suffix}.mp4'
                target = outdir / name
                cmd = ['ffmpeg','-y','-ss',str(start),'-i',str(source),'-t',str(length),'-vf',vf,'-c:v','libx264','-preset','veryfast','-crf','22','-c:a','aac','-b:a','160k','-movflags','+faststart',str(target)]
                run(cmd)
                outputs.append({'name':name,'url':f'/download/{job_id}/{name}'})
            with lock:
                jobs[job_id]['progress'] = round((idx+1)/count*100)
                jobs[job_id]['completed_parts'] = idx+1
        zip_path = OUTPUTS / f'{job_id}.zip'
        with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED) as z:
            for item in outputs: z.write(outdir / item['name'], item['name'])
        with lock:
            jobs[job_id].update({'status':'done','progress':100,'outputs':outputs,'zip_url':f'/download-zip/{job_id}'})
    except Exception as e:
        with lock: jobs[job_id].update({'status':'error','error':str(e)})

@app.post('/api/probe')
async def probe_upload(file: UploadFile = File(...)):
    suffix = Path(file.filename or 'video.mp4').suffix or '.mp4'
    temp = UPLOADS / f'probe_{uuid.uuid4().hex}{suffix}'
    with temp.open('wb') as f: shutil.copyfileobj(file.file, f)
    try: return probe(temp)
    except Exception as e: raise HTTPException(400, str(e))
    finally: temp.unlink(missing_ok=True)

@app.post('/api/jobs')
async def create_job(background_tasks: BackgroundTasks, file: UploadFile = File(...), minutes: int = Form(10), formats: str = Form('both'), hflip: bool = Form(False), vflip: bool = Form(False), brightness: float = Form(0), contrast: float = Form(1), saturation: float = Form(1), filter_name: str = Form('none')):
    if minutes < 1 or minutes > 120: raise HTTPException(400,'Clip length must be 1–120 minutes.')
    if formats not in ('both','horizontal','vertical'): raise HTTPException(400,'Invalid output format.')
    suffix = Path(file.filename or 'video.mp4').suffix or '.mp4'
    job_id = uuid.uuid4().hex[:12]
    source = UPLOADS / f'{job_id}{suffix}'
    with source.open('wb') as f: shutil.copyfileobj(file.file, f)
    selected = ['horizontal','vertical'] if formats == 'both' else [formats]
    with lock: jobs[job_id] = {'status':'queued','progress':0,'completed_parts':0,'outputs':[],'title':Path(file.filename or 'video').stem}
    background_tasks.add_task(process_job, job_id, source, Path(file.filename or 'video').stem, minutes, selected, hflip, vflip, brightness, contrast, saturation, filter_name)
    return {'job_id':job_id,'status':'queued'}

@app.get('/api/jobs/{job_id}')
def job_status(job_id: str):
    with lock:
        if job_id not in jobs: raise HTTPException(404,'Job not found')
        return jobs[job_id]

@app.get('/download/{job_id}/{filename}')
def download_file(job_id: str, filename: str):
    path = OUTPUTS / job_id / Path(filename).name
    if not path.exists(): raise HTTPException(404,'File not found')
    return FileResponse(path, filename=path.name, media_type='video/mp4')

@app.get('/download-zip/{job_id}')
def download_zip(job_id: str):
    path = OUTPUTS / f'{job_id}.zip'
    if not path.exists(): raise HTTPException(404,'ZIP not ready')
    return FileResponse(path, filename=f'ClipMaster_{job_id}.zip', media_type='application/zip')
