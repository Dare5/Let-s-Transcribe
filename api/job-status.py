from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import json
import os
import re

import requests
from sudachipy import tokenizer as sudachi_tokenizer
from sudachipy import dictionary as sudachi_dictionary

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
GLADIA_API_KEY = os.environ.get("GLADIA_API_KEY")
AZURE_TRANSLATOR_KEY = os.environ.get("AZURE_TRANSLATOR_KEY")
AZURE_TRANSLATOR_REGION = os.environ.get("AZURE_TRANSLATOR_REGION")
AZURE_TRANSLATOR_ENDPOINT = os.environ.get("AZURE_TRANSLATOR_ENDPOINT", "").rstrip("/")
INTERNAL_API_SECRET = os.environ.get("INTERNAL_API_SECRET")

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

        fields = {"status": "done", "transcript": transcript}
        try:
            fields["pdf_storage_path"] = generate_pdf(job, transcript)
        except Exception as e:
            print(f"PDF generation failed for job {job['id']}: {e}")
            # PDF generation is a bonus deliverable, not the core result — a
            # failure here shouldn't throw away a successful transcription.
            # pdf_storage_path just stays unset; it can be retried later.
            pass

        update_job(job["id"], fields)
        job.update(fields)
    elif gladia_status == "error":
        error_message = str(gladia_job.get("error", "Gladia transcription failed"))
        update_job(job["id"], {"status": "error", "error_message": error_message})
        job["status"] = "error"
        job["error_message"] = error_message
    # queued / processing: leave the job as "transcribing", nothing to update yet

    return job


def generate_pdf(job, transcript):
    resp = requests.post(
        "https://lets-transcribe.vercel.app/api/generate-pdf",
        headers={
            "X-Internal-Secret": INTERNAL_API_SECRET,
            "Content-Type": "application/json",
        },
        json={
            "job_id": job["id"],
            "user_id": job["user_id"],
            "language": job["language"],
            "video_title": job.get("video_title"),
            "sentences": transcript,
        },
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"PDF generation failed ({resp.status_code}): {resp.text}")
    return resp.json()["pdf_storage_path"]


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


_KATAKANA_MAP = {
    "ア": "a", "イ": "i", "ウ": "u", "エ": "e", "オ": "o",
    "カ": "ka", "キ": "ki", "ク": "ku", "ケ": "ke", "コ": "ko",
    "ガ": "ga", "ギ": "gi", "グ": "gu", "ゲ": "ge", "ゴ": "go",
    "サ": "sa", "シ": "shi", "ス": "su", "セ": "se", "ソ": "so",
    "ザ": "za", "ジ": "ji", "ズ": "zu", "ゼ": "ze", "ゾ": "zo",
    "タ": "ta", "チ": "chi", "ツ": "tsu", "テ": "te", "ト": "to",
    "ダ": "da", "ヂ": "ji", "ヅ": "zu", "デ": "de", "ド": "do",
    "ナ": "na", "ニ": "ni", "ヌ": "nu", "ネ": "ne", "ノ": "no",
    "ハ": "ha", "ヒ": "hi", "フ": "fu", "ヘ": "he", "ホ": "ho",
    "バ": "ba", "ビ": "bi", "ブ": "bu", "ベ": "be", "ボ": "bo",
    "パ": "pa", "ピ": "pi", "プ": "pu", "ペ": "pe", "ポ": "po",
    "マ": "ma", "ミ": "mi", "ム": "mu", "メ": "me", "モ": "mo",
    "ヤ": "ya", "ユ": "yu", "ヨ": "yo",
    "ラ": "ra", "リ": "ri", "ル": "ru", "レ": "re", "ロ": "ro",
    "ワ": "wa", "ヲ": "o", "ン": "n", "ヴ": "vu",
    "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o",
}

