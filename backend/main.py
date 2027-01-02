import json
from time import perf_counter
from supabase import create_client
from fastapi.concurrency import run_in_threadpool
from pathlib import Path
import asyncio
from pydantic import HttpUrl
import os
import httpx
from fastapi import Response
from pydantic import Field
from dotenv import load_dotenv

load_dotenv()
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_SECRET_KEY")
if not SUPABASE_URL or not SUPABASE_KEY:
    raise RuntimeError("Missing Supabase configuration")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


SPEECH_API_KEY = os.getenv("SPEECH_API_KEY")

from fastapi import FastAPI, HTTPException, UploadFile, File
from pydantic import BaseModel
from uuid import UUID, uuid4

app = FastAPI(title="PixelPals API")



@app.get("/")
def home():
    return {"message": "Welcome to PixelPals!"}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/sessions")
def create_session():

    session_id = str(uuid4())

    data = {
        "session_id": session_id,
        "scene": "cafe",
        "task_completed": False
    }

    try:
        supabase.table("sessions").insert(data).execute()

    except Exception as e:
        print("Database error:", type(e).__name__)
        raise HTTPException(500, "Failed to create session")


    return {
        "session_id": session_id,
        "scene": "cafe",
        "status": "Session created"
    }

def npc_reply(session_id, message):
    key = os.getenv("OPENAI_NEXT_API_KEY") or SPEECH_API_KEY

    if not key:
        raise HTTPException(500, "Missing chat API key")

    if not message.strip():
        raise HTTPException(422, "Empty message")

    # 获取最近20条历史消息
    history = (
        supabase.table("messages")
        .select("role,content,created_at")
        .eq("session_id", session_id)
        .order("created_at", desc=True)
        .order("role")
        .limit(20)
        .execute()
    )

    # 设置NPC身份
    messages = [{
        "role": "system",
        "content": "You are a friendly cafe barista. Remember the order. "
                   "Reply naturally in simple English within 20 words."
    }]

    # 加入历史对话
    for row in reversed(history.data):
        if row["role"] in ("user", "npc"):
            messages.append({
                "role": "assistant" if row["role"] == "npc" else "user",
                "content": row["content"]
            })

    # 加入当前用户输入
    messages.append({
        "role": "user",
        "content": message
    })

    parts = []

    try:
        with httpx.stream(
            "POST",
            "https://api.openai-next.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {key}"
            },
            json={
                "model": "gpt-5.4-mini",
                "messages": messages,
                "stream": True
            },
            timeout=30
        ) as res:

            res.raise_for_status()

            for line in res.iter_lines():
                if not line.startswith("data:"):
                    continue

                data = line[5:].strip()

                if data == "[DONE]":
                    reply = "".join(parts).strip()

                    if reply:
                        return reply

                    break

                chunk = json.loads(data)

                if "error" in chunk:
                    raise HTTPException(502, "Chat stream error")

                for choice in chunk.get("choices", []):
                    parts.append(
                        choice.get("delta", {}).get("content") or ""
                    )

    except httpx.TimeoutException:
        raise HTTPException(504, "Chat timeout")

    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            502,
            f"Chat HTTP {exc.response.status_code}"
        )

    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, "Invalid chat response")

    raise HTTPException(502, "Empty or incomplete reply")

class ChatRequest(BaseModel):
    session_id: str
    message: str


@app.post("/chat")
def chat(request: ChatRequest):

    # 从数据库检查会话是否存在
    session = (
        supabase.table("sessions")
        .select("session_id")
        .eq("session_id", request.session_id)
        .execute()
    )

    if not session.data:
        raise HTTPException(404, "Session not found")

    # 暂时使用模拟 AI 回复
        # 调用真实AI生成回复
    reply = npc_reply(request.session_id, request.message)

    # 准备双方的对话数据
    messages = [
        {
            "session_id": request.session_id,
            "role": "user",
            "content": request.message
        },
        {
            "session_id": request.session_id,
            "role": "npc",
            "content": reply
        }
    ]

    # 将双方对话一起写入数据库
    try:
        supabase.table("messages").insert(messages).execute()

    except Exception as e:
        print("Database error:", type(e).__name__)
        raise HTTPException(500, "Failed to save messages")

    return {
        "user_message": request.message,
        "reply": reply
    }
