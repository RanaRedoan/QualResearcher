"""Exports besides Word: an Excel workbook, a plain text file for NVivo / ATLAS.ti, and subtitles (.srt).

All take a finished job (with the clean verbatim text swapped in already when that version is
wanted) and return bytes.
"""
import io
import re

from .pipeline import format_timestamp
from .report import BANGLA_FONT, _detail_rows, merged_turns, speaker_codes


def speaker_stats(segments):
    """[(speaker, words, share %)] for everyone who spoke, most words first."""
    words = {}
    for s in segments:
        if s.get("gap"):
            continue
        words[s["speaker"]] = words.get(s["speaker"], 0) + len((s.get("bn") or "").split())
    total = sum(words.values()) or 1
    rows = [(name, n, round(100 * n / total)) for name, n in words.items()]
    return sorted(rows, key=lambda r: -r[1])


def _end_times(segments, duration):
    """Each segment ends where the next one starts (the last one at the end of the recording)."""
    ends = []
    for i, s in enumerate(segments):
        nxt = segments[i + 1]["start"] if i + 1 < len(segments) else max(duration, s["start"] + 5)
        ends.append(s.get("end") if s.get("gap") else max(nxt, s["start"] + 1))
    return ends


# ---------------------------------------------------------------- Excel
def build_xlsx(job) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Transcript"
    english = job.has_english
    head = ["#", "Start", "End", "Speaker", "Turn", "Bangla"] + (["English"] if english else []) + ["Hard to hear"]
    ws.append(head)
    segs = [s for s in job.segments if s.get("gap") or s.get("bn")]
    ends = _end_times(segs, job.duration_seconds)
    codes, counts = speaker_codes(segs), {}
    for n, (s, end) in enumerate(zip(segs, ends), start=1):
        if s.get("gap"):
            row = [n, format_timestamp(s["start"]), format_timestamp(end), "", "",
                   "[not transcribed by the AI — type it from the audio]"] + ([""] if english else []) + ["gap"]
        else:
            code = codes.get(s["speaker"], "S")
            counts[code] = counts.get(code, 0) + 1
            row = [n, format_timestamp(s["start"]), format_timestamp(end), s["speaker"], f"{code}-{counts[code]:02d}",
                   s["bn"]] + ([s.get("en", "")] if english else []) + ["yes" if s.get("uncertain") else ""]
        ws.append(row)

    green = PatternFill("solid", fgColor="1D6B43")
    zebra = PatternFill("solid", fgColor="F6F9F7")
    yellow = PatternFill("solid", fgColor="FFF09A")
    thin = Side(style="thin", color="DFE5E1")
    widths = {"#": 6, "Start": 10, "End": 10, "Speaker": 16, "Turn": 8, "Bangla": 70, "English": 60, "Hard to hear": 12}
    for i, name in enumerate(head, start=1):
        ws.column_dimensions[get_column_letter(i)].width = widths[name]
        cell = ws.cell(row=1, column=i)
        cell.font = Font(name="Inter", bold=True, color="FFFFFF")
        cell.fill = green
        cell.alignment = Alignment(vertical="center")
    bn_col = head.index("Bangla") + 1
    for r in range(2, ws.max_row + 1):
        flagged = ws.cell(row=r, column=len(head)).value in ("yes", "gap")
        for c in range(1, len(head) + 1):
            cell = ws.cell(row=r, column=c)
            cell.alignment = Alignment(vertical="top", wrap_text=c >= bn_col)
            cell.font = Font(name=BANGLA_FONT if c == bn_col else "Inter")
            cell.border = Border(bottom=thin)
            if flagged and c >= bn_col and c < len(head):
                cell.fill = yellow
            elif r % 2 == 1:
                cell.fill = zebra
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    info = wb.create_sheet("Details")
    info.append(["Title", job.title])
    for label, value in _detail_rows(job, ""):
        info.append([label, value])
    info.append([])
    info.append(["Speaker", "Words", "Share of words (%)"])
    head_row = info.max_row
    for row in speaker_stats(job.segments):
        info.append(list(row))
    info.column_dimensions["A"].width = 22
    info.column_dimensions["B"].width = 60
    info.column_dimensions["C"].width = 20
    for row in info.iter_rows():
        for c in row:
            c.font = Font(name="Inter", bold=c.row == head_row or c.column == 1)
            c.alignment = Alignment(vertical="top", wrap_text=True)

    summary = job.summary or {}
    if summary.get("state") == "done":
        sm = wb.create_sheet("Summary")
        sm.append(["AI summary: check it against the transcript before you use it."])
        sm.append([])
        sm.append(["Summary"])
        for p in summary.get("points", []):
            sm.append(["• " + p])
        sm.append([])
        sm.append(["Main themes"])
        sm.append([", ".join(summary.get("themes", []))])
        sm.append([])
        sm.append(["Key quotes", "Speaker", "Time"])
        for q in summary.get("quotes", []):
            sm.append([q["text"], q["speaker"], format_timestamp(q["start"])])
        sm.column_dimensions["A"].width = 100
        sm.column_dimensions["B"].width = 18
        for row in sm.iter_rows():
            for c in row:
                bold = c.column == 1 and c.value in ("Summary", "Main themes", "Key quotes")
                c.font = Font(name=BANGLA_FONT, bold=bold, italic=c.row == 1, color="9B2C22" if c.row == 1 else None)
                c.alignment = Alignment(vertical="top", wrap_text=True)

    buf = io.BytesIO()
    wb.properties.title = job.title
    wb.properties.creator = ""
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- NVivo / ATLAS.ti
def build_qda_text(job) -> bytes:
    """Plain text that NVivo and ATLAS.ti import as a document: one paragraph per speaker turn,
    each starting "Speaker: " so turns can be auto-coded by speaker."""
    lines = [job.title, f"{job.get_interview_type_display()} · {job.duration_display}", ""]
    for t in merged_turns(job.segments, "bn"):
        if t.get("gap"):
            lines.append(f"[{format_timestamp(t['start'])}–{format_timestamp(t['end'])}: not transcribed by the AI]")
        else:
            lines.append(f"{t['speaker']}: {t['text']}")
        lines.append("")
    if job.has_english:
        lines += ["", "English translation", ""]
        for t in merged_turns(job.segments, "en"):
            if not t.get("gap"):
                lines += [f"{t['speaker']}: {t['text']}", ""]
    return ("\ufeff" + "\r\n".join(lines).rstrip() + "\r\n").encode("utf-8")


