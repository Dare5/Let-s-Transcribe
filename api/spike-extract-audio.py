from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import base64
import json
import os
import time
import mimetypes

import yt_dlp
import requests

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
YOUTUBE_COOKIES_B64 = os.environ.get("YOUTUBE_COOKIES_B64")
COOKIES_PATH = "/tmp/cookies.txt"


def write_cookies_file():
    if not YOUTUBE_COOKIES_B64:
        return None
    if not os.path.exists(COOKIES_PATH):
        with open(COOKIES_PATH, "wb") as f:
            f.write(base64.b64decode(YOUTUBE_COOKIES_B64))
    return COOKIES_PATH


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        youtube_url = query.get("url", [None])[0]

        if not youtube_url:
            self._send_json(400, {"error": "missing 'url' query parameter"})
            return

        try:
            result = extract_and_upload(youtube_url)
            self._send_json(200, result)
        except Exception as e:
            debug = {"error": str(e)}
            try:
                debug["available_formats"] = list_formats(youtube_url)
            except Exception as e2:
                debug["format_lookup_error"] = str(e2)
            self._send_json(500, debug)

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)


def list_formats(youtube_url):
    ydl_opts = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "extractor_args": {
            "youtube": {
                "player_client": ["android_vr", "web_safari", "web_embedded"],
            }
        },
    }
    cookies_path = write_cookies_file()
    if cookies_path:
        ydl_opts["cookiefile"] = cookies_path

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(youtube_url, download=False)

    return [
        {
            "format_id": f.get("format_id"),
            "ext": f.get("ext"),
            "acodec": f.get("acodec"),
            "vcodec": f.get("vcodec"),
            "filesize": f.get("filesize") or f.get("filesize_approx"),
        }
        for f in info.get("formats", [])
    ]


def extract_and_upload(youtube_url):
    t_start = time.time()

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": "/tmp/%(id)s.%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "extractor_args": {
            "youtube": {
                "player_client": ["android_vr", "web_safari", "web_embedded"],
            }
        },
    }

    cookies_path = write_cookies_file()
    if cookies_path:
        ydl_opts["cookiefile"] = cookies_path

    t_extract_start = time.time()
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(youtube_url, download=True)
        file_path = ydl.prepare_filename(info)
    extraction_seconds = round(time.time() - t_extract_start, 2)

    if not os.path.exists(file_path):
        raise RuntimeError(f"expected downloaded file not found at {file_path}")

    file_size_bytes = os.path.getsize(file_path)
    content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    object_name = os.path.basename(file_path)

    t_upload_start = time.time()
    with open(file_path, "rb") as f:
        resp = requests.post(
            f"{SUPABASE_URL}/storage/v1/object/audio/{object_name}",
            headers={
                "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
                "apikey": SUPABASE_SERVICE_ROLE_KEY,
                "Content-Type": content_type,
            },
            data=f,
        )
    upload_seconds = round(time.time() - t_upload_start, 2)

    os.remove(file_path)

    if resp.status_code >= 300:
        raise RuntimeError(f"Supabase upload failed ({resp.status_code}): {resp.text}")

    return {
        "ok": True,
        "video_duration_seconds": info.get("duration"),
        "file_size_bytes": file_size_bytes,
        "storage_object": object_name,
        "timings": {
            "extraction_seconds": extraction_seconds,
            "upload_seconds": upload_seconds,
            "total_seconds": round(time.time() - t_start, 2),
        },
    }
