import asyncio
from pydantic import HttpUrl
import os
import httpx
from fastapi import Response
from pydantic import Field
from dotenv import load_dotenv

load_dotenv()

SPEECH_API_KEY = os.getenv("SPEECH_API_KEY")

from fastapi import FastAPI, HTTPException, UploadFile, File
from pydantic import BaseModel
from uuid import uuid4

app = FastAPI(title="PixelPals API")

sessions = {}


@app.get("/")
def home():
    return {"message": "Welcome to PixelPals!"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/sessions")
def create_session():
    session_id = str(uuid4())
    sessions[session_id] = []

    return {
        "session_id": session_id,
        "scene": "cafe"
    }


class ChatRequest(BaseModel):
    session_id: str
    message: str


@app.post("/chat")
def chat(request: ChatRequest):
    if request.session_id not in sessions:
        raise HTTPException(status_code=404, detail="Session not found")

    reply = "Hello! What would you like to order?"

    sessions[request.session_id].append({
        "user": request.message,
        "npc": reply
    })

    return {
        "user_message": request.message,
        "reply": reply
    }
@app.get("/sessions/{session_id}/messages")
def get_messages(session_id: str):

    if session_id not in sessions:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    return {
        "session_id": session_id,
        "messages": sessions[session_id],
        "total": len(sessions[session_id])
    }

@app.post("/upload-audio")
async def upload_audio(file: UploadFile = File(...)):

    limit = 10 * 1024 * 1024
    audio = await file.read(limit + 1)

    if not audio:
        raise HTTPException(400, "Empty file")

    if len(audio) > limit:
        raise HTTPException(413, "File too large")

    if not (file.content_type or "").startswith("audio/"):
        raise HTTPException(415, "Expected audio")

    return {
        "filename": file.filename,
        "content_type": file.content_type,
        "size_bytes": len(audio),
        "status": "Audio received"
    }

class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)


TASKS = "https://api.openai-next.com/elevenlabs/v1/tasks"


async def run_speech(model, inputs):

    key = os.getenv("SPEECH_API_KEY")

    if not key:
        raise HTTPException(500, "Missing SPEECH_API_KEY")

    headers = {
        "Authorization": f"Bearer {key}"
    }

    try:
        async with asyncio.timeout(180), httpx.AsyncClient(timeout=30) as client:

            # 提交任务
            r = await client.post(
                TASKS,
                headers=headers,
                json={
                    "model": model,
                    "input": inputs
                }
            )

            r.raise_for_status()

            # 获取任务编号
            task_id = r.json()["data"]["task_id"]

            # 查询任务进度
            while True:

                await asyncio.sleep(5)

                r = await client.get(
                    f"{TASKS}/{task_id}",
                    headers=headers
                )

                r.raise_for_status()

                task = r.json()

                # 任务完成
                if task["status"] == "completed":
                    return {
                        "output": task["outputs"][0]
                    }

                # 任务失败
                if task["status"] in (
                    "failed", "cancelled", "canceled"
                ):
                    raise HTTPException(
                        502, "OpenDev task failed"
                    )

    except httpx.HTTPStatusError as e:
        raise HTTPException(
            502, f"OpenDev HTTP {e.response.status_code}"
        )

    except (TimeoutError, httpx.TimeoutException):
        raise HTTPException(504, "OpenDev timeout")

    except httpx.RequestError:
        raise HTTPException(502, "Cannot reach OpenDev")

    except (ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(
            502, "Unexpected OpenDev response"
        )

@app.post("/tts")
async def tts(body: SpeechRequest):

    return await run_speech(
        "eleven_flash_v2_5/text-to-speech",
        {
            "voice_id": "21m00Tcm4TlvDq8ikWAM",
            "text": body.text
        }
    )

class AudioSource(BaseModel):
    source_url: HttpUrl


@app.post("/stt")
async def stt(body: AudioSource):

    return await run_speech(
        "scribe_v2/speech-to-text",
        {
            "source_url": str(body.source_url)
        }
    )