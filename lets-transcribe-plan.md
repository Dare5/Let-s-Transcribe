# Let's Transcribe — Final Build Plan (v4)

## Purpose

A personal web app for language learning. Paste a YouTube link or upload a video in Chinese, Japanese, or Korean, and get a sentence-by-sentence transcript with romanization and English translation directly beneath each line — plus a downloadable PDF.

Primary user: the builder, actively learning Chinese, Japanese, and Korean. Secondary purpose: a live, working project to show recruiters, alongside a public GitHub repo.

Not monetized. No ads, no paid tier, no Stripe. **No paid infrastructure** — the whole stack runs on free tiers only, on the Vercel Hobby plan.

## Scope: languages

**v1 build: Chinese, Japanese, Korean only.** Thai, Russian, Tagalog are deferred — the architecture supports them later without redesign.

## What changed in v4 (and why)

| Area | v3 | v4 | Why |
|---|---|---|---|
| PDF generation | WeasyPrint (Python, HTML/CSS/Jinja2) | **pdfkit (Node.js)** | WeasyPrint needs native system libraries (Pango, Cairo, GDK-PixBuf) that Vercel's Python runtime doesn't provide and can't `apt-get` into. pdfkit is pure JavaScript, no native dependencies, and its flowing-text API (`doc.text()` auto-wrap, check `doc.y` against page height) fits this project's repeated fixed-block-per-sentence layout well. Trade-off: layout is placed programmatically instead of via HTML/CSS template — a manageable amount of code for this structure. |
| Runtime split | Single Python backend | **Mixed runtime**: Python function for extraction, Node function for PDF | Lets each piece use the tool best suited to it — yt-dlp (Python, actively maintained against YouTube's frequent changes) for extraction, pdfkit (Node) for PDF — rather than forcing one language to do both. JS-native YouTube extraction libraries (ytdl-core and forks) have a real history of going stale when YouTube changes something; yt-dlp is the more reliable choice specifically for that reason. Vercel supports multiple functions with different runtimes in one project, so this costs nothing architecturally. |
| Audio extraction | Not fully specified | **Audio-only extraction** (`yt-dlp -f bestaudio`) + `static-ffmpeg` | Vercel Hobby plan hard-caps function duration at 60 seconds (configurable up to that ceiling, no higher without a paid plan). Pulling audio-only (~60-100MB for a 2-hour video) instead of full video (several GB) is likely the difference between fitting in that window and not. `static-ffmpeg` bundles a working ffmpeg binary, avoiding the "no system installs on Vercel" problem the same way it does on Lambda. |
| Job flow | Single function per job step, loosely specified | **Explicitly split**: one function extracts audio + kicks off Gladia's async job + returns immediately; a separate polling function checks status later | Chaining "extract audio" and "wait for full Gladia transcription" into one function call risks blowing the 60-second ceiling even with fast audio-only extraction, since Gladia's own processing time stacks on top. Splitting keeps every individual function call short. |
| Fonts | Noto Sans (unified CJK) | **Per-language Noto Sans files** (Noto Sans SC/TC, Noto Sans JP, Noto Sans KR) | The unified Noto Sans CJK font is large; using only the fonts actually needed per language keeps function deployment size down. |

## Proposed tech stack

**Frontend**
- Next.js on Vercel
- Google sign-in via Supabase Auth

**Backend — mixed runtime, all on Vercel serverless functions**
- **Python function(s)**: video/caption fast-path check, audio extraction (`imageio-ffmpeg`), calls to Gladia (kick-off + poll) and Azure Translator, romanization
- **Node function**: PDF generation via `pdfkit`
- No VM, no Caddy, no domain purchase, no self-managed server, no Redis/worker — job coordination happens via a kick-off-then-poll pattern between short-lived functions and Supabase (storing job state/status)

**Job coordination pattern**
1. Frontend calls a "start job" function → it does the caption check, or extracts audio-only and kicks off Gladia's async job, writes job status to Supabase, and returns immediately (well within the 60s limit).
2. Frontend polls a lightweight "check status" function every few seconds.
3. Once Gladia's result is ready, a follow-up step calls Azure Translator, romanizes, and triggers the Node PDF function.
4. Frontend polls until the job status is "done," then shows the transcript and a PDF download link.

**ASR (speech-to-text)**
- **Gladia API, async endpoint only** (no live/streaming)
- YouTube caption fast-path checked first (`youtube-transcript-api`/`yt-dlp`) — skips Gladia entirely when usable captions already exist

**Translation**
- **Azure AI Translator** (F0 free tier, 2,000,000 characters/month, recurring) — switched from Google Cloud Translation after hitting an unresolved Google-side billing signup bug (see "Outcome of Step 4" below)

**Romanization**
- `pypinyin` (Chinese) — planned for Phase 2, not yet verified
- `SudachiPy` + a hand-written katakana→Hepburn converter (Japanese) — verified working; see "Outcome of Step 4" below for why this replaced the originally-planned `pykakasi`/`cutlet`
- `korean-romanizer` (Korean) — planned for Phase 2, not yet verified

**PDF generation**
- `pdfkit` (Node.js) — flowing-text layout, manual pagination via `doc.y` checks
- Per-language Noto Sans TTF/OTF files, embedded with subsetting, rather than the unified Noto Sans CJK

**Data**
- Supabase (Postgres + Storage) free tier — also used to pass Gladia a hosted audio URL (extract → upload to Supabase Storage → hand Gladia the URL) rather than raw bytes, and to store job status for the polling pattern

**Security**
- Supabase Row-Level Security
- Custom input validation (URL allowlisting, SSRF checks, magic-byte file validation)

**Repo**
- Public GitHub, MIT license, `.env` + `.env.example`

## Pipeline

1. Caption fast-path check — if usable captions exist, skip ASR entirely and go straight to translation.
2. If no captions: extract audio-only (`yt-dlp -f bestaudio` + `static-ffmpeg`), upload to Supabase Storage, kick off Gladia's async job with that URL, return immediately.
3. Poll Gladia until the transcript is ready.
4. Send resulting text to Azure Translator.
5. Romanize (Chinese/Japanese/Korean, per-language library).
6. Assemble sentence-by-sentence layout and generate the PDF via the Node `pdfkit` function.
7. Frontend polls for job completion; full transcript + PDF appear once ready.

**Layout per sentence** (unchanged):
> [Original sentence, native script]
> [Romanization — toggleable]
> [English translation]
> [Timestamp — YouTube-sourced only]

## Known risks / pre-build spikes

Both of these should be proven out in isolation (30-60 min each) before building the full pipeline around them:

1. **Audio-only extraction timing.** Confirm `yt-dlp -f bestaudio` + `static-ffmpeg` can extract audio from a near-2-hour video and upload it to Supabase Storage within Vercel Hobby's 60-second function ceiling. This is the one number that needs an actual test, not just an estimate.
2. **pdfkit CJK rendering.** Confirm per-language Noto Sans fonts embed and render correctly (no missing glyphs, correct line wrapping for CJK scripts) inside a Node serverless function on Vercel, including a quick check of the resulting deployment/function size.

If either spike fails, the fallback is the same for both: revisit whether that one piece needs to move to a VM (which reopens the domain/Caddy question) — not necessarily the whole architecture.

### Outcome of Spike 1 (actually run)

YouTube-link extraction via `yt-dlp` turned out to be blocked by YouTube's anti-bot measures in ways that couldn't be resolved within spike scope: tried Android client emulation, then cookie-based auth from a dedicated throwaway Google account (to bound account-ban risk), then multiple PO-token-exempt player clients verified against yt-dlp's own current documentation — each attempt got past the previous error only to hit a new one, ending at "none of these clients return any usable format for this video." Setting up the actual durable fix (a PO-token provider plugin) would require a persistent companion server, which conflicts with this project's no-VM/no-persistent-server constraint. **Decision: defer YouTube-link ingestion** (not deleted — revisit later if there's appetite for the PO-token-provider infrastructure).

The `yt-dlp`-based spike code and dependency were removed entirely (not just left unused) after discovering Vercel bundles a project's *entire* `requirements.txt` into *every* Python function with no per-function scoping — so an unused heavy dependency in one file bloats every function's deployment, including unrelated ones (this is what caused the Step 4 `unidic-lite`/cutlet build failure below). If YouTube-link ingestion is revisited, it should be built as its own separate [Vercel Service](https://vercel.com/docs/services) (its own root directory + its own `requirements.txt`), not added back into the shared one — that's the actual structural fix for dependency isolation, not just a one-off cleanup.

The spike was re-scoped to the other input method the plan already included: direct video upload. That path needed `ffmpeg` for real (to strip audio out of a combined video file) — used `imageio-ffmpeg` instead of `static-ffmpeg`, since it bundles its binary inside the installed package rather than downloading one at runtime, avoiding a filesystem-write risk. This path also surfaced that Supabase Storage's free tier hard-caps every file at 50MB account-wide (not just a bucket setting) — which would have blocked genuinely long uploads regardless of Vercel's 60-second limit. Given the actual primary user's real usage pattern (short 10-20 minute personal clips, not full-length content), the fix was to **revise the limits** (see "Limits" section) rather than build client-side (`ffmpeg.wasm`) extraction to work around the cap — that remains a documented option if longer uploads are ever needed later.

Confirmed working end-to-end: upload → download into function → `ffmpeg` audio extraction → upload extracted audio to Storage, well within the 60-second ceiling for a real test file.

### Outcome of Spike 2 (actually run)

Confirmed working: a Node function using `pdfkit` correctly renders Chinese, Japanese, and Korean text with embedded per-language Noto Sans CJK fonts (~16MB each, ~49MB total for all three) — no missing glyphs, correct line-wrapping for longer sentences. Deployment succeeded without hitting Vercel's size limits.

Two real bugs surfaced and fixed along the way, worth remembering for the actual PDF-generation build:
1. **Vercel doesn't auto-detect font files as function dependencies.** Both our own embedded fonts and `pdfkit`'s own built-in standard fonts (Helvetica etc., which it loads dynamically rather than via a traceable `require()`) needed to be explicitly declared via `vercel.json`'s `functions.<file>.includeFiles`, or the deployed function crashes with `Cannot find module`.
2. **`pdfkit`'s built-in standard fonts (Helvetica/Times/Courier) can't render Pinyin/Hepburn romanization correctly** — they use a legacy 8-bit encoding that doesn't cover the accented "macron" vowels (ī, ā, ō, etc.) those romanization systems need, silently producing garbled text instead of an error. Fix: render romanization text using the same embedded Noto font as the original-script line (which has full Unicode coverage), not a built-in standard font — costs the italic styling `Helvetica-Oblique` gave for free, gained upright text instead, a fine trade for correctness.

## Free-tier budgeting

- **Gladia**: 10 hours of audio/video per month, resets monthly, never rolls over. A 1-hour video consumes ~10% of the monthly quota. Caption fast-path videos don't touch this quota at all.
- **Azure Translator (F0 tier)**: 2,000,000 characters/month free, resets monthly, never expires (confirmed against Azure's own pricing page, not just secondary sources). A 10-minute video's transcript is roughly 10,000-15,000 characters; a 1-hour video is roughly 60,000-90,000 characters. Overage beyond the free tier would need a paid Azure tier if ever exceeded — with a 20-minute upload cap, this is very unlikely to happen in practice.
- **Vercel Hobby**: function duration capped at 60 seconds max (10s default, configurable up to 60s) — this is the hard constraint driving the audio-only extraction and kickoff/poll split above. No paid tier is in scope for this project.
- Caption fast-path reduces Gladia usage significantly but does **not** reduce Azure Translator usage — captions still need translating.
- Practical note: send clean, unformatted text to the Translate API (translate first, format afterward) — character-based pricing counts everything including markup.

## Auth

Google sign-in only — gates job submission, scopes Library per user.

## Limits

**Revised during Phase 1 Step 2** (superseding the original 2-hour cap below): direct video upload is capped at **20 minutes and 45MB**, matching real personal usage (short clips, not full-length content) and Supabase Storage's free-tier 50MB hard ceiling per file (45MB leaves a safety margin below it). No daily quota.

The 45MB limit is enforced in application code (checked before upload/processing, with a clear error to the user), not via Supabase's bucket-level file size setting — simpler, and avoids depending on a dashboard setting that wasn't editable when tried.

YouTube-link ingestion is deferred (see "What changed" below) — if revisited later, it could reasonably support a longer cap (up to ~1 hour), since it doesn't hit the same Storage file-size constraint the same way, but would need its own dedicated design work given yt-dlp's fragility against YouTube's anti-bot measures.

*Original v4 text, kept for history:* 2-hour video-length cap, no daily quota.

## Data retention

Source audio deleted immediately after transcription; PDFs kept indefinitely; Library page per user.

## Security

- Supabase Row-Level Security
- Custom input validation (URL allowlisting, SSRF checks, magic-byte file validation)
- (Later) rate limiting, signed URLs

## Repo

Public GitHub, MIT license, secrets in `.env` / `.env.example`.

## Build order (no timeline)

### Phase 1 — Core build, one language

1. Set up the Vercel project (with both Python and Node functions configured) and the Supabase project (Google auth + schema for users/jobs/library). No VM, no domain purchase.
2. Run the two pre-build spikes above (audio extraction timing, pdfkit CJK rendering) before writing the full pipeline.
3. Build the caption fast-path + audio-only extraction + Gladia kickoff (Python function), plus the polling function and Supabase job-status tracking.
4. Build the translation call and romanization for the chosen language. **Done** — see "Outcome of Step 4" below.
5. Build the PDF generation Node function (`pdfkit`, per-language Noto Sans font, pagination). **Done** — wired to run automatically once translation/romanization completes, verified against a real job's data end-to-end.
6. Next.js frontend: Google sign-in, submit/status(polling)/download flow, a basic (unstyled) Library list.
7. Security essentials (URL allowlisting/SSRF checks, file-type/size validation, RLS enabled), deploy, smoke test.

**Deferred out of Phase 1** (not launch-blocking): two-account RLS test harness, Library page styling, timestamps.

### Outcome of Step 4 (translation + romanization)

**Translation**: Google Cloud Translation was abandoned before any code was written against it — signup hit an unresolved, actively-reported Google-side billing bug (error `OR_BACR2_44`, tried with two different cards, no fix found). Considered and rejected DeepL (its free API tier was retired mid-2026, replaced with a one-time 1M-character allowance rather than a recurring monthly one — not a fit for ongoing free use) and MyMemory (works with no signup at all, but is a translation-memory lookup rather than a pure NMT model, so quality is inconsistent for novel sentences). Settled on **Azure AI Translator**'s F0 free tier — confirmed directly against Azure's own pricing page that its 2M characters/month is a true recurring allowance, not a rate limit (a secondary source had conflated it with a same-numbered *hourly* rate-limit figure from Azure's docs — worth remembering these are two different things if revisiting this). Works correctly, verified against real translated output.

**Romanization** (Japanese) went through three different libraries before landing on something that worked, each failing for a different reason:
1. `pykakasi` — deployed fine, but converts kanji character-by-character with no grammar awareness, producing wrong readings depending on context (e.g. 間 → "kan" instead of "aida" in "この間"; the topic particle は → "ha" instead of "wa").
2. `cutlet` — better accuracy in principle (real morphological analysis), but its required dictionary `unidic-lite` extracts to 249MB uncompressed, alone exceeding Vercel's 225MB function limit. Swapping to the smaller `ipadic` dictionary failed differently: `cutlet` is hard-coded to a fast tagger that can only parse `unidic`'s dictionary format, so `ipadic` crashed at runtime with "Unknown dictionary format." `cutlet` was a dead end regardless of dictionary choice.
3. **`SudachiPy` (for grammar-aware tokenization) + a hand-written katakana→Hepburn converter** — the combination that actually works. `SudachiPy`'s own dictionary is small and properly packaged (no size issues). The original plan to pair it with `romkan` for the actual romaji conversion failed too — `romkan` depends on Python's `imp` module, removed entirely in Python 3.12 (Vercel's runtime), and hasn't been updated since roughly Python 3.3. Writing that conversion by hand removed the dependency risk for a piece of the problem that doesn't actually need a smart library (unlike kanji reading disambiguation, katakana→romaji is a small, fixed, well-documented rule set).

Additional real bugs found and fixed once the above was working end-to-end, all still relevant if extending romanization to Chinese/Korean:
- Gladia's transcript has spaces between words (unlike real Japanese) and punctuation marks; `SudachiPy` tokenizes those too, and returned a placeholder reading ("kigou," meaning "symbol") for them — fixed by skipping non-word tokens before converting.
- The doubling consonant (っ/sokuon) didn't carry across when a word got split into two separate tokens (common in verb conjugations, e.g. 鳴って → "natte") — fixed by tracking morpheme boundaries through one continuous conversion pass instead of converting each token in isolation.
- は and へ are fixed exceptions in Japanese orthography — pronounced "wa"/"e" specifically when used as grammatical particles, not their normal "ha"/"he". `SudachiPy` correctly tags this grammatically but doesn't adjust the reading field for it — fixed with a small manual override for these two known cases.
- A number directly touching a counter word (e.g. "1時" = "1 o'clock") needs to be read as one unit for the right pronunciation ("ichi-ji," not "ichi" + "toki" as if 時 stood alone) — but Gladia's space between them broke this recognition. Fixed narrowly (joining just number+counter gaps via regex before tokenizing), since blanket-stripping all spaces fixed this but broke other cases that were already working correctly (e.g. "kono aida").

### Phase 2 — Language expansion

8. Add Chinese: point Azure Translator at the Chinese language code, swap in `pypinyin` and the Noto Sans SC/TC font, test ASR/translation quality on real videos. Given how much real debugging Japanese's romanization needed (three different libraries tried before landing on one that worked — see "Outcome of Step 4"), don't assume `pypinyin` will work smoothly untested; budget real verification time for it too.
9. Add Korean: same pattern, swap in `korean-romanizer` and Noto Sans KR.

### Phase 3 — Hardening & polish

10. Add timestamps for YouTube-sourced jobs.
11. RLS testing with two accounts, Library page styling pass, publish the repository publicly (MIT license, clean README, `.env.example`).
12. (Optional, future) Revisit live transcript streaming — would require moving the backend (or just the streaming piece) to a VM + domain + Caddy, once/if that cost is worth taking on.

## Verification

- End-to-end manual test: one YouTube video with existing captions (fast path) and one without (Gladia path), across all three languages, confirming correct script rendering, romanization accuracy, translation quality, and (for YouTube) timestamps.
- Confirm audio-only extraction + upload for a near-2-hour video completes within the 60-second function ceiling.
- Confirm the kickoff/poll job pattern correctly handles a long video without any individual function call timing out.
- Confirm Gladia's free 10-hour monthly quota and Azure Translator's free 2M character monthly quota are both being tracked/logged.
- Confirm Supabase keep-alive prevents project pausing.
- Confirm RLS policies actually block cross-user data access (test with two accounts).
- Confirm input validation rejects a non-YouTube URL, an internal/private IP URL, and a renamed non-video file upload.
- Confirm pdfkit-generated PDFs render CJK text correctly (no missing glyphs, correct wrapping) across all three languages.
