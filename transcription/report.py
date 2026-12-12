"""Word and plain-text exports of a finished job.

The Word file is deliberately plain: black text, one Bangla font (Hind Siliguri),
a red "check this manually" box at the very top, a small interview-details table,
then the Bangla transcript, then (if made) the English translation on a new page.
"""
import io
import re

from django.conf import settings
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_COLOR_INDEX
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .pipeline import format_timestamp

LATIN_FONT = "Calibri"
BANGLA_FONT = "Hind Siliguri"  # installed by start.bat; Word substitutes a Bangla font if missing
BLACK = RGBColor(0, 0, 0)
GREY = RGBColor(0x55, 0x55, 0x55)
BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")

DEMOGRAPHIC_FIELDS = [
    ("respondent_id", "Respondent ID"),
    ("age", "Age"),
    ("gender", "Gender"),
    ("location", "Location"),
    ("occupation", "Occupation"),
    ("education", "Education"),
    ("interview_date", "Interview date"),
    ("agenda", "Agenda / topic"),
    ("interviewer", "Interviewer"),
    ("other", "Notes"),
]

_BN_ROLES = {"Interviewer": "প্রশ্নকারী", "Respondent": "উত্তরদাতা", "Moderator": "সঞ্চালক",
             "Note-taker": "নোট গ্রহণকারী", "Participant": "অংশগ্রহণকারী", "Other": "অন্যান্য",
             "Speaker": "বক্তা", "Chair": "সভাপতি", "Teacher": "শিক্ষক", "Student": "শিক্ষার্থী",
             "Trainer": "প্রশিক্ষক", "Host": "উপস্থাপক", "Guest": "অতিথি", "Audience": "শ্রোতা"}
_ROLE_RE = re.compile(r"^(" + "|".join(map(re.escape, _BN_ROLES)) + r")\s*(\d*)$")


def bangla_label(label):
    """'Participant 3' → 'অংশগ্রহণকারী ৩'; unknown labels are kept as they are."""
    m = _ROLE_RE.match(label.strip())
    if not m:
        return label
    return (_BN_ROLES[m.group(1)] + (" " + m.group(2).translate(BN_DIGITS) if m.group(2) else "")).strip()


def merged_turns(segments, key):
    """Join back-to-back segments of the same speaker into one paragraph.

    Each turn keeps its pieces as (text, hard_to_hear) so unclear pieces can be highlighted;
    a stretch Gemini would not transcribe ("gap") is always a turn of its own."""
    turns = []
    for s in segments:
        if s.get("gap"):
            turns.append({"gap": True, "start": s["start"], "end": s.get("end", s["start"]), "speaker": "", "parts": []})
            continue
        text = (s.get(key) or "").strip()
        if not text:
            continue
        piece = (text, bool(s.get("uncertain")))
        if turns and not turns[-1].get("gap") and turns[-1]["speaker"] == s["speaker"]:
            turns[-1]["parts"].append(piece)
            turns[-1]["text"] += " " + text
        else:
            turns.append({"speaker": s["speaker"], "text": text, "start": s["start"], "parts": [piece]})
    return turns


YELLOW = WD_COLOR_INDEX.YELLOW
_UNCLEAR_RE = re.compile(r"(\[(?:অস্পষ্ট|inaudible)\])")


def gap_text(start, end, bangla):
    """The line written where Gemini would not transcribe a stretch."""
    a, b = format_timestamp(start)[3:] if start < 3600 else format_timestamp(start), \
        format_timestamp(end)[3:] if end < 3600 else format_timestamp(end)
    if bangla:
        return f"[{a.translate(BN_DIGITS)}–{b.translate(BN_DIGITS)} — এই অংশ AI লিখতে পারেনি, অডিও শুনে লিখুন]"
    return f"[{a}–{b} — not transcribed by the AI; transcribe it from the audio]"


def _add_text(p, text, size=11, unclear=False, bold=False):
    """Add text to a paragraph; unclear text (and every [অস্পষ্ট] mark) gets a yellow highlight."""
    for piece in _UNCLEAR_RE.split(text):
        if not piece:
            continue
        run = _fonts(p.add_run(piece), size, bold)
        if unclear or _UNCLEAR_RE.fullmatch(piece):
            run.font.highlight_color = YELLOW


def _add_parts(p, parts, size=11):
    for n, (text, unclear) in enumerate(parts):
        if n:
            _fonts(p.add_run(" "), size)
        _add_text(p, text, size, unclear)


# ---------------------------------------------------------------- low-level helpers
def _fonts(run, size=11, bold=False, color=BLACK):
    run.font.name = LATIN_FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    rpr = run._element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    fonts.set(qn("w:ascii"), LATIN_FONT)
    fonts.set(qn("w:hAnsi"), LATIN_FONT)
    fonts.set(qn("w:cs"), BANGLA_FONT)
    fonts.set(qn("w:eastAsia"), BANGLA_FONT)
    for tag, val in (("w:szCs", str(int(size * 2))), ):
        el = OxmlElement(tag)
        el.set(qn("w:val"), val)
        rpr.append(el)
    if bold:
        rpr.append(OxmlElement("w:bCs"))
    lang = OxmlElement("w:lang")
    lang.set(qn("w:val"), "en-US")
    lang.set(qn("w:bidi"), "bn-BD")
    rpr.append(lang)
    return run


