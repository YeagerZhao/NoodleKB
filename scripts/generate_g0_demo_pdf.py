"""Recreate the authored PDF fixture; requires ReportLab, not needed for normal checks."""
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.pagesizes import A4

ROOT = Path(__file__).resolve().parents[1]
pdf = ROOT / "evals/fixtures/g0/source/reading-guide.pdf"
pdf.parent.mkdir(parents=True, exist_ok=True)
canvas = Canvas(str(pdf), pagesize=A4, invariant=1)
canvas.setTitle("NoodleKB G0 Reading Guide")
canvas.setAuthor("NoodleKB contributors")
pages = [
    ("Chapter 1 - Document identity",
     ["This guide is an original public test fixture.",
      "Renaming a file does not have to change its identity.",
      "Copying the same bytes creates a separate file.",
      "A content hash detects bytes; it is not a file identity."]),
    ("Chapter 1.1 - Sharing",
     ["Moving a private file does not make it shared.",
      "A file shared only with Agent A must stay hidden from B.",
      "Removing access also requires checking old entry points.",
      "This page states expected behavior, not a passed test."]),
    ("Chapter 2 - Citations",
     ["A citation identifies a source revision and a location.",
      "Extracted text and coordinates also belong to a parse view.",
      "Re-parsing a file must not silently change old citations.",
      "Read the selected revision when checking the evidence."]),
    ("Chapter 2.1 - Notes and edits",
     ["A chapter note can assemble several internal knowledge units.",
      "An external author can submit Markdown with a valid source.",
      "A human edit creates a new note revision.",
      "A generated candidate must not silently overwrite that edit."]),
]
for number, (title, lines) in enumerate(pages, 1):
    canvas.setFont("Helvetica-Bold", 17)
    canvas.drawString(48, 785, title)
    canvas.setFont("Helvetica", 11)
    for index, line in enumerate(lines):
        canvas.drawString(48, 735 - index * 28, line)
    canvas.setFont("Helvetica", 9)
    canvas.drawString(48, 45, f"NoodleKB G0 synthetic fixture | Physical page {number}")
    canvas.showPage()
canvas.save()

print("Recreated authored PDF. Recheck and intentionally update catalog fingerprints if bytes changed.")
