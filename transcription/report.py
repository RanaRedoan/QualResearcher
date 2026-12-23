"""Word exports of a finished job, in the designs approved on 23 Dec 2026.

Three layouts share one front page block (kind line, title, details grid, AI note):
- "clean" / "timestamps": the report. Speaker in a narrow left column (time under it when asked),
  the Bangla transcript, then the English translation on a new page.
- "table": Bangla and English side by side on landscape pages, green header row repeated on
  every page, every other row lightly shaded.
- "code": for analysis. Every turn is a numbered row with a turn id (I-01, R-01 …), Bangla with
  the English under it, and an empty "Codes / notes" column for hand coding.

Fonts are Inter (English, numbers) and Noto Sans Bengali (Bangla); the desktop app installs both
so Word shows them. Unclear passages and stretches the AI did not write are highlighted yellow.
"""
import copy
import io
import re

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_COLOR_INDEX, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Emu, Pt, RGBColor

from .pipeline import format_timestamp

LATIN_FONT = "Inter"
BANGLA_FONT = "Noto Sans Bengali"  # both installed by the desktop app; Word substitutes if missing
BLACK = RGBColor(0x1B, 0x21, 0x1E)
GREY = RGBColor(0x6B, 0x74, 0x6F)
GREEN = RGBColor(0x1D, 0x6B, 0x43)
LEAD_INK = RGBColor(0x4B, 0x56, 0x50)
RED = RGBColor(0x9B, 0x2C, 0x22)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
LINE, LINE_SOFT, ZEBRA, GREEN_HEX = "DFE5E1", "ECEFED", "F6F9F7", "1D6B43"
BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
YELLOW = WD_COLOR_INDEX.YELLOW
_UNCLEAR_RE = re.compile(r"(\[(?:অস্পষ্ট|inaudible)\])")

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
LEAD_ROLES = ("Interviewer", "Moderator")

AI_NOTICE_LEAD = "Prepared with the help of AI."
AI_NOTICE_BODY = " It can mis-hear words, names and speakers, so check it against the audio before use."
STYLE_NOTES = {
    "clean": "Clean verbatim: fillers, repetitions and routine sounds removed; words, dialect and meaning "
             "unchanged. Verbatim version available.",
    "verbatim": "Verbatim: every word as said, with fillers, repetitions and sounds. Clean version available.",
}


# ---------------------------------------------------------------- text helpers
def bangla_label(label):
    """'Participant 3' → 'অংশগ্রহণকারী ৩'; unknown labels (names) are kept as they are."""
    m = _ROLE_RE.match(label.strip())
    if not m:
        return label
    return (_BN_ROLES[m.group(1)] + (" " + m.group(2).translate(BN_DIGITS) if m.group(2) else "")).strip()


def is_lead(seg):
    """The person asking (interviewer / moderator), also after the speaker was renamed."""
    return (seg.get("role") or seg.get("speaker", "")) in LEAD_ROLES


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
            turns.append({"speaker": s["speaker"], "role": s.get("role", ""), "text": text, "start": s["start"],
                          "parts": [piece]})
    return turns


def gap_text(start, end, bangla):
    """The line written where Gemini would not transcribe a stretch."""
    a, b = format_timestamp(start)[3:] if start < 3600 else format_timestamp(start), \
        format_timestamp(end)[3:] if end < 3600 else format_timestamp(end)
    if bangla:
        return f"[{a.translate(BN_DIGITS)}–{b.translate(BN_DIGITS)} — এই অংশ AI লিখতে পারেনি, অডিও শুনে লিখুন]"
    return f"[{a}–{b} — not transcribed by the AI; transcribe it from the audio]"


def speaker_codes(segments):
    """Short ids for the analysis layout: Interviewer → I, Respondent → R, Participant 3 → P3,
    other names → their initials (made unique)."""
    fixed = {"Interviewer": "I", "Respondent": "R", "Moderator": "M", "Note-taker": "N", "Chair": "C",
             "Teacher": "T", "Trainer": "T", "Host": "H", "Guest": "G", "Other": "O"}
    codes, used = {}, set()
    for s in segments:
        name = s.get("speaker", "")
        if s.get("gap") or name in codes:
            continue
        base = s.get("role") or name
        m = re.match(r"^(\w+?)\s*(\d+)$", base)
        if base in fixed:
            code = fixed[base]
        elif m and m.group(1) in _BN_ROLES:
            code = m.group(1)[0].upper() + m.group(2)
        else:
            words = re.findall(r"\w+", name) or ["S"]
            code = "".join(w[0] for w in words[:2]).upper()
        candidate, n = code, 2
        while candidate in used:
            candidate, n = f"{code}{n}", n + 1
        codes[name] = candidate
        used.add(candidate)
    return codes