# ---------------------------------------------------------------- subtitles
_SENTENCE_END = re.compile(r"(?<=[।?!.])\s+")


def _pieces(text, limit=84):
    """Cut text into subtitle-sized pieces, at sentence ends where possible, else between words."""
    out = []
    for sentence in _SENTENCE_END.split(text.strip()):
        line = ""
        for word in sentence.split():
            if line and len(line) + 1 + len(word) > limit:
                out.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        if line:
            out.append(line)
    return out


def _srt_time(seconds):
    ms = int(round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build_srt(job, key="bn") -> bytes:
    """Subtitles: each segment's text spread over its time, in pieces of at most two short lines."""
    segs = [s for s in job.segments if not s.get("gap") and (s.get(key) or "").strip()]
    ends = _end_times(segs, job.duration_seconds)
    cues = []
    for s, end in zip(segs, ends):
        end = min(end, s["start"] + max(6.0, 0.09 * len(s[key])))  # don't keep text up through a long pause
        pieces = _pieces(s[key])
        total = sum(len(p) for p in pieces) or 1
        t = s["start"]
        for p in pieces:
            d = (end - s["start"]) * len(p) / total
            cues.append((t, t + d, p))
            t += d
    blocks = [f"{n}\r\n{_srt_time(a)} --> {_srt_time(max(b, a + 0.5))}\r\n{text}\r\n"
              for n, (a, b, text) in enumerate(cues, start=1)]
    return ("\r\n".join(blocks)).encode("utf-8")

