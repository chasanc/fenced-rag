"""Vercel build step for the api service (see [tool.vercel.scripts] in pyproject.toml).

The service root is backend/, so the repo-level sources/ is outside the function bundle. Copy it in and
download the embedding model next to the code, so the function needs no network or writable disk at runtime.
"""

import shutil
from pathlib import Path

here = Path(__file__).resolve().parent

sources = here.parent / "sources"
if sources.is_dir():
    shutil.copytree(sources, here / "sources", dirs_exist_ok=True)
else:
    print(f"warning: {sources} not found, /api/documents will have nothing to serve")

from app.ingest.embed import load_embedder  # noqa: E402 (needs the installed deps)
import os  # noqa: E402

os.environ["FASTEMBED_CACHE_DIR"] = str(here / "fastembed_cache")
load_embedder()  # downloads the model into fastembed_cache/
print("model cached in", os.environ["FASTEMBED_CACHE_DIR"])

# The Hugging Face cache is symlinks plus lock files; the Vercel bundler hits ENOENT on dangling ones.
# Turn every symlink into a real file and drop the leftovers (locks, blobs/): the runtime only reads the files.
cache = here / "fastembed_cache"
shutil.rmtree(cache / ".locks", ignore_errors=True)
for p in [p for p in cache.rglob("*") if p.is_symlink()]:
    target = p.resolve()
    p.unlink()
    if target.is_file():
        shutil.copy2(target, p)
for d in [*cache.glob("models--*/blobs"), cache / "blobs"]:
    shutil.rmtree(d, ignore_errors=True)