_YOUON_MAP = {
    "キャ": "kya", "キュ": "kyu", "キョ": "kyo",
    "ギャ": "gya", "ギュ": "gyu", "ギョ": "gyo",
    "シャ": "sha", "シュ": "shu", "ショ": "sho",
    "ジャ": "ja", "ジュ": "ju", "ジョ": "jo",
    "チャ": "cha", "チュ": "chu", "チョ": "cho",
    "ヂャ": "ja", "ヂュ": "ju", "ヂョ": "jo",
    "ニャ": "nya", "ニュ": "nyu", "ニョ": "nyo",
    "ヒャ": "hya", "ヒュ": "hyu", "ヒョ": "hyo",
    "ビャ": "bya", "ビュ": "byu", "ビョ": "byo",
    "ピャ": "pya", "ピュ": "pyu", "ピョ": "pyo",
    "ミャ": "mya", "ミュ": "myu", "ミョ": "myo",
    "リャ": "rya", "リュ": "ryu", "リョ": "ryo",
    "ファ": "fa", "フィ": "fi", "フェ": "fe", "フォ": "fo",
    "ティ": "ti", "トゥ": "tu", "ディ": "di", "ドゥ": "du",
    "ウィ": "wi", "ウェ": "we", "ウォ": "wo",
    "ジェ": "je", "チェ": "che", "シェ": "she",
    "ツァ": "tsa", "ツィ": "tsi", "ツェ": "tse", "ツォ": "tso",
    "ヴァ": "va", "ヴィ": "vi", "ヴェ": "ve", "ヴォ": "vo",
    "イェ": "ye",
}

_VOWEL_MACRON = {"a": "ā", "i": "ī", "u": "ū", "e": "ē", "o": "ō"}


_BOUNDARY = "\x00"


def _katakana_to_hepburn(kana):
    result = []
    i = 0
    n = len(kana)
    suppress_next_boundary = False
    while i < n:
        ch = kana[i]

        if ch == _BOUNDARY:
            if not suppress_next_boundary:
                result.append(" ")
            suppress_next_boundary = False
            i += 1
            continue

        if ch == "ー":
            if result and result[-1] and result[-1][-1] in _VOWEL_MACRON:
                result[-1] = result[-1][:-1] + _VOWEL_MACRON[result[-1][-1]]
            i += 1
            continue

        if ch == "ッ":
            i += 1
            j = i
            crossed_boundary = False
            while j < n and kana[j] == _BOUNDARY:
                j += 1
                crossed_boundary = True
            next_romaji = None
            if j + 1 < n and kana[j:j + 2] in _YOUON_MAP:
                next_romaji = _YOUON_MAP[kana[j:j + 2]]
            elif j < n and kana[j] in _KATAKANA_MAP:
                next_romaji = _KATAKANA_MAP[kana[j]]
            if next_romaji and next_romaji[0] not in "aiueo":
                result.append(next_romaji[0])
                suppress_next_boundary = crossed_boundary
            continue

        if i + 1 < n and kana[i:i + 2] in _YOUON_MAP:
            result.append(_YOUON_MAP[kana[i:i + 2]])
            i += 2
            continue

        if ch in _KATAKANA_MAP:
            result.append(_KATAKANA_MAP[ch])
            i += 1
            continue

        result.append(ch)
        i += 1

    return "".join(result)


_PUNCTUATION = set("、。！？「」『』・…—―,.!?\"'()[]{}")


def _is_content_token(surface):
    stripped = surface.strip()
    if not stripped:
        return False
    return not all(c in _PUNCTUATION for c in stripped)


# は and へ are the two well-known fixed exceptions in Japanese orthography
# where a grammatical particle is written with one character but pronounced
# differently ("wa"/"e") than that character normally is ("ha"/"he").
_PARTICLE_READING_OVERRIDES = {
    ("は", "係助詞"): "ワ",
    ("へ", "格助詞"): "エ",
}


def _reading_for(morpheme):
    pos = morpheme.part_of_speech()
    override = _PARTICLE_READING_OVERRIDES.get((morpheme.surface(), pos[1]))
    return override if override else morpheme.reading_form()


# Gladia puts a space between "1" and "時", but a number directly touching a
# counter word needs to be read as one unit (e.g. "1時" -> "ichi-ji", not
# "1" + "toki") for Sudachi to pick the right reading. Join just these
# specific number+counter gaps rather than stripping all spaces, since
# spaces elsewhere in Gladia's output help other tokenization decisions
# (e.g. removing them entirely broke "この間" -> "kono aida").
_COUNTER_WORDS = "時分秒月日年回人個歳円階冊台匹杯"
_NUMBER_COUNTER_GAP = re.compile(rf"(\d)\s+([{_COUNTER_WORDS}])")


def romanize(text, language):
    if language != "ja":
        return None
    text = _NUMBER_COUNTER_GAP.sub(r"\1\2", text)
    morphemes = _sudachi_tokenizer_obj.tokenize(text, _sudachi_mode)
    readings = [_reading_for(m) for m in morphemes if _is_content_token(m.surface())]
    combined_kana = _BOUNDARY.join(readings)
    return _katakana_to_hepburn(combined_kana).strip()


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
