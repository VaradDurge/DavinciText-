"""Local web server: upload -> background transcription job -> build captions/exports."""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
import uuid
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .captions import (
    FPS,
    Caption,
    Word,
    apply_timing,
    group_words,
    report,
    to_frames,
    to_srt,
)
from .lua import build_lua, one_line

log = logging.getLogger("davtext")
STATIC = Path(__file__).parent / "static"
WORKDIR = Path(tempfile.mkdtemp(prefix="davtext-"))
ALLOWED = {".wav", ".mp3", ".m4a", ".mp4", ".mov"}

app = FastAPI(title="DavinciText+")

# The hosted UI (Vercel) talks to this engine on 127.0.0.1. Any website can send requests to localhost,
# so only exact, known origins are allowed; everything else with an Origin header is refused.
HOSTED_ORIGINS = {"https://opendavinci.vercel.app"} | {
    o.strip() for o in os.environ.get("DAVTEXT_ORIGINS", "").split(",") if o.strip()
}
_LOCAL_ORIGIN = re.compile(r"http://(localhost|127\.0\.0\.1)(:\d+)?")


def origin_allowed(origin: str) -> bool:
    return origin in HOSTED_ORIGINS or bool(_LOCAL_ORIGIN.fullmatch(origin))


@app.middleware("http")
async def origin_guard(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin is None:  # same-origin navigation, <audio src>, curl
        return await call_next(request)
    if not origin_allowed(origin):
        return JSONResponse({"detail": "origin not allowed"}, status_code=403)
    cors = {
        "Access-Control-Allow-Origin": origin,
        "Vary": "Origin",
        # Chrome's private/local network access: a public https page calling 127.0.0.1
        "Access-Control-Allow-Private-Network": "true",
    }
    if request.method == "OPTIONS":
        return Response(status_code=204, headers={
            **cors,
            "Access-Control-Allow-Methods": "GET, POST",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "600",
        })
    response = await call_next(request)
    response.headers.update(cors)
    return response
jobs: dict[str, dict] = {}  # ponytail: in-memory, local single-user tool; a restart forgets jobs


def _update(job_id: str, **kw) -> None:
    jobs[job_id] = {**jobs[job_id], **kw}


def _run_job(job_id: str, path: Path, language: str | None, model: str) -> None:
    from . import transcribe as tx  # heavy import (torch) kept off server start

    def progress(p: float, msg: str) -> None:
        _update(job_id, progress=round(p, 3), message=msg)

    try:
        result = tx.transcribe(str(path), language, model, progress)
        audio = result.pop("audio")
        tx.write_wav(audio, str(path.parent / "audio.wav"))
        _update(job_id, peaks=tx.peaks(audio))
        _update(job_id, status="done", progress=1.0, message="Done", result=result)
    except Exception as e:  # surfaced to the UI, full trace in the terminal
        log.exception("job %s failed", job_id)
        _update(job_id, status="error", message=str(e) or e.__class__.__name__)
    finally:
        path.unlink(missing_ok=True)


@app.get("/api/options")
def options() -> dict:
    from .transcribe import ALIGN_LANGUAGES, MODELS

    return {"fps": list(FPS), "languages": ALIGN_LANGUAGES, "models": MODELS}


@app.post("/api/jobs")
def create_job(file: UploadFile = File(...), language: str = Form("auto"), model: str = Form("large-v3-turbo")) -> dict:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"Unsupported file type {ext or '(none)'}. Use wav, mp3, m4a, mp4 or mov.")
    job_id = uuid.uuid4().hex
    job_dir = WORKDIR / job_id
    job_dir.mkdir()
    path = job_dir / f"input{ext}"
    with path.open("wb") as out:
        shutil.copyfileobj(file.file, out, length=8 * 1024 * 1024)  # streamed, fine for multi-GB video
    jobs[job_id] = {"status": "running", "progress": 0.0, "message": "Queued", "filename": file.filename}
    lang = None if language in ("", "auto") else language
    threading.Thread(target=_run_job, args=(job_id, path, lang, model), daemon=True).start()
    return {"id": job_id}


def _job(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(404, "Unknown job (the server may have restarted). Upload again.")
    return jobs[job_id]


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict:
    job = _job(job_id)
    return {k: v for k, v in job.items() if k != "peaks"}


@app.get("/api/jobs/{job_id}/peaks")
def job_peaks(job_id: str) -> dict:
    from .transcribe import PEAKS_PER_SECOND

    return {"rate": PEAKS_PER_SECOND, "peaks": _job(job_id).get("peaks", [])}


@app.get("/api/jobs/{job_id}/audio.wav")
def job_audio(job_id: str) -> FileResponse:
    _job(job_id)
    path = WORKDIR / job_id / "audio.wav"
    if not path.exists():
        raise HTTPException(404, "Audio not ready")
    return FileResponse(path, media_type="audio/wav")


class WordIn(BaseModel):
    word: str
    start: float = Field(ge=0)
    end: float = Field(ge=0)


class CaptionIn(BaseModel):
    text: str = Field(max_length=500)
    start: float = Field(ge=0)
    end: float = Field(ge=0)


class BuildIn(BaseModel):
    per_caption: int = Field(2, ge=1, le=6)
    fps: str = "24"
    start_tc: str = "01:00:00:00"
    language: str | None = None
    words: list[WordIn] | None = None        # regroup from words ...
    captions: list[CaptionIn] | None = None  # ... or keep the user's edited captions


@app.post("/api/build")
def build_outputs(req: BuildIn) -> dict:
    try:
        if req.captions is not None:
            caps = sorted((Caption(c.text.strip(), c.start, max(c.end, c.start)) for c in req.captions), key=lambda c: c.start)
        elif req.words is not None:
            words = [Word(w.word, w.start, max(w.end, w.start)) for w in req.words]
            caps = apply_timing(group_words(words, req.per_caption, req.language))
        else:
            raise ValueError("send words or captions")
        framed = to_frames(caps, req.fps, req.start_tc)
        lua = build_lua(framed, req.fps, req.start_tc)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {
        "captions": [asdict(c) for c in framed],
        "srt": to_srt(framed, req.fps),
        "lua": lua,
        "lua_oneline": one_line(lua),
        "report": report(framed, req.fps, req.start_tc),
    }


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    port = int(os.environ.get("PORT", "8765"))
    print(f"\n  DavinciText+ running at http://127.0.0.1:{port}\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
