import os


class Embedder:
    """fastembed (ONNX, local). Anything with name, dim and embed(texts) can stand in (tests)."""

    def __init__(self, model: str, cache_dir: str | None = None):
        from fastembed import TextEmbedding  # heavy import, kept out of unit tests

        self.name = model
        self.dim = TextEmbedding.get_embedding_size(model)
        self._model = TextEmbedding(model, cache_dir=cache_dir)

    def embed(self, texts: list[str]) -> list[list[float]]:
        # passage_embed = the document side of asymmetric models; queries use query_embed (step 3).
        return [v.tolist() for v in self._model.passage_embed(texts, batch_size=32)]


def load_embedder() -> Embedder:
    return Embedder(
        os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5"),
        os.environ.get("FASTEMBED_CACHE_DIR") or None,
    )
