"""Turn one uploaded recording into timestamped Bangla + English segments.

Steps: cut audio into ~10-minute pieces at pauses → transcribe each piece
(with the end of the previous piece as context) → shift timestamps to the
full-recording clock → translate the Bangla text in batches.
"""
import logging
import re
import shutil
import tempfile
from pathlib import Path

from django.conf import settings

from . import audio, gemini

log = logging.getLogger(__name__)

_TS_RE = re.compile(r"^\s*(?:(\d+):)?(\d{1,3}):(\d{1,2}(?:\.\d+)?)\s*$")


def parse_timestamp(value) -> float:
    """'MM:SS', 'HH:MM:SS' or a number of seconds → seconds (0.0 if unreadable)."""
    if isinstance(value, (int, float)):
        return float(value)
    value = str(value or "").strip().strip("[]")
    m = _TS_RE.match(value)
    if m:
        h, mnt, s = m.groups()
        return int(h or 0) * 3600 + int(mnt) * 60 + float(s)
    try:
        return float(value)
    except ValueError:
        return 0.0


def format_timestamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def normalise_segments(raw: list[dict], offset: float, clip_duration: float) -> list[dict]:
    """Shift clip-relative times to recording time, clamp them, keep them in order."""
    out, last = [], 0.0
    for seg in raw:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        t = parse_timestamp(seg.get("start"))
        t = min(max(t, last), clip_duration)  # never go backwards or past the clip end
        last = t
        out.append({
            "start": round(offset + t, 2),
            "speaker": (seg.get("speaker") or "Speaker").strip()[:60],
            "bn": text,
            "en": "",
            "uncertain": bool(seg.get("uncertain")) or "অস্পষ্ট" in text,
        })
    return out


def _tail_text(segments, n=4):
    return "\n".join(f'{s["speaker"]}: {s["bn"]}' for s in segments[-n:] if not s.get("gap"))


# When Google holds a part back, try again in pieces of these lengths (seconds), largest first.
# Whatever is still held back at the smallest size becomes a "gap": a marked stretch to type by hand.
REFUSAL_PIECE_SECONDS = (120, 30)
GAP_SPEAKER = "Gap"


def gap_segment(start, end, reason=""):
    return {"start": round(float(start), 2), "end": round(float(end), 2), "speaker": GAP_SPEAKER, "bn": "", "en": "",
            "uncertain": False, "gap": True, "reason": reason[:200]}


def merge_gaps(segments):
    """Join gaps that touch, so 10:00–10:30 + 10:30–11:00 shows as one 10:00–11:00."""
    out = []
    for seg in segments:
        if seg.get("gap") and out and out[-1].get("gap") and seg["start"] - out[-1]["end"] < 1.5:
            out[-1] = dict(out[-1], end=seg["end"])
        else:
            out.append(seg)
    return out


def _split_after_refusal(job, chunk, chunk_no, chunk_total, previous, on_live, reason):
    """Try a held-back part again in smaller pieces; return segments (with gaps where it still fails)."""
    for size in REFUSAL_PIECE_SECONDS:
        if chunk.duration <= size * 1.1:
            continue
        workdir = chunk.path.parent / f"refused_{chunk_no}_{int(chunk.offset)}_{size}"
        pieces = audio.make_chunks(chunk.path, workdir, chunk_seconds=size, duration=chunk.duration)
        if len(pieces) < 2:
            continue
        log.info("Part %s (%.0fs at %.0fs) was held back; trying %s pieces of ~%ss",
                 chunk_no, chunk.duration, chunk.offset, len(pieces), size)
        result = []
        for piece in pieces:
            piece.offset += chunk.offset
            done_before = list(result)
            live = (lambda segs, before=done_before: on_live(before + segs)) if on_live else None
            result += transcribe_chunk(job, piece, chunk_no, chunk_total, previous + result, on_live=live)
        return merge_gaps(result)
    log.warning("Part %s: %.0fs at %.0fs still held back; marking it to be typed by hand",
                chunk_no, chunk.duration, chunk.offset)
    return [gap_segment(chunk.offset, chunk.offset + chunk.duration, reason)]


