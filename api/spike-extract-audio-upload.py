from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
import json
import os
import time
import subprocess

import requests
import imageio_ffmpeg

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        video_object = query.get("video", [None])[0]

        if not video_object:
            self._send_json(400, {"error": "missing 'video' query parameter (object name in the videos bucket)"})
            return

        try:
            result = extract_and_upload(video_object)
            self._send_json(200, result)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)


def extract_and_upload(video_object):
    t_start = time.time()

    video_ext = os.path.splitext(video_object)[1] or ".mp4"
    video_path = f"/tmp/input{video_ext}"

    t_download_start = time.time()
    resp = requests.get(
        f"{SUPABASE_URL}/storage/v1/object/videos/{quote(video_object)}",
        headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
        },
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"Failed to download video ({resp.status_code}): {resp.text}")
    with open(video_path, "wb") as f:
        f.write(resp.content)
    download_seconds = round(time.time() - t_download_start, 2)
    video_size_bytes = os.path.getsize(video_path)

    t_extract_start = time.time()
    audio_path = "/tmp/output.mp3"
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [ffmpeg_exe, "-y", "-i", video_path, "-vn", "-acodec", "libmp3lame", "-q:a", "2", audio_path],
        check=True,
        capture_output=True,
    )
    extraction_seconds = round(time.time() - t_extract_start, 2)
    audio_size_bytes = os.path.getsize(audio_path)

    t_upload_start = time.time()
    object_name = f"spike-{int(time.time())}.mp3"
    with open(audio_path, "rb") as f:
        resp = requests.post(
            f"{SUPABASE_URL}/storage/v1/object/audio/{object_name}",
            headers={
                "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
                "apikey": SUPABASE_SERVICE_ROLE_KEY,
                "Content-Type": "audio/mpeg",
            },
            data=f,
        )
    upload_seconds = round(time.time() - t_upload_start, 2)

    os.remove(video_path)
    os.remove(audio_path)

    if resp.status_code >= 300:
        raise RuntimeError(f"Supabase upload failed ({resp.status_code}): {resp.text}")

    return {
        "ok": True,
        "video_size_bytes": video_size_bytes,
        "audio_size_bytes": audio_size_bytes,
        "storage_object": object_name,
        "timings": {
            "download_seconds": download_seconds,
            "extraction_seconds": extraction_seconds,
            "upload_seconds": upload_seconds,
            "total_seconds": round(time.time() - t_start, 2),
        },
    }
