"""Build test PDFs in memory with reportlab (dev dependency only).

Generated rather than committed: the content stays readable and reviewable in this file.
They imitate official guides (Japanese CID font, wrapped paragraphs, ruled tables, merged
cells), but the wording is synthetic and not an official source.
"""

import io
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

FONT = "HeiseiKakuGo-W5"  # built-in Japanese CID font, no font file needed
pdfmetrics.registerFont(UnicodeCIDFont(FONT))

BODY = ParagraphStyle("body", fontName=FONT, fontSize=11, leading=16, spaceAfter=14, wordWrap="CJK")
HEAD = ParagraphStyle("head", parent=BODY, fontSize=15, leading=20)

LONG_PARAGRAPH = (
    "在留期間の更新を希望する方は、現に有する在留期間の満了する日までに、住居地を管轄する"
    "地方出入国在留管理官署で申請してください。申請は在留期間の満了するおおむね三か月前から"
    "受け付けています。病気などやむを得ない事情がある場合は、代理人による申請も可能です。"
)


def _table(rows: list[list[str]], spans: list[tuple[tuple[int, int], tuple[int, int]]]) -> Table:
    table = Table(rows)
    style: list[tuple[Any, ...]] = [
        ("FONT", (0, 0), (-1, -1), FONT, 10),
        ("GRID", (0, 0), (-1, -1), 0.5, "black"),
    ]
    style += [("SPAN", start, end) for start, end in spans]
    table.setStyle(TableStyle(style))
    return table


def build(story: list[Flowable], title: str | None = None, encrypt: str | None = None) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=title or "", encrypt=encrypt)
    doc.build(story)
    return buf.getvalue()


def renewal_guide() -> bytes:
    """2 pages: heading, wrapped paragraph, table with a merged cell, text after the table,
    update date on page 2."""
    return build(
        [
            Paragraph("在留期間更新許可申請の手引き", HEAD),
            Paragraph(LONG_PARAGRAPH, BODY),
            _table(
                [
                    ["方法", "必要なもの", "手数料"],
                    ["窓口", "在留カード", "4,000円"],
                    ["郵送", "在留カードの写しと申請書", ""],
                ],
                spans=[((1, 2), (2, 2))],  # 郵送 row: one cell across two columns
            ),
            Paragraph("手数料は収入印紙で納付してください。", BODY),
            PageBreak(),
            Paragraph("問い合わせ先", HEAD),
            Paragraph("外国人在留総合インフォメーションセンター", BODY),
            Paragraph("最終更新日：令和７年４月１日", BODY),
        ],
        title="在留期間更新許可申請の手引き",
    )


def english_notice() -> bytes:
    return build(
        [
            Paragraph("Notice on residence card renewal", HEAD),
            Paragraph("Apply at your regional immigration services bureau.", BODY),
            _table([["Item", "Fee"], ["Renewal", "4,000 yen"]], spans=[]),
            Paragraph("Last updated: 1 December 2026", BODY),
        ],
        title="Microsoft Word - notice_en.docx",
    )


def untitled_form() -> bytes:
    return build([Paragraph("申請書記載例", HEAD), Paragraph("本文のみの書類です。", BODY)])


def encrypted() -> bytes:
    return build([Paragraph("秘密", BODY)], encrypt="secret")


def pages(n: int) -> bytes:
    story: list[Flowable] = []
    for i in range(n):
        story += [Paragraph(f"{i + 1}ページ目", BODY), PageBreak()]
    return build(story[:-1])
