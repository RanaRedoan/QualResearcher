"""The bill as a PDF, in the design approved on 6 Dec 2026 (A4, English, amounts in BDT).

fpdf2 with HarfBuzz text shaping is used so that Bangla in transcript titles or client names joins
correctly: Inter for English and numbers, Noto Sans Bengali (a fallback font) for Bangla letters."""
import logging
from pathlib import Path

from django.conf import settings

from .templatetags.bills import format_money
from .words import taka_in_words

logging.getLogger("fontTools").setLevel(logging.WARNING)  # font subsetting is very chatty at INFO

GREEN = (29, 107, 67)
INK = (22, 30, 26)
MUTED = (104, 115, 109)
LINE = (222, 227, 224)
TINT = (244, 247, 245)
L, R = 18, 192  # A4 is 210 mm wide; 18 mm margins
W = R - L
TABLE_COLS = [("#", 8, "L"), ("Transcript", 70, "L"), ("Service", 28, "L"), ("Duration", 17, "R"),
              ("Minutes", 15, "R"), ("Rate", 12, "R"), ("Amount (BDT)", 24, "R")]
ROW_H = 12
FOOTER_TOP = 280  # content stops here; the page footer starts at 284 mm


def _fmt_date(d):
    return f"{d.day:02d} {d:%b %Y}" if d else ""