# ---------------------------------------------------------------- low-level Word helpers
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
    el = OxmlElement("w:szCs")
    el.set(qn("w:val"), str(int(size * 2)))
    rpr.append(el)
    if bold:
        rpr.append(OxmlElement("w:bCs"))
    lang = OxmlElement("w:lang")
    lang.set(qn("w:val"), "en-US")
    lang.set(qn("w:bidi"), "bn-BD")
    rpr.append(lang)
    return run


def _add_text(p, text, size=11, unclear=False, bold=False, color=BLACK):
    """Add text to a paragraph; unclear text (and every [অস্পষ্ট] mark) gets a yellow highlight."""
    for piece in _UNCLEAR_RE.split(text):
        if not piece:
            continue
        run = _fonts(p.add_run(piece), size, bold, color)
        if unclear or _UNCLEAR_RE.fullmatch(piece):
            run.font.highlight_color = YELLOW


def _add_parts(p, parts, size=11, color=BLACK):
    for n, (text, unclear) in enumerate(parts):
        if n:
            _fonts(p.add_run(" "), size, color=color)
        _add_text(p, text, size, unclear, color=color)


def _fmt(p, after=0, before=0, line=1.15, keep_next=False, align=None):
    pf = p.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(before), Pt(after), line
    pf.keep_with_next = keep_next
    if align is not None:
        p.alignment = align
    return p


def _para(doc, text="", size=11, bold=False, color=BLACK, after=6, before=0, line=1.15, keep_next=False):
    p = _fmt(doc.add_paragraph(), after, before, line, keep_next)
    if text:
        _fonts(p.add_run(text), size, bold, color)
    return p


def _border(element_pr, tag, edges, color=LINE, size=4, val="single", space=None):
    """Add <w:pBdr>/<w:tblBorders>/<w:tcBorders> with the given edges."""
    box = element_pr.find(qn(f"w:{tag}"))
    if box is None:
        box = OxmlElement(f"w:{tag}")
        element_pr.append(box)
    for edge in edges:
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), val)
        el.set(qn("w:sz"), str(size))
        el.set(qn("w:color"), color)
        if space is not None:
            el.set(qn("w:space"), str(space))
        box.append(el)


def _para_rule(p, edge="bottom", color=LINE, size=6, space=4):
    _border(p._p.get_or_add_pPr(), "pBdr", [edge], color, size, space=space)


def _shade(cell, fill):
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _cell_margins(cell, top=60, bottom=60, left=100, right=100):
    margins = OxmlElement("w:tcMar")
    for edge, w in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:w"), str(w))
        el.set(qn("w:type"), "dxa")
        margins.append(el)
    cell._tc.get_or_add_tcPr().append(margins)


def _table(doc, rows, cols, widths, borders=("insideH",), color=LINE_SOFT, size=4):
    """A fixed-width table with only the given borders (no vertical lines by default)."""
    table = doc.add_table(rows=rows, cols=cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl_pr = table._tbl.tblPr
    _border(tbl_pr, "tblBorders", ["top", "left", "bottom", "right", "insideH", "insideV"], val="nil")
    box = tbl_pr.find(qn("w:tblBorders"))
    for el in list(box):
        if el.tag.split("}")[1] in borders:
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), str(size))
            el.set(qn("w:color"), color)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)
    table.autofit = False
    for i, w in enumerate(widths):
        table.columns[i].width = w
    return table


def _set_widths(row, widths):
    for c, w in zip(row.cells, widths):
        c.width = w


def _cell_par(cell, first=True):
    p = cell.paragraphs[0] if first else cell.add_paragraph()
    return _fmt(p, line=1.15)


def _repeat_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    tr_pr.append(el)


def _cant_split(row):
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))


def _field(p, code, size, color):
    """A Word field (PAGE, NUMPAGES): begin, instruction, separate, a placeholder result, end."""
    def run(child):
        r = _fonts(p.add_run(), size, color=color)
        r._r.append(child)
    for kind in ("begin", None, "separate", "result", "end"):
        if kind is None:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {code} "
            run(el)
        elif kind == "result":
            _fonts(p.add_run("1"), size, color=color)
        else:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), kind)
            run(el)


