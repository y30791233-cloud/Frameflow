from fastapi import FastAPI, UploadFile, File, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from pathlib import Path
from typing import Optional
import os, uuid, json, shutil, subprocess, zipfile, threading, time

BASE = Path(os.getenv("DATA_DIR", "./data")).resolve()
MAX_MB = int(os.getenv("MAX_UPLOAD_MB", "2048"))
BASE.mkdir(parents=True, exist_ok=True)
DB = {}  # Local development metadata; replace with PostgreSQL for production.
LOCK = threading.Lock()

app = FastAPI(title="FrameFlow AI API", version="0.1.0")
origins = os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True,
                  allow_methods=["*"], allow_headers=["*"])

def run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr[-3000:] or "Media command failed")
    return p.stdout

def project_dir(pid):
    p = BASE / pid
    if not p.exists() or pid not in DB:
        raise HTTPException(404, "Project not found")
    return p

def safe_asset(aid):
    for proj in DB.values():
        for asset in proj.get("assets", []):
            if asset["id"] == aid:
                path = Path(asset["path"]).resolve()
                if path.exists(): return asset, path
    raise HTTPException(404, "Asset not found")

def add_asset(pid, path, kind, start=None, end=None, extra=None):
    path = Path(path).resolve()
    a = {"id": str(uuid.uuid4()), "name": path.name, "type": kind,
         "size": path.stat().st_size, "path": str(path),
         "start": start, "end": end}
    if extra: a.update(extra)
    DB[pid]["assets"].append(a)
    return a

@app.get("/health")
def health(): return {"ok": True, "service": "FrameFlow AI"}

