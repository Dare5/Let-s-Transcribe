from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import json
import os

import requests
import romkan
from sudachipy import tokenizer as sudachi_tokenizer
from sudachipy import dictionary as sudachi_dictionary

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
GLADIA_API_KEY = os.environ.get("GLADIA_API_KEY")
AZURE_TRANSLATOR_KEY = os.environ.get("AZURE_TRANSLATOR_KEY")
AZURE_TRANSLATOR_REGION = os.environ.get("AZURE_TRANSLATOR_REGION")
AZURE_TRANSLATOR_ENDPOINT = os.environ.get("AZURE_TRANSLATOR_ENDPOINT", "").rstrip("/")

_sudachi_tokenizer_obj = sudachi_dictionary.Dictionary(dict_type="small").create()
_sudachi_mode = sudachi_tokenizer.Tokenizer.SplitMode.C


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        job_id = query.get("job_id", [None])[0]

        auth_header = self.headers.get("Authorization", "")
        access_token = auth_header.replace("Bearer ", "").strip()

        if not access_token:
            self._send_json(401, {"error": "missing Authorization header"})
            return
        if not job_id:
            self._send_json(400, {"error": "missing 'job_id' query parameter"})
            return

        try:
            job = get_own_job(access_token, job_id)
            if job is None:
                self._send_json(404, {"error": "job not found"})
                return

            if job["status"] == "transcribing":
                job = refresh_from_gladia(job)

            self._send_json(200, job)
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)


def get_own_job(access_token, job_id):
    # Uses the caller's own session (not the service role key) so Supabase's
    # RLS policies decide what's visible — this can only ever return a job
    # that belongs to the signed-in user, enforced by the database itself.
    resp = requests.get(
        f"{SUPABASE_URL}/rest/v1/jobs",
        headers={
            "Authorization": f"Bearer {access_token}",
            "apikey": SUPABASE_ANON_KEY,
        },
        params={"id": f"eq.{job_id}", "select": "*"},
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"failed to look up job ({resp.status_code}): {resp.text}")
    rows = resp.json()
    return rows[0] if rows else None


def refresh_from_gladia(job):
    gladia_resp = requests.get(
        f"https://api.gladia.io/v2/pre-recorded/{job['gladia_job_id']}",
        headers={"x-gladia-key": GLADIA_API_KEY},
    )
    if gladia_resp.status_code >= 300:
        raise RuntimeError(f"Gladia status check failed ({gladia_resp.status_code}): {gladia_resp.text}")
    gladia_job = gladia_resp.json()
    gladia_status = gladia_job["status"]

    if gladia_status == "done":
        raw_sentences = gladia_job["result"]["transcription"]["sentences"]
        transcript = enrich_sentences(raw_sentences, job["language"])
        update_job(job["id"], {"status": "done", "transcript": transcript})
        job["status"] = "done"
        job["transcript"] = transcript
    elif gladia_status == "error":
        error_message = str(gladia_job.get("error", "Gladia transcription failed"))
        update_job(job["id"], {"status": "error", "error_message": error_message})
        job["status"] = "error"
        job["error_message"] = error_message
    # queued / processing: leave the job as "transcribing", nothing to update yet

    return job


def enrich_sentences(sentences, language):
    original_texts = [s["sentence"] for s in sentences]
    translations = translate_batch(original_texts, source_language=language)

    enriched = []
    for sentence, translation in zip(sentences, translations):
        original = sentence["sentence"]
        enriched.append({
            "original": original,
            "romanization": romanize(original, language),
            "translation": translation,
            "start": sentence["start"],
            "end": sentence["end"],
        })
    return enriched


def translate_batch(texts, source_language):
    resp = requests.post(
        f"{AZURE_TRANSLATOR_ENDPOINT}/translate",
        params={"api-version": "3.0", "from": source_language, "to": "en"},
        headers={
            "Ocp-Apim-Subscription-Key": AZURE_TRANSLATOR_KEY,
            "Ocp-Apim-Subscription-Region": AZURE_TRANSLATOR_REGION,
            "Content-Type": "application/json",
        },
        json=[{"Text": text} for text in texts],
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"Azure Translator failed ({resp.status_code}): {resp.text}")
    return [item["translations"][0]["text"] for item in resp.json()]


def romanize(text, language):
    if language != "ja":
        return None
    morphemes = _sudachi_tokenizer_obj.tokenize(text, _sudachi_mode)
    words = [romkan.to_hepburn(m.reading_form()) for m in morphemes]
    return " ".join(w for w in words if w)


def update_job(job_id, fields):
    resp = requests.patch(
        f"{SUPABASE_URL}/rest/v1/jobs",
        headers={
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
            "Content-Type": "application/json",
        },
        params={"id": f"eq.{job_id}"},
        json=fields,
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"failed to update job ({resp.status_code}): {resp.text}")
