from pathlib import Path

from docx import Document
from pypdf import PdfReader
from selectolax.lexbor import LexborHTMLParser as HTMLParser

# (page, text); page is None for formats without pages.
Section = tuple[int | None, str]

MIME = {
    ".pdf": "application/pdf",
    ".html": "text/html",
    ".htm": "text/html",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
}


def parse(path: Path) -> list[Section]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return [
            (i, t)
            for i, p in enumerate(PdfReader(path).pages, 1)
            if (t := p.extract_text().strip())
        ]
    if ext in (".html", ".htm"):
        tree = HTMLParser(path.read_text(errors="replace"))
        tree.strip_tags(["script", "style", "nav", "footer"])
        text = tree.body.text(separator="\n", strip=True) if tree.body else ""
        return [(None, text)] if text else []
    if ext == ".docx":
        text = "\n".join(p.text for p in Document(path).paragraphs if p.text.strip())
        return [(None, text)] if text else []
    if ext in (".md", ".txt"):
        text = path.read_text(errors="replace").strip()
        return [(None, text)] if text else []
    raise ValueError(f"unsupported file type: {path.name}")