@app.post("/api/projects")
def create_project(payload: dict = None):
    pid = str(uuid.uuid4())
    d = BASE / pid
    for sub in ("upload", "video", "audio", "images", "subtitles", "exports", "metadata"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    DB[pid] = {"id": pid, "name": (payload or {}).get("name", "Untitled Project"),
                "status": "created", "progress": 0, "stage": "Waiting for upload",
                "error": None, "assets": [], "scenes": [], "meta": {}}
    return DB[pid]

@app.post("/api/projects/{pid}/upload")
async def upload(pid: str, file: UploadFile = File(...)):
    d = project_dir(pid)
    ext = Path(file.filename or "").suffix.lower()
    allowed = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
    if ext not in allowed: raise HTTPException(415, "Unsupported video extension")
    target = d / "upload" / ("source" + ext)
    size = 0
    with target.open("wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk: break
            size += len(chunk)
            if size > MAX_MB * 1024 * 1024:
                target.unlink(missing_ok=True)
                raise HTTPException(413, f"Upload exceeds {MAX_MB} MB limit")
            out.write(chunk)
    DB[pid]["source"] = str(target)
    DB[pid]["name"] = Path(file.filename).stem
    DB[pid]["status"] = "uploaded"
    DB[pid]["stage"] = "Upload complete"
    DB[pid]["progress"] = 5
    return {"project_id": pid, "filename": file.filename, "size": size}

@app.post("/api/projects/{pid}/analyze")
def analyze(pid: str, background: BackgroundTasks, settings: dict = None):
    project_dir(pid)
    p = DB[pid]
    if not p.get("source"): raise HTTPException(400, "Upload a video first")
    if p["status"] == "processing": return {"status": "processing"}
    p["status"], p["progress"], p["error"] = "processing", 0, None
    background.add_task(process_project, pid, settings or {})
    return {"status": "processing", "project_id": pid}

def process_project(pid, settings):
    p = DB[pid]; d = BASE / pid; src = Path(p["source"])
    try:
        p["stage"], p["progress"] = "Reading video metadata", 8
        info = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                               "-of", "json", str(src)]))
        video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
        dur = float(info.get("format", {}).get("duration", 0) or 0)
        fpsraw = video.get("avg_frame_rate", "0/1").split("/")
        fps = round(float(fpsraw[0]) / max(float(fpsraw[1]), 1), 3) if len(fpsraw)==2 else 0
        p["meta"] = {"duration": dur, "width": video.get("width"), "height": video.get("height"),
                     "fps": fps, "codec": video.get("codec_name"), "size": src.stat().st_size}
        p["progress"], p["stage"] = 15, "Generating scene thumbnails"
        thumbs = d / "images" / "scene"
        thumbs.mkdir(exist_ok=True)
        scenes = []
        try:
            from scenedetect import open_video, SceneManager
            from scenedetect.detectors import ContentDetector
            manager = SceneManager()
            manager.add_detector(ContentDetector(threshold=float(settings.get("sensitivity", 27.0))))
            manager.detect_scenes(video=open_video(str(src)))
            detected = manager.get_scene_list()
            scenes = [(a.get_seconds(), b.get_seconds()) for a,b in detected]
        except ImportError:
            # Graceful fallback: one scene for the whole file; no fake cut detection.
            scenes = [(0.0, dur)] if dur else []
        if not scenes and dur: scenes = [(0.0, dur)]
        p["scenes"] = []
        p["progress"], p["stage"] = 25, "Extracting scene clips"
        for i, (start, end) in enumerate(scenes):
            start, end = max(0, float(start)), min(dur, float(end))
            if end <= start: continue
            thumb = thumbs / f"scene_{i+1:04d}.jpg"
            run(["ffmpeg", "-y", "-ss", str(start), "-i", str(src), "-frames:v", "1",
                 "-q:v", "3", str(thumb)])
            clip = d / "video" / f"scene_{i+1:04d}.mp4"
            run(["ffmpeg", "-y", "-ss", str(start), "-i", str(src), "-t", str(end-start),
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac",
                 "-movflags", "+faststart", str(clip)])
            a = add_asset(pid, clip, "video", start, end, {"scene": i+1, "thumbnail": f"/api/assets/{uuid.uuid4()}/download"})
            img = add_asset(pid, thumb, "image", start, start, {"scene": i+1})
            p["scenes"].append({"id": a["id"], "scene": i+1, "start": start, "end": end,
                                "duration": end-start, "asset_id": a["id"], "thumbnail_id": img["id"]})
            p["progress"] = 25 + int(35 * (i+1) / max(len(scenes),1))
        p["stage"], p["progress"] = "Extracting original audio", 65
        audio = d / "audio" / "original.wav"
        try:
            run(["ffmpeg", "-y", "-i", str(src), "-vn", "-acodec", "pcm_s16le", str(audio)])
            add_asset(pid, audio, "audio", 0, dur)
        except RuntimeError:
            pass
        p["stage"], p["progress"] = "Extracting frames", 72
        interval = max(1, float(settings.get("frame_interval", 5)))
        frames = d / "images" / "frames"; frames.mkdir(exist_ok=True)
        run(["ffmpeg", "-y", "-i", str(src), "-vf", f"fps=1/{interval}", "-q:v", "2",
             str(frames / "frame_%05d.jpg")])
        for f in sorted(frames.glob("*.jpg")):
            add_asset(pid, f, "image")
        p["stage"], p["progress"] = "Preparing subtitles", 82
        if settings.get("transcribe"):
            try:
                import whisper
                model = whisper.load_model(settings.get("whisper_model", "base"))
                result = model.transcribe(str(src))
                srt = d / "subtitles" / "transcript.srt"
                with srt.open("w", encoding="utf-8") as out:
                    for n, seg in enumerate(result.get("segments", []), 1):
                        def tc(t):
                            ms=int(t*1000); h=ms//3600000; m=(ms%3600000)//60000; s=(ms%60000)//1000; x=ms%1000
                            return f"{h:02}:{m:02}:{s:02},{x:03}"
                        out.write(f"{n}\n{tc(seg['start'])} --> {tc(seg['end'])}\n{seg['text'].strip()}\n\n")
                add_asset(pid, srt, "subtitle", 0, dur)
            except Exception as e:
                p["warning"] = "Whisper transcription unavailable: " + str(e)[:240]
        p["progress"], p["stage"], p["status"] = 100, "Analysis complete", "completed"
        p["timeline"] = {"duration": dur, "tracks": [
            {"id":"v1","name":"Video scenes","type":"video"},
            {"id":"a1","name":"Original audio","type":"audio"},
            {"id":"i1","name":"Extracted frames","type":"image"},
            {"id":"s1","name":"Subtitles","type":"subtitle"}]}
    except Exception as e:
        p["status"], p["stage"], p["error"] = "failed", "Processing failed", str(e)[-2000:]

