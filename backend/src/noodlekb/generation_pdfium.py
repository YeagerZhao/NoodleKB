"""Keep native PDFium operations exclusive across HTTP and generation workers."""
from contextlib import closing, contextmanager
from threading import Lock

_pdfium_lock = Lock()


@contextmanager
def open_pdf_document(data: bytes):
    import pypdfium2

    # PDFium is process-global, even for different documents. Close all native
    # handles before another thread can open its document.
    with _pdfium_lock, closing(pypdfium2.PdfDocument(data)) as document:
        yield document