def transcribe_chunk(job, chunk, chunk_no, chunk_total, previous, depth=0, on_live=None):
    """Transcribe one chunk; if the model's answer gets cut off, split the chunk in two and retry.

    on_live(segments) receives this chunk's segments (recording-time stamps) while they stream in.
    """
    prompt = gemini.transcription_prompt(
        interview_type=job.interview_type,
        context_notes=job.context_notes,
        expected_speakers=job.expected_speakers,
        chunk_no=chunk_no,
        chunk_total=chunk_total,
        previous_tail=_tail_text(previous),
        known_speakers={s["speaker"] for s in previous},
    )
    def streamed(raw_so_far):
        if on_live:
            on_live(normalise_segments(raw_so_far, chunk.offset, chunk.duration))

    try:
        raw = gemini.transcribe_audio_clip(chunk.path.read_bytes(), prompt,
                                           on_segments=streamed if on_live else None)
    except gemini.ContentRefused as exc:
        return _split_after_refusal(job, chunk, chunk_no, chunk_total, previous, on_live, str(exc))
    except gemini.TruncatedOutput:
        if depth >= 2 or chunk.duration < 90:
            raise
        log.info("Chunk %s truncated; splitting in half", chunk_no)
        halves = audio.make_chunks(chunk.path, chunk.path.parent / f"split_{chunk_no}_{depth}",
                                   chunk_seconds=chunk.duration / 2 + 1, duration=chunk.duration)
        result = []
        for half in halves:
            half.offset += chunk.offset
            done_before = list(result)
            live = (lambda segs, before=done_before: on_live(before + segs)) if on_live else None
            result += transcribe_chunk(job, half, chunk_no, chunk_total, previous + result, depth + 1, live)
        return result
    return normalise_segments(raw, chunk.offset, chunk.duration)


HELD_BACK_EN = "[translation held back by the AI — please translate by hand]"


def _translate_batch_safely(batch):
    """translate_batch, but a held-back batch is retried one segment at a time so only the
    segments Google will not translate are left for the user."""
    try:
        return gemini.translate_batch(batch)
    except gemini.ContentRefused:
        if len(batch) == 1:
            return {batch[0]["i"]: HELD_BACK_EN}
        english = {}
        for item in batch:
            english.update(_translate_batch_safely([item]))
        return english


def translate_segments(segments, on_progress=None):
    """English for every segment; made from the clean version where there is one."""
    size = max(1, settings.TRANSLATE_BATCH_SIZE)
    source = lambda s: s.get("bn_clean") or s.get("bn") or ""  # noqa: E731
    todo = [i for i, s in enumerate(segments) if not s.get("gap") and source(s)]
    for n in range(0, len(todo), size):
        batch = [{"i": i, "speaker": segments[i]["speaker"], "bn": source(segments[i])} for i in todo[n:n + size]]
        english = _translate_batch_safely(batch)
        missing = [b["i"] for b in batch if not english.get(b["i"])]
        if missing:  # retry the missing ones once, one small batch
            english.update(_translate_batch_safely([b for b in batch if b["i"] in missing]))
        for b in batch:
            segments[b["i"]]["en"] = english.get(b["i"], "") or "[translation missing — please check]"
        if on_progress:
            on_progress(min(n + size, len(todo)), len(todo))
    return segments


# ---------------------------------------------------------------- clean verbatim
# Marks that must survive cleaning: they matter for analysis, or show what could not be heard.
KEEP_MARKS = ("[কান্না]", "[দীর্ঘ নীরবতা]", "[দীর্ঘশ্বাস]", "[অস্পষ্ট]")
_PUNCT = "।,.?!…:;—–-\"'“”‘’()"


def _words(text):
    return [w for w in (t.strip(_PUNCT) for t in (text or "").split()) if w]


def _is_subsequence(short, long):
    it = iter(long)
    return all(w in it for w in short)


def accept_clean(verbatim, clean):
    """True when `clean` only REMOVES words from `verbatim`: no new or reordered words, the marks in
    KEEP_MARKS all still there, and (for longer segments) at least half the words kept."""
    v, c = _words(verbatim), _words(clean)
    if not _is_subsequence(c, v):
        return False
    if any(verbatim.count(m) != clean.count(m) for m in KEEP_MARKS):
        return False
    if len(v) >= 8 and len(c) < len(v) / 2:
        return False
    return True


def _clean_batch_safely(batch):
    try:
        return gemini.clean_batch(batch)
    except gemini.ContentRefused:
        if len(batch) == 1:
            return {}
        out = {}
        for item in batch:
            out.update(_clean_batch_safely([item]))
        return out


