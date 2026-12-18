from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import imageio_ffmpeg
from openai import OpenAI


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
FONT = Path("/System/Library/Fonts/Supplemental/Arial.ttf")
if not FONT.exists():
    FONT = Path("/System/Library/Fonts/Helvetica.ttc")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
app = FastAPI(title="FrameDock")


class AIRequest(BaseModel):
    project_id: str
    duration: float
    instruction: str
    state: dict[str, Any] | None = None
    cloud_file_id: str | None = None


class ExportRequest(BaseModel):
    project_id: str
    duration: float
    segments: list[dict[str, Any]]
    transcript: list[dict[str, Any]] = []
    settings: dict[str, Any] = {}


class DeleteRequest(BaseModel):
    cloud_file_id: str


def project_dir(pid: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", pid):
        raise HTTPException(400, "Invalid project ID")
    d = DATA / pid
    if not d.is_dir():
        raise HTTPException(404, "Project not found")
    return d


def source_path(pid: str) -> Path:
    matches = list(project_dir(pid).glob("source.*"))
    if not matches:
        raise HTTPException(404, "Source video not found")
    return matches[0]


def api_client(key: str | None) -> OpenAI:
    actual = (key or os.getenv("OPENAI_API_KEY") or "").strip()
    if not actual:
        raise HTTPException(400, "Add an OpenAI API key to use Astra features")
    return OpenAI(api_key=actual, timeout=180)


def parse_json(raw: str) -> dict[str, Any]:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        begin, end = raw.find("{"), raw.rfind("}")
        if begin < 0 or end <= begin:
            raise HTTPException(502, "Astra returned no edit plan")
        try:
            return json.loads(raw[begin : end + 1])
        except json.JSONDecodeError:
            raise HTTPException(502, "Astra returned an invalid edit plan")


def clean_plan(plan: dict[str, Any], duration: float) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise HTTPException(502, "Invalid edit plan")
    segments = []
    for item in plan.get("segments", [])[:40]:
        try:
            a, b = max(0.0, float(item["start"])), min(duration, float(item["end"]))
        except (KeyError, TypeError, ValueError):
            continue
        if b - a >= 0.15:
            segments.append({"id": uuid.uuid4().hex[:10], "start": round(a, 2), "end": round(b, 2), "title": str(item.get("title", ""))[:120], "reason": str(item.get("reason", ""))[:280]})
    transcript = []
    for item in plan.get("transcript", [])[:300]:
        try:
            a, b = max(0.0, float(item["start"])), min(duration, float(item["end"]))
        except (KeyError, TypeError, ValueError):
            continue
        if b > a:
            transcript.append({"start": round(a, 2), "end": round(b, 2), "text": str(item.get("text", ""))[:400]})
    settings = plan.get("settings") or {}
    return {
        "message": str(plan.get("message", "I prepared an edit plan."))[:1200],
        "suggestions": [str(s)[:200] for s in plan.get("suggestions", [])[:6]],
        "segments": segments,
        "transcript": transcript,
        "settings": {
            "format": settings.get("format") if settings.get("format") in ("landscape", "portrait", "square") else "landscape",
            "effect": settings.get("effect") if settings.get("effect") in ("none", "vivid", "mono", "warm", "cool") else "none",
            "captions": bool(settings.get("captions", False)),
        },
    }


@app.get("/api/config")
def config():
    return {"server_key": bool(os.getenv("OPENAI_API_KEY")), "ffmpeg": bool(FFMPEG)}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    ext = Path(file.filename or "video.mp4").suffix.lower()
    if ext not in (".mp4", ".mov", ".m4v", ".webm", ".mkv"):
        raise HTTPException(400, "Use an MP4, MOV, WebM, or MKV video")
    pid = uuid.uuid4().hex
    d = DATA / pid
    d.mkdir()
    target = d / f"source{ext}"
    total = 0
    with target.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            total += len(chunk)
            if total > 250 * 1024 * 1024:
                target.unlink(missing_ok=True)
                d.rmdir()
                raise HTTPException(413, "Video exceeds the 250 MB limit")
            out.write(chunk)
    if total == 0:
        target.unlink(missing_ok=True)
        d.rmdir()
        raise HTTPException(400, "Empty video")
    return {"project_id": pid, "filename": file.filename, "bytes": total}


@app.post("/api/ai")
def ai_edit(req: AIRequest, x_openai_key: str | None = Header(default=None)):
    path = source_path(req.project_id)
    client = api_client(x_openai_key)
    cloud_id = req.cloud_file_id
    try:
        if not cloud_id:
            with path.open("rb") as f:
                cloud_id = client.files.create(file=f, purpose="user_data").id
        state = req.state or {}
        instruction = req.instruction[:3000].strip()
        if not instruction:
            instruction = "Create a compelling first edit and transcript."
        prompt = f"""You are a thoughtful video editor. Watch and listen to the uploaded video, then produce a practical edit plan as a single JSON object, no markdown. Source duration: {req.duration:.2f} seconds. User instruction: {instruction}

Current edit state (keep existing choices unless the user asks to change them): {json.dumps(state, ensure_ascii=False)[:20000]}

Schema: {{"message":"brief explanation of edits","suggestions":["concrete optional improvement"],"segments":[{{"start":0.0,"end":4.2,"title":"optional short title overlay","reason":"why this shot belongs"}}],"transcript":[{{"start":0.0,"end":2.0,"text":"spoken words"}}],"settings":{{"format":"landscape|portrait|square","effect":"none|vivid|mono|warm|cool","captions":true}}}}.

Important: Use source timestamps in seconds, preserve complete sentences, and keep every cut within the source duration. For a first edit, select the most engaging moments rather than the whole video. For chat requests, return the FULL revised state. Transcript should reflect what is actually heard, broken into short caption-sized phrases with approximate timestamps. If you cannot hear speech, return an empty transcript. Do not invent dialogue. Suggestions should be specific to this footage. If the user merely asks a question, explain and preserve the current edit state."""
        response = client.responses.create(
            model="gpt-6.3-astra",
            tools=[{"type": "video_read", "execution": "server"}],
            input=[{"role": "user", "content": [
                {"type": "input_video_reference", "execution": "server", "file_id": cloud_id},
                {"type": "input_text", "text": prompt},
            ]}],
        )
        plan = clean_plan(parse_json(response.output_text), req.duration)
        plan["cloud_file_id"] = cloud_id
        return plan
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Astra request failed: {str(exc)[:300]}")


@app.post("/api/delete-cloud")
def delete_cloud(req: DeleteRequest, x_openai_key: str | None = Header(default=None)):
    try:
        api_client(x_openai_key).files.delete(req.cloud_file_id)
        return {"deleted": True}
    except Exception as exc:
        raise HTTPException(502, f"Could not delete cloud file: {str(exc)[:200]}")


def ffescape(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def write_text(d: Path, stem: str, text: str) -> Path:
    p = d / f"{stem}.txt"
    p.write_text(text, encoding="utf-8")
    return p


@app.post("/api/export")
def export(req: ExportRequest):
    source = source_path(req.project_id)
    d = project_dir(req.project_id)
    if not req.segments or len(req.segments) > 40:
        raise HTTPException(400, "Add 1 to 40 clips before exporting")
    fmt = req.settings.get("format", "landscape")
    dimensions = {"landscape": (1280, 720), "portrait": (720, 1280), "square": (720, 720)}
    if fmt not in dimensions:
        raise HTTPException(400, "Invalid aspect ratio")
    width, height = dimensions[fmt]
    effect = req.settings.get("effect", "none")
    effects = {"none": "", "vivid": "eq=contrast=1.13:saturation=1.3", "mono": "hue=s=0", "warm": "colorbalance=rs=.08:gs=.02:bs=-.06", "cool": "colorbalance=rs=-.04:gs=.01:bs=.08"}
    if effect not in effects:
        raise HTTPException(400, "Invalid effect")
    job = d / f"render-{uuid.uuid4().hex[:8]}"
    job.mkdir()
    parts = []
    font = ffescape(FONT) if FONT.exists() else None
    for i, seg in enumerate(req.segments):
        try:
            start, end = float(seg["start"]), float(seg["end"])
        except (ValueError, TypeError, KeyError):
            raise HTTPException(400, f"Invalid times in clip {i + 1}")
        if start < 0 or end > req.duration + .25 or end - start < .15:
            raise HTTPException(400, f"Clip {i + 1} is outside the source video")
        filters = [f"scale={width}:{height}:force_original_aspect_ratio=increase", f"crop={width}:{height}", "setsar=1"]
        if effects[effect]:
            filters.append(effects[effect])
        title = str(seg.get("title", "")).strip()[:120]
        if title and font:
            txt = write_text(job, f"title-{i}", title)
            filters.append(f"drawtext=fontfile='{font}':textfile='{ffescape(txt)}':fontcolor=white:fontsize={round(width*.045)}:box=1:boxcolor=black@0.6:boxborderw=18:x=(w-text_w)/2:y=h*0.12:enable='between(t,0,3)'")
        if req.settings.get("captions") and font:
            c = 0
            for line in req.transcript:
                try:
                    a, b = float(line["start"]), float(line["end"])
                except (ValueError, TypeError, KeyError):
                    continue
                if b <= start or a >= end or not str(line.get("text", "")).strip():
                    continue
                a, b = max(0, a-start), min(end-start, b-start)
                txt = write_text(job, f"caption-{i}-{c}", str(line["text"])[:250])
                filters.append(f"drawtext=fontfile='{font}':textfile='{ffescape(txt)}':fontcolor=white:fontsize={round(width*.035)}:box=1:boxcolor=black@0.7:boxborderw=12:x=(w-text_w)/2:y=h*0.78:enable='between(t,{a:.3f},{b:.3f})'")
                c += 1
                if c >= 60:
                    break
        filters.append("format=yuv420p")
        part = job / f"part-{i:03d}.mp4"
        command = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-ss", str(start), "-i", str(source), "-t", str(end-start), "-vf", ",".join(filters), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(part)]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, f"Clip {i + 1} took too long to render")
        if result.returncode != 0:
            raise HTTPException(500, f"Clip {i + 1} failed to render: {result.stderr[-500:]}")
        parts.append(part)
    listing = job / "parts.txt"
    listing.write_text("".join(f"file '{p}'\n" for p in parts))
    output = d / f"framedock-{int(time.time())}.mp4"
    result = subprocess.run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(output)], capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise HTTPException(500, f"Could not join clips: {result.stderr[-500:]}")
    return {"download_url": f"/api/download/{req.project_id}/{output.name}", "bytes": output.stat().st_size, "seconds": round(sum(float(s["end"])-float(s["start"]) for s in req.segments), 2)}


@app.get("/api/download/{project_id}/{filename}")
def download(project_id: str, filename: str):
    if not re.fullmatch(r"framedock-\d+\.mp4", filename):
        raise HTTPException(400, "Invalid filename")
    path = project_dir(project_id) / filename
    if not path.exists():
        raise HTTPException(404, "Export not found")
    return FileResponse(path, media_type="video/mp4", filename=filename)


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
