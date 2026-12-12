def chunk(text: str, size: int = 1000, overlap: int = 150) -> list[str]:
    """Split on paragraphs, packing up to `size` chars; oversized paragraphs are hard-cut with overlap."""
    assert 0 <= overlap < size
    out: list[str] = []
    buf = ""
    for para in (p.strip() for p in text.split("\n\n")):
        if not para:
            continue
        if buf and len(buf) + len(para) + 2 > size:
            out.append(buf)
            buf = ""
        if (
            len(para) > size
        ):  # shortcut: char-based cut, may split mid-word; upgrade to sentence split if quality matters
            step = size - overlap
            pieces = [para[i : i + size] for i in range(0, len(para), step)]
            out.extend(pieces[:-1])
            buf = pieces[-1]
        else:
            buf = f"{buf}\n\n{para}" if buf else para
    if buf:
        out.append(buf)
    return out