@app.get("/sessions/{session_id}/messages")
def get_messages(session_id: str):

    # 检查会话是否存在
    session = (
        supabase.table("sessions")
        .select("session_id")
        .eq("session_id", session_id)
        .execute()
    )

    if not session.data:
        raise HTTPException(404, "Session not found")

    # 查询该会话的全部对话
    result = (
        supabase.table("messages")
        .select("*")
        .eq("session_id", session_id)
        .order("created_at")
        .order("role", desc=True)
        .execute()
    )

    return {
        "session_id": session_id,
        "messages": result.data,
        "total": len(result.data)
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

    # 获取文件后缀
    extension = Path(file.filename or "").suffix.lower()

    if extension not in {".mp3", ".wav", ".m4a", ".webm"}:
        raise HTTPException(415, "Unsupported audio format")

    # 生成唯一文件名
    filename = f"{uuid4()}{extension}"

    # 设置云端存储路径
    path = f"recordings/{filename}"

    bucket = supabase.storage.from_("audio")

    try:
        # 上传到 Supabase
        await run_in_threadpool(
            bucket.upload,
            path,
            audio,
            {"content-type": file.content_type or str()}
        )

        # 生成有效期为10分钟的临时链接
        result = await run_in_threadpool(
            bucket.create_signed_url,
            path,
            600
        )

        signed_url = result["signedURL"]

        if not signed_url:
            raise ValueError("Missing signed URL")

    except Exception as e:
        print("Storage error:", type(e).__name__)
        raise HTTPException(502, "Audio storage failed")

    return {
        "filename": filename,
        "path": path,
        "audio_url": signed_url,
        "status": "Upload successful"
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

@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...)):

    # 记录开始时间
    start = perf_counter()

    # 上传录音并生成临时链接
    uploaded = await upload_audio(file)

    ready = perf_counter()

    # 自动调用语音识别
    result = await stt(
        AudioSource(source_url=HttpUrl(uploaded["audio_url"]))
    )

    end = perf_counter()

    # 返回识别结果
    return {
        "transcript": result["output"],
        "audio_path": uploaded["path"],
        "upload_seconds": round(ready - start, 2),
        "stt_seconds": round(end - ready, 2)
    }

@app.post("/sessions/{session_id}/voice-messages")
async def save_voice(session_id: UUID, file: UploadFile = File(...)):
    sid = str(session_id)

    query = (
        supabase.table("sessions")
        .select("session_id")
        .eq("session_id", sid)
    )

    session = await run_in_threadpool(query.execute)

    if not session.data:
        raise HTTPException(404, "Session not found")

    result = await transcribe(file)
    text = result["transcript"]

    if not isinstance(text, str) or not text.strip():
        raise HTTPException(502, "No transcript")

    row = {
        "message_id": str(uuid4()),
        "session_id": sid,
        "role": "user",
        "content": text,
        "audio_path": result["audio_path"]
    }

    await run_in_threadpool(
        supabase.table("messages").insert(row).execute
    )

    return row


@app.get("/sessions/{session_id}/messages/{message_id}/audio")
def replay_audio(session_id: UUID, message_id: UUID):
    result = (
        supabase.table("messages")
        .select("audio_path")
        .eq("session_id", str(session_id))
        .eq("message_id", str(message_id))
        .execute()
    )

    if not result.data or not result.data[0]["audio_path"]:
        raise HTTPException(404, "No recording")

    path = result.data[0]["audio_path"]

    signed = supabase.storage.from_("audio").create_signed_url(
        path, 600
    )

    if not signed.get("signedURL"):
        raise HTTPException(502, "Cannot sign recording")

    return {
        "audio_url": signed["signedURL"],
        "expires_in": 600
    }