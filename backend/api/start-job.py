from http.server import BaseHTTPRequestHandler
from urllib.parse import quote
import json
import os
import time
import uuid
import subprocess

import requests
import imageio_ffmpeg

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
GLADIA_API_KEY = os.environ.get("GLADIA_API_KEY")

MAX_FILE_SIZE_BYTES = 45 * 1024 * 1024
SUPPORTED_LANGUAGES = {"ja"}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(content_length) or b"{}")

        auth_header = self.headers.get("Authorization", "")
        access_token = auth_header.replace("Bearer ", "").strip()

        if not access_token:
            self._send_json(401, {"error": "missing Authorization header"})
            return

        user = get_authenticated_user(access_token)
        if not user:
            self._send_json(401, {"error": "invalid or expired session"})
            return

        video_path = body.get("video_path")
        language = body.get("language")

        if not video_path:
            self._send_json(400, {"error": "missing 'video_path'"})
            return
        if language not in SUPPORTED_LANGUAGES:
            self._send_json(400, {"error": f"unsupported language '{language}'"})
            return

        try:
            result = start_job(user_id=user["id"], video_path=video_path, language=language)
            self._send_json(201, result)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)


def get_authenticated_user(access_token):
    resp = requests.get(
        f"{SUPABASE_URL}/auth/v1/user",
        headers={
            "Authorization": f"Bearer {access_token}",
            "apikey": SUPABASE_ANON_KEY,
        },
    )
    if resp.status_code != 200:
        return None
    return resp.json()


def start_job(user_id, video_path, language):
    head = requests.head(
        f"{SUPABASE_URL}/storage/v1/object/videos/{quote(video_path)}",
        headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
        },
    )
    if head.status_code >= 300:
        raise RuntimeError(f"video not found ({head.status_code})")
    content_length = int(head.headers.get("Content-Length", 0))
    if content_length > MAX_FILE_SIZE_BYTES:
        raise RuntimeError(f"video exceeds {MAX_FILE_SIZE_BYTES} byte limit")

    video_ext = os.path.splitext(video_path)[1] or ".mp4"
    local_video_path = f"/tmp/input{video_ext}"
    resp = requests.get(
        f"{SUPABASE_URL}/storage/v1/object/videos/{quote(video_path)}",
        headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
        },
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"failed to download video ({resp.status_code}): {resp.text}")
    with open(local_video_path, "wb") as f:
        f.write(resp.content)

    local_audio_path = "/tmp/audio.mp3"
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [ffmpeg_exe, "-y", "-i", local_video_path, "-vn", "-acodec", "libmp3lame", "-q:a", "2", local_audio_path],
        check=True,
        capture_output=True,
    )

    audio_object_name = f"{user_id}/{uuid.uuid4()}.mp3"
    with open(local_audio_path, "rb") as f:
        upload_resp = requests.post(
            f"{SUPABASE_URL}/storage/v1/object/audio/{quote(audio_object_name)}",
            headers={
                "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
                "apikey": SUPABASE_SERVICE_ROLE_KEY,
                "Content-Type": "audio/mpeg",
            },
            data=f,
        )
    if upload_resp.status_code >= 300:
        raise RuntimeError(f"failed to upload audio ({upload_resp.status_code}): {upload_resp.text}")

    os.remove(local_video_path)
    os.remove(local_audio_path)

    sign_resp = requests.post(
        f"{SUPABASE_URL}/storage/v1/object/sign/audio/{quote(audio_object_name)}",
        headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
        },
        json={"expiresIn": 3600},
    )
    if sign_resp.status_code >= 300:
        raise RuntimeError(f"failed to sign audio URL ({sign_resp.status_code}): {sign_resp.text}")
    signed_path = sign_resp.json()["signedURL"]
    signed_audio_url = f"{SUPABASE_URL}/storage/v1{signed_path}"

    gladia_resp = requests.post(
        "https://api.gladia.io/v2/pre-recorded",
        headers={"x-gladia-key": GLADIA_API_KEY, "Content-Type": "application/json"},
        json={"audio_url": signed_audio_url, "sentences": True},
    )
    if gladia_resp.status_code != 201:
        raise RuntimeError(f"Gladia kickoff failed ({gladia_resp.status_code}): {gladia_resp.text}")
    gladia_job_id = gladia_resp.json()["id"]

    job_resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/jobs",
        headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        },
        json={
            "user_id": user_id,
            "status": "transcribing",
            "source_type": "upload",
            "language": language,
            "video_title": os.path.basename(video_path),
            "gladia_job_id": gladia_job_id,
            "audio_storage_path": audio_object_name,
        },
    )
    if job_resp.status_code >= 300:
        raise RuntimeError(f"failed to create job row ({job_resp.status_code}): {job_resp.text}")
    job = job_resp.json()[0]

    return {"job_id": job["id"], "status": job["status"]}
