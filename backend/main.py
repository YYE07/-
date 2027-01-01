from fastapi import FastAPI, HTTPException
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