def clean_segments(segments, on_progress=None):
    """Add "bn_clean" (clean verbatim) to every segment. The verbatim "bn" is never changed; a
    segment whose cleaned text fails accept_clean() keeps its verbatim text as the clean text."""
    size = max(1, settings.TRANSLATE_BATCH_SIZE)
    todo = []
    for i, s in enumerate(segments):
        if s.get("gap"):
            continue
        if s.get("manual") or not (s.get("bn") or "").strip():
            s["bn_clean"] = s.get("bn", "")
        else:
            todo.append(i)
    for n in range(0, len(todo), size):
        batch = [{"i": i, "speaker": segments[i]["speaker"], "bn": segments[i]["bn"]} for i in todo[n:n + size]]
        cleaned = _clean_batch_safely(batch)
        for b in batch:
            text = (cleaned.get(b["i"]) or "").strip()
            verbatim = segments[b["i"]]["bn"]
            segments[b["i"]]["bn_clean"] = text if b["i"] in cleaned and accept_clean(verbatim, text) else verbatim
        if on_progress:
            on_progress(min(n + size, len(todo)), len(todo))
    return segments


def _clock(seconds):
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def run(job, on_progress=lambda pct, note: None):
    """Full pipeline. Returns the list of segments.

    * Each finished part is saved on the job (job.partial), so a retry continues
      where it stopped instead of starting over.
    * While a part is being transcribed, the segments that have already streamed in
      are saved in job.live_segments, so the user can watch the text appear and can
      download whatever is done if the free tier stops half-way.
    """
    workdir = Path(tempfile.mkdtemp(prefix=f"job{job.pk}_"))
    saved = job.partial or {}
    # a job that already has finished parts keeps the part length it started with,
    # so changing CHUNK_SECONDS later never throws away work
    cut = saved.get("chunk_seconds") if saved.get("chunks") else settings.CHUNK_SECONDS
    done = saved.get("chunks", {})
    ends = saved.get("ends", {})
    total = job.duration_seconds or 1
    clean = job.style == "clean"
    span = 93 - (20 if job.translate else 0) - (8 if clean else 0)  # share of the bar used by transcription

    def save_partial():
        job.partial = {"chunk_seconds": cut, "chunks": done, "ends": ends}
        job.save(update_fields=["partial", "live_segments"])

    def report(reached, n, count):
        pct = 5 + int(span * min(reached, total) / total)
        on_progress(pct, f"Transcribing part {n} of {count} — reached {_clock(reached)} of {_clock(total)}")

    try:
        on_progress(3, "Preparing audio")
        chunks = audio.make_chunks(job.audio_path, workdir, cut, job.duration_seconds)
        segments = []
        for n, chunk in enumerate(chunks, start=1):
            key = f"{chunk.offset:.2f}"
            if key in done:
                segments += done[key]
                continue
            report(chunk.offset, n, len(chunks))

            def on_live(segs, n=n, chunk=chunk):
                old = job.live_segments or []
                # keep whichever preview reaches further (a retry starts again from the part's start)
                if old and segs and old[-1]["start"] > segs[-1]["start"] and old[0]["start"] >= chunk.offset:
                    return
                job.live_segments = segs
                job.save(update_fields=["live_segments"])
                if segs:
                    report(segs[-1]["start"], n, len(chunks))

            part = transcribe_chunk(job, chunk, n, len(chunks), segments, on_live=on_live)
            segments = merge_gaps(segments + part)
            done[key] = part
            ends[key] = round(chunk.offset + chunk.duration, 2)
            job.live_segments = []
            save_partial()
        if not segments:
            raise gemini.GeminiError("No speech was found in this recording.")
        if all(s.get("gap") for s in segments):
            raise gemini.GeminiError("Gemini would not transcribe any part of this recording. "
                                     "It needs to be transcribed by hand.")
        if clean:
            first = 5 + span
            on_progress(first, "Making the clean version")
            clean_segments(segments, on_progress=lambda d, t: on_progress(first + int(8 * d / t),
                                                                          f"Making the clean version ({d}/{t})"))
        if job.translate:
            on_progress(78, "Translating to English")
            translate_segments(
                segments,
                on_progress=lambda d, t: on_progress(78 + int(20 * d / t), f"Translating ({d}/{t})"),
            )
        return segments
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