@app.get("/api/projects/{pid}/status")
def status(pid: str):
    p=project_dir(pid)
    return {k:p.get(k) for k in ("id","name","status","progress","stage","error","warning","meta","scenes")}

@app.get("/api/projects/{pid}/assets")
def assets(pid: str):
    p=project_dir(pid)
    return [{k:v for k,v in a.items() if k!="path"} for a in p["assets"]]

@app.get("/api/assets/{aid}")
def asset_info(aid: str):
    a,_=safe_asset(aid)
    return {k:v for k,v in a.items() if k!="path"}

@app.get("/api/assets/{aid}/download")
def download_asset(aid: str):
    a,path=safe_asset(aid)
    return FileResponse(path, filename=a["name"])

@app.post("/api/projects/{pid}/export/zip")
def export_zip(pid: str, background: BackgroundTasks):
    project_dir(pid)
    p=DB[pid]
    if p.get("zip_status")=="processing": return {"status":"processing"}
    p["zip_status"]="processing"
    background.add_task(make_zip,pid)
    return {"status":"processing"}

def make_zip(pid):
    p=DB[pid]; d=BASE/pid; target=d/"exports"/"FrameFlow_Project.zip"
    try:
        with zipfile.ZipFile(target,"w",zipfile.ZIP_DEFLATED) as z:
            for a in p["assets"]:
                path=Path(a["path"])
                if path.exists():
                    typ=a["type"]; folder={"video":"video","audio":"audio","image":"images","subtitle":"subtitles"}.get(typ,"metadata")
                    z.write(path, f"{p['name']}/{folder}/{path.name}")
            meta={k:v for k,v in p.items() if k not in ("assets","source")}
            z.writestr(f"{p['name']}/metadata/project.json",json.dumps(meta,indent=2))
            z.writestr(f"{p['name']}/timeline.json",json.dumps(p.get("timeline",{}),indent=2))
        p["zip_status"]="completed"; p["zip_path"]=str(target)
    except Exception as e:
        p["zip_status"]="failed"; p["zip_error"]=str(e)

@app.get("/api/projects/{pid}/download")
def download_zip(pid: str):
    p=project_dir(pid)
    if p.get("zip_status")!="completed": raise HTTPException(409,"ZIP export is not ready")
    return FileResponse(p["zip_path"], filename="FrameFlow_Project.zip")

@app.post("/api/projects/{pid}/export/timeline")
def export_timeline(pid: str):
    p=project_dir(pid); d=BASE/pid/"exports"; d.mkdir(exist_ok=True)
    timeline={"project_id":pid,"name":p["name"],"metadata":p["meta"],"scenes":p["scenes"],
              "tracks":p.get("timeline",{}).get("tracks",[]),
              "assets":[{k:v for k,v in a.items() if k!="path"} for a in p["assets"]]}
    target=d/"timeline.json"; target.write_text(json.dumps(timeline,indent=2),encoding="utf-8")
    return FileResponse(target,filename="timeline.json",media_type="application/json")

@app.post("/api/projects/{pid}/cancel")
def cancel(pid: str):
    p=project_dir(pid)
    # FFmpeg process cancellation is intentionally a production worker feature; local task is marked.
    p["status"]="cancel_requested"
    return {"status":"cancel_requested","note":"Cancellation is recorded; process isolation is required for hard worker termination."}


@app.get("/api/projects/{pid}/source")
def source_video(pid: str):
    project_dir(pid)
    src = DB[pid].get("source")
    if not src or not Path(src).exists(): raise HTTPException(404, "Source video not found")
    ext = Path(src).suffix.lower()
    media = {".mp4":"video/mp4",".mov":"video/quicktime",".webm":"video/webm",".mkv":"video/x-matroska",".avi":"video/x-msvideo"}.get(ext,"application/octet-stream")
    return FileResponse(src, media_type=media)
