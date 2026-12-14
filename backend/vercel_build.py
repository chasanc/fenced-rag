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

# Hugging Face leaves download lock files behind; the bundler hits ENOENT on them and the runtime does not need them.
shutil.rmtree(here / "fastembed_cache" / ".locks", ignore_errors=True)