def _right_tab(p, width_cm):
    """Clear the Header/Footer style's own tab stops, then put one right-aligned at the margin."""
    stops = p.paragraph_format.tab_stops
    for pos in (Cm(8.25), Cm(16.5), Emu(4680 * 635), Emu(9360 * 635)):
        stops.add_tab_stop(pos, WD_TAB_ALIGNMENT.CLEAR)
    stops.add_tab_stop(Cm(width_cm), WD_TAB_ALIGNMENT.RIGHT)


def _footer(section, left_text, width_cm):
    """Title on the left, "Page X of Y" on the right, a hairline above."""
    p = section.footer.paragraphs[0]
    _fmt(p)
    _para_rule(p, "top", LINE, 4, space=6)
    _right_tab(p, width_cm)
    _fonts(p.add_run(left_text + "\t"), 8, color=GREY)
    _fonts(p.add_run("Page "), 8, color=GREY)
    _field(p, "PAGE", 8, GREY)
    _fonts(p.add_run(" of "), 8, color=GREY)
    _field(p, "NUMPAGES", 8, GREY)


def _header(section, left_text, right_text, width_cm):
    p = section.header.paragraphs[0]
    _fmt(p)
    _right_tab(p, width_cm)
    _fonts(p.add_run(f"{left_text}\t{right_text}"), 8, color=GREY)


def _new_document(landscape=False, margin=2.2):
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)  # A4
    if landscape:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
        margin = 1.8
    sec.left_margin = sec.right_margin = Cm(margin)
    sec.top_margin, sec.bottom_margin = Cm(margin), Cm(2.0)
    sec.header_distance, sec.footer_distance = Cm(1.0), Cm(1.0)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = LATIN_FONT, Pt(10.5)
    normal.element.rPr.rFonts.set(qn("w:cs"), BANGLA_FONT)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BANGLA_FONT)
    width = (29.7 if landscape else 21) - 2 * margin
    return doc, width


def _page_break(doc):
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def _ai_notice(doc, width_cm, size=9.5):
    """A light red box with a red bar on the left: the text is AI-made, check it against the audio."""
    table = _table(doc, 1, 1, (Cm(width_cm),), borders=("left",), color="C0392B", size=18)
    cell = table.rows[0].cells[0]
    cell.width = Cm(width_cm)
    _shade(cell, "FDF3F2")
    _cell_margins(cell, 70, 70, 170, 120)
    p = _cell_par(cell)
    _fonts(p.add_run(AI_NOTICE_LEAD), size, bold=True, color=RED)
    _fonts(p.add_run(AI_NOTICE_BODY), size, color=RED)
    return table


# ---------------------------------------------------------------- the front block
def _detail_rows(job, version):
    from .recording_types import is_interview

    speakers = list(dict.fromkeys(s["speaker"] for s in job.segments if not s.get("gap")))
    interview = is_interview(job.interview_type)
    words = sum(len((s.get("bn") or "").split()) for s in job.segments if not s.get("gap"))
    rows = [("Interview type" if interview else "Recording type", job.get_interview_type_display()),
            ("Duration", job.duration_display),
            ("Speakers", "; ".join(speakers) or "-"),
            ("Words", f"{words:,}"),
            *([("Transcript style", STYLE_NOTES[version])] if version in STYLE_NOTES else []),
            ("Audio file", job.original_filename or "-")]
    demo = job.demographics or {}
    session_labels = {} if interview else {"interview_date": "Date", "location": "Place"}
    rows[1:1] = [(session_labels.get(key, label), str(demo[key]).strip())
                 for key, label in DEMOGRAPHIC_FIELDS if str(demo.get(key, "")).strip()]
    return rows


def _detail_cell(cell, label, value):
    _cell_margins(cell, 50, 50, 0, 120)
    _fonts(_cell_par(cell).add_run(label), 7.5, color=GREY)
    _fonts(_cell_par(cell, first=False).add_run(value), 9.5, bold=True)


