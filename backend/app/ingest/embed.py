import os

# fastembed does not add these itself (its query_embed/passage_embed are plain embed for e5 models),
# yet e5 vectors are only comparable when queries and passages carry them.
PREFIXES = {"e5": ("query: ", "passage: ")}


def prefixes_for(model: str) -> tuple[str, str]:
    return next((p for key, p in PREFIXES.items() if key in model.lower()), ("", ""))


class Embedder:
    """fastembed (ONNX, local). Anything with name, dim and embed(texts) can stand in (tests)."""

    def __init__(self, model: str, cache_dir: str | None = None):
        from fastembed import TextEmbedding  # heavy import, kept out of unit tests

        self.name = model
        self.dim = TextEmbedding.get_embedding_size(model)
        # EMBED_CUDA=1 needs fastembed-gpu (a different package from fastembed); see .env.example.
        cuda = os.environ.get("EMBED_CUDA") == "1"
        self._model = TextEmbedding(model, cache_dir=cache_dir, cuda=cuda)
        if cuda:  # onnxruntime falls back to the CPU silently, so say what we got
            print("embedder providers:", self._model.model.model.get_providers())  # type: ignore[attr-defined]  # not declared by fastembed's base class
        self._query_prefix, self._passage_prefix = prefixes_for(model)

    def embed(self, texts: list[str]) -> list[list[float]]:
        # passage_embed = the document side of asymmetric models; queries use embed_query.
        texts = [self._passage_prefix + t for t in texts]
        return [v.tolist() for v in self._model.passage_embed(texts, batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.query_embed(self._query_prefix + text))).tolist()


def load_embedder() -> Embedder:
    return Embedder(
        os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5"),
        os.environ.get("FASTEMBED_CACHE_DIR") or None,
    )