def _para(doc, text="", size=11, bold=False, color=BLACK, align=None, after=6, line=1.15, keep_next=False):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(0), Pt(after), line
    pf.keep_with_next = keep_next
    if align is not None:
        p.alignment = align
    if text:
        _fonts(p.add_run(text), size, bold, color)
    return p


def _heading(doc, text):
    p = _para(doc, text, size=13, bold=True, after=10, keep_next=True)
    p.paragraph_format.space_before = Pt(18)
    return p


def _cell(cell, text, bold=False, size=10):
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    _fonts(p.add_run(text), size, bold)


def _table_borders(table, color="808080", size="4"):
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), size)
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)


def _widths(table, widths):
    table.autofit = False
    for i, w in enumerate(widths):
        table.columns[i].width = w
        for c in table.columns[i].cells:
            c.width = w


def _repeat_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    tr_pr.append(el)


def _page_number_footer(section):
    p = section.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run()
    for kind, text in (("begin", None), (None, "PAGE"), ("end", None)):
        if kind:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
        else:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = text
        run._r.append(el)
    _fonts(run, 9, color=GREY)


def _new_document(landscape=False):
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)  # A4
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Cm(2.54)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = LATIN_FONT, Pt(11)
    normal.element.rPr.rFonts.set(qn("w:cs"), BANGLA_FONT)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BANGLA_FONT)
    _page_number_footer(sec)
    return doc


AI_NOTICE_LEAD = "This transcription is prepared with the help of AI."
AI_NOTICE_BODY = " AI can make mistakes, so don't forget to check it manually."
RED = RGBColor(0xA6, 0x1B, 0x1B)


def _ai_notice(doc, width_cm):
    """A red box at the very top of every Word file: the text is AI-assisted, check it by hand."""
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = table.rows[0].cells[0]
    cell.text = ""
    p = cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(5)
    p.paragraph_format.space_after = Pt(5)
    _fonts(p.add_run(AI_NOTICE_LEAD), 10, bold=True, color=RED)
    _fonts(p.add_run(AI_NOTICE_BODY), 10, color=RED)
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), "FDECEC")
    tc_pr.append(shd)
    margins = OxmlElement("w:tcMar")
    for edge, w in (("top", 60), ("bottom", 60), ("left", 160), ("right", 160)):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:w"), str(w))
        el.set(qn("w:type"), "dxa")
        margins.append(el)
    tc_pr.append(margins)
    _table_borders(table, color="C62828", size="12")
    _widths(table, (Cm(width_cm),))
    spacer = _para(doc, after=10)
    spacer.paragraph_format.line_spacing = 0.6