def _details_grid(doc, rows, width_cm, per_row=4):
    """Short details four to a row (small grey label over the value); long ones get a full row."""
    short = [r for r in rows if len(r[1]) <= 30]
    long = [r for r in rows if len(r[1]) > 30]
    n_rows = -(-len(short) // per_row) + len(long)
    col = Cm(width_cm / per_row)
    table = _table(doc, n_rows, per_row, [col] * per_row, borders=("top", "bottom"), color=LINE, size=6)
    n_short = -(-len(short) // per_row)
    short_cells, long_cells, spare = [], [], []
    for i, row in enumerate(table.rows):
        _set_widths(row, [col] * per_row)
        if i < n_short:
            short_cells += row.cells
        else:
            long_cells.append(row.cells[0].merge(row.cells[-1]))
    spare = short_cells[len(short):]
    for cell, (label, value) in zip(short_cells, short):
        _detail_cell(cell, label, value)
    for cell, (label, value) in zip(long_cells, long):
        _detail_cell(cell, label, value)
    for cell in spare:
        _cell_margins(cell, 50, 50, 0, 120)
    return table


def _front(doc, job, width_cm, subtitle, version="", partial_note=None):
    """Kind line, title, transcribed-on line, details grid, AI note and the yellow-highlight note."""
    kind = job.get_interview_type_display()
    _para(doc, f"{kind}  ·  {subtitle}", 8.5, bold=True, color=GREEN, after=3)
    _para(doc, job.title, 19, bold=True, after=2, line=1.05)
    when = job.finished_at or job.created_at
    style = {"clean": "clean verbatim", "verbatim": "verbatim"}.get(version, "verbatim")
    sub = f"Transcribed {when:%d %b %Y}  ·  {style}" if when else style
    _para(doc, sub, 9.5, color=GREY, after=12)
    if partial_note:
        _para(doc, partial_note, 9.5, bold=True, color=RED, after=10)
    _details_grid(doc, _detail_rows(job, version), width_cm)
    _para(doc, after=8, line=0.6)
    _ai_notice(doc, width_cm)
    unclear = sum(1 for s in job.segments if s.get("uncertain") and not s.get("gap"))
    gaps = [s for s in job.segments if s.get("gap")]
    if unclear or gaps:
        p = _para(doc, after=0, before=6)
        _fonts(p.add_run("Highlighted in yellow"), 8.5, bold=True).font.highlight_color = YELLOW
        bits = []
        if unclear:
            bits.append(f"{unclear} passage{'s' if unclear != 1 else ''} hard to hear")
        if gaps:
            bits.append(f"{len(gaps)} part{'s' if len(gaps) != 1 else ''} the AI did not transcribe")
        _fonts(p.add_run(f": {' and '.join(bits)}. Check these against the audio."), 8.5, color=GREY)


def _section_heading(doc, text, before=20):
    p = _para(doc, text, 13, bold=True, after=6, before=before, keep_next=True)
    _para_rule(p, "bottom", LINE, 6, space=4)
    return p


# ---------------------------------------------------------------- layouts
def _report_turns(doc, job, key, timestamps, width_cm):
    """Design 1: speaker (and time) in a narrow left column, the words on the right."""
    bn = key == "bn"
    if timestamps:
        items = []
        for s in job.segments:
            if s.get("gap"):
                items.append({"gap": True, "start": s["start"], "end": s.get("end", s["start"])})
            elif s.get(key):
                items.append({"speaker": s["speaker"], "role": s.get("role", ""), "start": s["start"],
                              "parts": [(s[key], bool(s.get("uncertain")))]})
    else:
        items = merged_turns(job.segments, key)
    if not items:
        return
    label_w = Cm(2.9)
    widths = (label_w, Cm(width_cm) - label_w)
    table = _table(doc, len(items), 2, widths, borders=("insideH",), color=LINE_SOFT, size=4)
    size = 10.5 if bn else 10
    for row, t in zip(table.rows, items):
        _set_widths(row, widths)
        if len(" ".join(part[0] for part in t.get("parts", []))) < 600:
            _cant_split(row)  # short turns stay on one page; long ones may run on
        left, right = row.cells
        _cell_margins(left, 80, 80, 0, 120)
        _cell_margins(right, 80, 80, 0, 0)
        lp, rp = _cell_par(left), _fmt(right.paragraphs[0], line=1.3 if bn else 1.2)
        if t.get("gap"):
            _fonts(lp.add_run("—"), 9, bold=True, color=GREY)
            if timestamps:
                _fonts(_cell_par(left, False).add_run(format_timestamp(t["start"])), 7.5, color=GREY)
            _add_text(rp, gap_text(t["start"], t["end"], bn), size, unclear=True, bold=True)
            continue
        label = bangla_label(t["speaker"]) if bn else t["speaker"]
        _fonts(lp.add_run(label), 9, bold=True, color=LEAD_INK if is_lead(t) else GREEN)
        if timestamps:
            stamp = format_timestamp(t["start"])
            _fonts(_cell_par(left, False).add_run(stamp.translate(BN_DIGITS) if bn else stamp), 7.5, color=GREY)
        _add_parts(rp, t["parts"], size)


def _side_by_side(doc, job, width_cm):
    """Design 3: Speaker | বাংলা | English, green header on every page, every other row shaded."""
    who_w = Cm(3.0)
    half = Emu(int((Cm(width_cm) - who_w) / 2))
    widths = (who_w, half, half)
    rows = [s for s in job.segments if s.get("gap") or s.get("bn")]
    table = _table(doc, len(rows) + 1, 3, widths, borders=("bottom", "insideH"), color=LINE, size=4)
    head = table.rows[0]
    _repeat_header(head)
    _set_widths(head, widths)
    for c, text in zip(head.cells, ("Speaker", "বাংলা", "English")):
        _shade(c, GREEN_HEX)
        _cell_margins(c, 70, 70, 110, 110)
        _fonts(_cell_par(c).add_run(text), 9, bold=True, color=WHITE)
    for n, (row, s) in enumerate(zip(table.rows[1:], rows)):
        _set_widths(row, widths)
        if n % 2:
            for c in row.cells:
                _shade(c, ZEBRA)
        for c in row.cells:
            _cell_margins(c, 80, 80, 110, 110)
        who, bn_cell, en_cell = row.cells
        stamp = format_timestamp(s["start"])
        if s.get("gap"):
            _fonts(_cell_par(who).add_run("—"), 9, bold=True, color=GREY)
            _fonts(_cell_par(who, False).add_run(stamp), 7.5, color=GREY)
            _add_text(_fmt(bn_cell.paragraphs[0], line=1.3), gap_text(s["start"], s.get("end", s["start"]), True),
                      10, unclear=True, bold=True)
            _add_text(_cell_par(en_cell), gap_text(s["start"], s.get("end", s["start"]), False), 9.5,
                      unclear=True, bold=True)
            continue
        _fonts(_cell_par(who).add_run(bangla_label(s["speaker"])), 9, bold=True,
               color=LEAD_INK if is_lead(s) else GREEN)
        _fonts(_cell_par(who, False).add_run(stamp), 7.5, color=GREY)
        unclear = bool(s.get("uncertain"))
        _add_text(_fmt(bn_cell.paragraphs[0], line=1.3), s["bn"], 10, unclear)
        _add_text(_cell_par(en_cell), s.get("en", ""), 9.5, unclear)


def _analysis(doc, job, width_cm):
    """Design 2: # | Turn | Text (Bangla, English under it) | Codes / notes (left empty)."""
    codes = speaker_codes(job.segments)
    english = job.has_english
    widths = (Cm(0.9), Cm(1.5), Cm(width_cm - 0.9 - 1.5 - 4.2), Cm(4.2))
    rows = [s for s in job.segments if s.get("gap") or s.get("bn")]
    table = _table(doc, len(rows) + 1, 4, widths, borders=("insideH", "bottom"), color=LINE_SOFT, size=4)
    head = table.rows[0]
    _repeat_header(head)
    _set_widths(head, widths)
    for c, text in zip(head.cells, ("#", "Turn", "Text", "Codes / notes")):
        _cell_margins(c, 40, 50, 60, 60)
        _fonts(_cell_par(c).add_run(text), 7.5, bold=True, color=GREY)
        _border(c._tc.get_or_add_tcPr(), "tcBorders", ["bottom"], "1B211E", 8)
    counts = {}
    for n, (row, s) in enumerate(zip(table.rows[1:], rows), start=1):
        _set_widths(row, widths)
        num, turn, text, notes = row.cells
        for c in row.cells:
            _cell_margins(c, 70, 70, 60, 60)
        _border(notes._tc.get_or_add_tcPr(), "tcBorders", ["left"], "C9D1CC", 4, val="dashed")
        p = _cell_par(num)
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        _fonts(p.add_run(str(n)), 7.5, color=GREY)
        stamp = format_timestamp(s["start"])
        if s.get("gap"):
            _fonts(_cell_par(turn).add_run("—"), 8, bold=True, color=GREY)
            _add_text(_fmt(text.paragraphs[0], line=1.3), gap_text(s["start"], s.get("end", s["start"]), True),
                      10, unclear=True, bold=True)
            continue
        code = codes.get(s["speaker"], "S")
        counts[code] = counts.get(code, 0) + 1
        _fonts(_cell_par(turn).add_run(f"{code}-{counts[code]:02d}"), 8, bold=True,
               color=LEAD_INK if is_lead(s) else GREEN)
        _fonts(_cell_par(turn, False).add_run(stamp[3:] if s["start"] < 3600 else stamp), 7, color=GREY)
        unclear = bool(s.get("uncertain"))
        _add_text(_fmt(text.paragraphs[0], line=1.3), s["bn"], 10, unclear)
        if english and s.get("en"):
            _add_text(_fmt(text.add_paragraph(), before=2, line=1.15), s["en"], 8.5, unclear, color=GREY)


def _analysis_front(doc, job, width_cm, version, partial_note=None):
    """Compact top for the analysis layout: title, a one-line details strip, speaker key, AI note."""
    p = _para(doc, after=4, keep_next=True)
    p.paragraph_format.tab_stops.add_tab_stop(Cm(width_cm), WD_TAB_ALIGNMENT.RIGHT)
    _fonts(p.add_run(job.title), 15, bold=True)
    when = (job.demographics or {}).get("interview_date") or ""
    _fonts(p.add_run(f"\t{job.get_interview_type_display()}"), 8.5, color=GREY)
    _para_rule(p, "bottom", "1B211E", 12, space=6)
    strip = [f"{label}: {value}" for label, value in _detail_rows(job, "")
             if label not in ("Interview type", "Recording type", "Speakers", "Audio file", "Words")
             and len(value) <= 40]
    if when and not any(x.startswith("Interview date") for x in strip):
        strip.append(f"Date: {when}")
    _para(doc, "   ·   ".join(strip), 8.5, color=LEAD_INK, after=3, before=4)
    codes = speaker_codes(job.segments)
    key = ", ".join(f"{c} = {name}" for name, c in codes.items())
    if key:
        _para(doc, f"Speakers: {key}", 8.5, color=LEAD_INK, after=3)
    if version in STYLE_NOTES:
        _para(doc, STYLE_NOTES[version], 8, color=GREY, after=3)
    if partial_note:
        _para(doc, partial_note, 9, bold=True, color=RED, after=3)
    p = _para(doc, after=10)
    _fonts(p.add_run(AI_NOTICE_LEAD + AI_NOTICE_BODY + " "), 8, color=RED)
    _fonts(p.add_run("Yellow"), 8, bold=True).font.highlight_color = YELLOW
    _fonts(p.add_run(" = hard to hear or not transcribed."), 8, color=RED)


# ---------------------------------------------------------------- public API
def clean_copy(job):
    """The same job in memory, with the clean verbatim text in place of the verbatim text."""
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


LAYOUTS = ("clean", "timestamps", "table", "code")


def build_docx(job, layout="clean", partial_note=None, version="") -> io.BytesIO:
    """layout: "clean" (no timestamps, speaker turns joined), "timestamps", "table" (landscape,
    Bangla and English side by side; needs a translation) or "code" (numbered turns for analysis).
    partial_note: set for an unfinished job (job.segments then holds what is done so far).
    version: "clean" for the clean verbatim text, "verbatim" to say so when a clean version exists too."""
    if version == "clean":
        job = clean_copy(job)
    table_layout = layout == "table" and job.has_english
    if layout == "table" and not table_layout:
        layout = "clean"
    doc, width = _new_document(landscape=table_layout)
    sec = doc.sections[0]
    english = job.has_english and not partial_note

    if layout == "code":
        _header(sec, f"{job.title}  ·  for analysis", "Line numbers run through the whole file", width)
        _footer(sec, job.title, width)
        _analysis_front(doc, job, width, version, partial_note)
        _analysis(doc, job, width)
    else:
        if partial_note:
            subtitle = "Partial Bangla transcript"
        elif table_layout:
            subtitle = "Bangla and English side by side"
        else:
            subtitle = "Bangla transcript and English translation" if english else "Bangla transcript"
        _footer(sec, job.title + ("  ·  side by side" if table_layout else ""), width)
        _front(doc, job, width, subtitle, version, partial_note)
        if table_layout:
            _section_heading(doc, "Transcript", before=16)
            _side_by_side(doc, job, width)
        else:
            _section_heading(doc, "বাংলা ট্রান্সক্রিপ্ট")
            _report_turns(doc, job, "bn", layout == "timestamps", width)
            if english:
                _page_break(doc)
                _section_heading(doc, "English translation", before=0)
                _report_turns(doc, job, "en", layout == "timestamps", width)

    buf = io.BytesIO()
    doc.core_properties.title = job.title
    doc.core_properties.author = ""
    doc.save(buf)
    buf.seek(0)
    return buf
