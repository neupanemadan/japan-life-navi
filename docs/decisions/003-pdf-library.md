# ADR-003: pdfplumber for PDF parsing (not PyMuPDF)

- Status: accepted
- Date: 2026-12-15

## Context

Many official guides and forms are PDFs. Day 6 needs text with page numbers, and tables, from
PDFs that are mostly in Japanese. The plan suggested PyMuPDF plus pdfplumber.

PyMuPDF is licensed AGPL-3.0, or commercially from Artifex. This repository is MIT, and the app
will run as a public web service. Under AGPL, anyone using the service must be able to get the
source of the whole combined program under AGPL. That conflicts with the MIT license.

## Decision

Use **pdfplumber** only (MIT; built on pdfminer.six, MIT, and pypdfium2, Apache-2.0/BSD).

- Text comes from `extract_text_lines()` per page, so every section keeps its page number.
- Tables come from `find_tables()`. Text inside a table area is dropped from the running text,
  so it is not stored twice.
- A PDF that cannot be opened, is encrypted, or has more than 300 pages raises `PdfError`. The
  raw bytes are still stored, as with HTML.
- PDF detection uses the `%PDF-` signature first, because many servers send PDFs as
  `application/octet-stream`.

## Alternatives

- **PyMuPDF + pdfplumber** (the plan): faster text extraction, but AGPL obligations for the
  whole deployed app, or a paid license.
- **pypdf only**: permissive license, but no table detection and weaker layout for Japanese text.
- **OCR (Tesseract)**: only needed for scanned PDFs. Out of scope for now; scanned PDFs produce
  little or no text and are logged.

## Consequences

- The project stays MIT with no copyleft dependency.
- pdfplumber is slower than PyMuPDF. With ~50–100 PDFs a day in a background worker, this
  does not matter.
- Scanned (image-only) PDFs are not readable yet.