def _front_matter(doc, job, width_cm, partial_note=None):
    _ai_notice(doc, width_cm)
    _para(doc, job.title, size=14, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, after=4)
    subtitle = ("Bangla Transcript and English Translation" if job.has_english else "Bangla Transcript")
    version = getattr(job, "export_version", "")
    if version == "clean":
        subtitle += " (clean verbatim)"
    if partial_note:
        subtitle = "Partial Bangla Transcript"
    _para(doc, f"{job.get_interview_type_display()}: {subtitle}", size=11, color=GREY,
          align=WD_ALIGN_PARAGRAPH.CENTER, after=10 if partial_note else 16)
    if partial_note:
        _para(doc, partial_note, size=10, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, after=16)

    speakers = list(dict.fromkeys(s["speaker"] for s in job.segments if not s.get("gap")))
    from .recording_types import is_interview

    interview = is_interview(job.interview_type)
    rows = [("Interview type" if interview else "Recording type", job.get_interview_type_display()),
            ("Duration", job.duration_display),
            ("Speakers", "; ".join(speakers) or "-"),
            *([("Transcript style", STYLE_NOTES[version])] if version in STYLE_NOTES else []),
            ("Audio file", job.original_filename)]
    demo = job.demographics or {}
    session_labels = {} if interview else {"interview_date": "Date", "location": "Place"}
    rows[1:1] = [(session_labels.get(key, label), str(demo[key]).strip())
                 for key, label in DEMOGRAPHIC_FIELDS if str(demo.get(key, "")).strip()]

    table = doc.add_table(rows=0, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for label, value in rows:
        cells = table.add_row().cells
        _cell(cells[0], label, bold=True)
        _cell(cells[1], value)
    _table_borders(table)
    _widths(table, (Cm(4.2), Cm(width_cm - 4.2)))
    unclear = sum(1 for s in job.segments if s.get("uncertain") and not s.get("gap"))
    gaps = [s for s in job.segments if s.get("gap")]
    if unclear or gaps:
        p = _para(doc, after=0)
        p.paragraph_format.space_before = Pt(8)
        _fonts(p.add_run("Highlighted in yellow"), 9.5, bold=True).font.highlight_color = YELLOW
        bits = []
        if unclear:
            bits.append(f"{unclear} passage{'s' if unclear != 1 else ''} hard to hear")
        if gaps:
            bits.append(f"{len(gaps)} part{'s' if len(gaps) != 1 else ''} the AI did not transcribe")
        _fonts(p.add_run(f": {' and '.join(bits)}. Check these against the audio."), 9.5, color=GREY)


def _turns(doc, job, key, timestamps):
    bn = key == "bn"
    if timestamps:
        items = []
        for s in job.segments:
            if s.get("gap"):
                items.append({"gap": True, "start": s["start"], "end": s.get("end", s["start"]), "speaker": "", "parts": []})
            elif s.get(key):
                items.append({"speaker": s["speaker"], "start": s["start"], "parts": [(s[key], bool(s.get("uncertain")))]})
    else:
        items = merged_turns(job.segments, key)
    for t in items:
        p = _para(doc, after=6, line=1.3 if bn else 1.15)
        if t.get("gap"):
            _add_text(p, gap_text(t["start"], t["end"], bn), 11, unclear=True, bold=True)
            continue
        if timestamps:
            stamp = format_timestamp(t["start"])
            _fonts(p.add_run(f"[{stamp.translate(BN_DIGITS) if bn else stamp}]  "), 9.5, color=GREY)
        label = bangla_label(t["speaker"]) if bn else t["speaker"]
        _fonts(p.add_run(f"{label}: "), 11, bold=True)
        _add_parts(p, t["parts"], 11)


def _page_break(doc):
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


# ---------------------------------------------------------------- public API
STYLE_NOTES = {
    "clean": "Clean verbatim: fillers, repetitions and routine sounds removed; words, dialect and meaning "
             "unchanged. Verbatim version available.",
    "verbatim": "Verbatim: every word as said, with fillers, repetitions and sounds. Clean version available.",
}


def _clean_copy(job):
    """The same job in memory, with the clean verbatim text in place of the verbatim text."""
    import copy

    clone = copy.copy(job)
    segs = []
    for s in job.segments:
        if s.get("gap"):
            segs.append(s)
        elif (s.get("bn_clean") or "").strip():
            segs.append(dict(s, bn=s["bn_clean"]))
        # a segment that was only a routine sound ([হাসি]) has no clean text and is left out
    clone.segments = segs
    return clone


def build_docx(job, layout="clean", partial_note=None, version="") -> io.BytesIO:
    """layout: "clean" (no timestamps, speaker turns joined), "timestamps", or
    "table" (landscape, Bangla and English side by side; needs a translation).
    partial_note: set for an unfinished job (job.segments then holds what is done so far).
    version: "clean" for the clean verbatim text, "verbatim" to say so when a clean version exists too."""
    if version == "clean":
        job = _clean_copy(job)
    job.export_version = version
    table_layout = layout == "table" and job.has_english
    doc = _new_document(landscape=table_layout)
    width = 29.7 - 5.08 if table_layout else 21 - 5.08
    _front_matter(doc, job, width, partial_note)

    if table_layout:
        _heading(doc, "Transcript")
        table = doc.add_table(rows=1, cols=3)
        widths = (Cm(2.8), Cm((width - 2.8) / 2), Cm((width - 2.8) / 2))
        for c, text in zip(table.rows[0].cells, ("Speaker", "বাংলা", "English")):
            _cell(c, text, bold=True)
        _repeat_header(table.rows[0])
        for s in job.segments:
            cells = table.add_row().cells
            if s.get("gap"):
                _cell(cells[0], f"—\n{format_timestamp(s['start'])}", size=9)
                for c, bangla, size in ((cells[1], True, 10.5), (cells[2], False, 10)):
                    c.text = ""
                    para = c.paragraphs[0]
                    para.paragraph_format.space_after = Pt(0)
                    _add_text(para, gap_text(s["start"], s.get("end", s["start"]), bangla), size, unclear=True, bold=True)
                continue
            _cell(cells[0], f"{s['speaker']}\n{format_timestamp(s['start'])}", size=9)
            for c, text, size in ((cells[1], s["bn"], 10.5), (cells[2], s.get("en", ""), 10)):
                c.text = ""
                para = c.paragraphs[0]
                para.paragraph_format.space_after = Pt(0)
                _add_text(para, text, size, unclear=bool(s.get("uncertain")))
        _table_borders(table, "A0A0A0")
        _widths(table, widths)
    else:
        _heading(doc, "বাংলা ট্রান্সক্রিপ্ট")
        _turns(doc, job, "bn", timestamps=layout == "timestamps")
        if job.has_english:
            _page_break(doc)
            _heading(doc, "English Translation")
            _turns(doc, job, "en", timestamps=layout == "timestamps")

    buf = io.BytesIO()
    doc.core_properties.title = job.title
    doc.save(buf)
    buf.seek(0)
    return buf
