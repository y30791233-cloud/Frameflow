# FrameFlow AI

A local-first video asset extraction workspace. This repository implements the upload → analyze → asset browser → synchronized timeline → download/export workflow.

## Features
- FastAPI backend with video upload, metadata via `ffprobe`, scene detection via PySceneDetect, scene clip extraction via FFmpeg, thumbnails, periodic frames, original audio extraction, optional Whisper transcription, asset downloads, and ZIP export.
- Next.js / React / TypeScript frontend with dark editing UI, video preview, searchable asset list, inspector, time ruler, multi-track timeline, seeking, play/pause, zoom, and export controls.
- Media processing is performed locally. No media is sent to a third-party AI service by this project.

## Requirements
- Python 3.10+
- Node.js 20+
- FFmpeg + ffprobe installed and on PATH
- Optional: `pip install -r backend/requirements-ai.txt` for Whisper transcription
- Optional: install Demucs separately for source separation (not enabled by default; separation quality and runtime depend on model/hardware).

## Run locally

### Backend
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

### Frontend
In a second terminal:
```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```
Open http://localhost:3000. API defaults to http://localhost:8000.

## API
- `POST /api/projects` — create project
- `POST /api/projects/{id}/upload` — multipart video upload
- `POST /api/projects/{id}/analyze` — start analysis (background task)
- `GET /api/projects/{id}/status` — stage/progress
- `GET /api/projects/{id}/assets` — asset metadata
- `GET /api/assets/{id}` — asset metadata
- `GET /api/assets/{id}/download` — download asset
- `POST /api/projects/{id}/export/zip` — create ZIP
- `POST /api/projects/{id}/export/timeline` — export JSON timeline
- `GET /api/projects/{id}/download` — download generated ZIP
- `GET /docs` — interactive OpenAPI docs

## Notes / production hardening
This is a functional local development build, not a hosted multi-tenant deployment. Before production: move processing to Celery/RQ + Redis, use PostgreSQL for project/asset metadata, object storage for media, resumable multipart uploads, authenticated signed downloads, quotas, malware scanning, isolated FFmpeg workers, rate limits, and retention/cleanup jobs. BackgroundTasks are intentionally simple for local runs and are not durable across server restarts.