def build_pdf(invoice) -> bytes:
    from fpdf import FPDF

    fonts = Path(settings.BASE_DIR) / "fonts"
    logo = Path(settings.BASE_DIR) / "static" / "img" / "logo.png"
    items = list(invoice.items.all())

    class Bill(FPDF):
        def footer(self):
            self.set_draw_color(*LINE)
            self.set_line_width(0.2)
            self.line(L, 284, R, 284)
            self.set_y(285)
            self.set_font("Main", "", 7.5)
            self.set_text_color(*MUTED)
            self.cell(W / 2, 5, f"Scribeloom  ·  Voucher {invoice.number}")
            self.cell(W / 2, 5, f"Page {self.page_no()} of {{nb}}", align="R")

    pdf = Bill("P", "mm", "A4")
    pdf.alias_nb_pages()
    pdf.set_margins(L, 16, 210 - R)
    pdf.set_auto_page_break(False)
    pdf.add_font("Main", "", str(fonts / "Inter-Regular.ttf"))
    pdf.add_font("Main", "B", str(fonts / "Inter-SemiBold.ttf"))
    pdf.add_font("NotoBn", "", str(fonts / "NotoSansBengali-Regular.ttf"))
    pdf.add_font("NotoBn", "B", str(fonts / "NotoSansBengali-SemiBold.ttf"))
    pdf.set_fallback_fonts(["NotoBn"], exact_match=False)
    pdf.set_text_shaping(True)
    pdf.set_title(f"Transcription bill {invoice.number}")
    pdf.set_author(invoice.provider_name or "Scribeloom")
    pdf.add_page()

    def t(size, style="", color=INK):
        pdf.set_font("Main", style, size)
        pdf.set_text_color(*color)

    def label(x, y, text, w=60):
        pdf.set_xy(x, y)
        t(7, "B", MUTED)
        pdf.cell(w, 4, text.upper())

    def fit(text, width):
        """Shorten text with … so it never runs into the next column."""
        text = str(text or "")
        if pdf.get_string_width(text) <= width:
            return text
        while text and pdf.get_string_width(text + "…") > width:
            text = text[:-1]
        return text + "…"

    # ---- header: logo left, title right
    if logo.exists():  # the Scribeloom logo (waveform + name), transparent PNG
        pdf.image(str(logo), x=L, y=17, w=52)
    else:
        pdf.set_xy(L, 17)
        t(13.5, "B", GREEN)
        pdf.cell(60, 8, "Scribeloom")
    pdf.set_xy(R - 90, 15)
    t(20, "B")
    pdf.cell(90, 9, "Transcription Bill", align="R")
    pdf.set_xy(R - 90, 24)
    t(9, "", MUTED)
    pdf.cell(90, 5, f"Voucher no. {invoice.number}", align="R")

    # ---- from / bill to
    y = 40
    label(L, y, "From")
    label(L + 92, y, "Bill to")
    t(10.5, "B")
    pdf.set_xy(L, y + 5)
    pdf.cell(85, 5.5, fit(invoice.provider_name or "—", 85))
    pdf.set_xy(L + 92, y + 5)
    pdf.cell(82, 5.5, fit(invoice.client_name, 82))
    t(8.8, "", MUTED)
    left = [invoice.provider_tagline, invoice.provider_email, invoice.provider_phone]
    right = [invoice.client_organisation, *invoice.client_address.splitlines()[:2], invoice.client_email]
    for i, line in enumerate([x for x in left if x][:3]):
        pdf.set_xy(L, y + 11 + i * 4.6)
        pdf.cell(85, 4.6, fit(line, 85))
    for i, line in enumerate([x for x in right if x and x.strip()][:4]):
        pdf.set_xy(L + 92, y + 11 + i * 4.6)
        pdf.cell(82, 4.6, fit(line.strip(), 82))

    # ---- summary strip
    y = 72
    pdf.set_fill_color(*TINT)
    pdf.rect(L, y, W, 17, "F")
    minutes = sum(i.minutes for i in items)
    cells = [("Issue date", _fmt_date(invoice.issue_date)),
             ("Due date", _fmt_date(invoice.due_date) if invoice.due_date else "On receipt"),
             ("Recordings", f"{len(items)}  ·  {minutes} min"),
             ("Amount due", f"BDT {format_money(invoice.total)}")]
    cw = W / 4
    for i, (k, v) in enumerate(cells):
        x = L + i * cw + 5
        label(x, y + 3.2, k, cw - 6)
        pdf.set_xy(x, y + 8)
        t(11 if i == 3 else 10, "B", GREEN if i == 3 else INK)
        pdf.cell(cw - 6, 6, v)

    # ---- rates line
    services = {i.service for i in items}
    rates = []
    if "bn" in services or not services:
        rates.append(f"Bangla transcript BDT {format_money(invoice.rate_bn)} / min")
    if "bn_en" in services:
        rates.append(f"Bangla + English BDT {format_money(invoice.rate_bn_en)} / min")
    t(8.3, "", MUTED)
    pdf.set_xy(L, 94)
    pdf.cell(W, 5, fit("Agreed rates:  " + "  ·  ".join(rates) + "  ·  each recording rounded up to the next full minute", W))

    # ---- items table (continues on new pages if long)
    def table_header(y):
        pdf.set_draw_color(*INK)
        pdf.set_line_width(0.35)
        pdf.line(L, y, R, y)
        x = L
        for name, w, a in TABLE_COLS:
            pdf.set_xy(x, y + 1.5)
            t(7.5, "B", MUTED)
            pdf.cell(w, 5, name if name == "#" else name.upper(), align=a)
            x += w
        y += 8
        pdf.set_line_width(0.2)
        pdf.set_draw_color(*LINE)
        pdf.line(L, y, R, y)
        return y

    y = table_header(104)
    for n, item in enumerate(items, 1):
        if y + ROW_H > FOOTER_TOP:
            pdf.add_page()
            y = table_header(20)
        x = L
        values = [str(n), None, item.get_service_display(), item.duration_display, str(item.minutes),
                  format_money(item.rate), format_money(item.amount)]
        for (name, w, a), v in zip(TABLE_COLS, values):
            if v is None:
                pdf.set_xy(x, y + 2)
                t(9.3, "B")
                pdf.cell(w, 5, fit(item.title, w - 2))
                pdf.set_xy(x, y + 7)
                t(7.6, "", MUTED)
                pdf.cell(w, 4, fit(item.filename, w - 2))
            else:
                pdf.set_xy(x, y)
                t(9, "B" if name.startswith("Amount") else "", MUTED if name == "#" else INK)
                pdf.cell(w, ROW_H, v, align=a)
            x += w
        y += ROW_H
        pdf.line(L, y, R, y)

    # ---- totals, amount in words, payment details and the note go on the same page as the table's
    # last row when they fit; only when that page is full do they move to a new page
    pay_lines = invoice.payment_details.strip().splitlines()[:4] if invoice.payment_details.strip() else []
    needed = 5 + (31.5 if invoice.discount else 25.5) + (8 + 5 * len(pay_lines) if pay_lines else 0) + 11
    if y + needed > FOOTER_TOP:
        pdf.add_page()
        y = 20
    y += 5

    def tot(text, value, yy, strong=False):
        pdf.set_xy(R - 76, yy)
        t(10 if strong else 8.8, "B" if strong else "", INK if strong else MUTED)
        pdf.cell(46, 6, text, align="R")
        t(11.5 if strong else 9, "B", GREEN if strong else INK)
        pdf.cell(30, 6, value, align="R")

    tot("Subtotal", f"BDT {format_money(invoice.subtotal)}", y)
    line_y = y + 7.5
    if invoice.discount:
        tot("Discount", f"− BDT {format_money(invoice.discount)}", y + 6)
        line_y = y + 13.5
    pdf.set_draw_color(*INK)
    pdf.set_line_width(0.35)
    pdf.line(R - 76, line_y, R, line_y)
    tot("Total payable", f"BDT {format_money(invoice.total)}", line_y + 1.5, strong=True)
    label(L, y + 1, "Amount in words")
    pdf.set_xy(L, y + 6)
    t(9.5, "B")
    pdf.multi_cell(95, 5, taka_in_words(invoice.total))

    y = line_y + 18
    if pay_lines:
        label(L, y, "Payment details")
        t(9, "")
        for i, line in enumerate(pay_lines):
            pdf.set_xy(L, y + 5 + i * 5)
            pdf.cell(W, 5, fit(line, W))
        y += 8 + 5 * len(pay_lines)

    # ---- note instead of signature lines
    pdf.set_fill_color(*TINT)
    pdf.rect(L, y + 2, W, 8, style="F")
    pdf.set_xy(L, y + 2)
    t(8.3, "", MUTED)
    pdf.cell(W, 8, "This is a system-generated bill. No signature is required.", align="C")

    return bytes(pdf.output())
