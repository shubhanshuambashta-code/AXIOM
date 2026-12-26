"""Optional CPU embeddings and reciprocal rank fusion."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Protocol

import numpy as np

from axiom.discovery import Candidate


class Embeddings(Protocol):
    def encode(self, texts: list[str]) -> np.ndarray: ...


class BgeEncoder:
    """Local BGE-small ONNX assets. Startup never downloads a model."""

    def __init__(self, directory: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(directory / "model.onnx"), options,
                                           providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=192)
        self.tokenizer.enable_padding()
        self.inputs = {item.name for item in self.session.get_inputs()}

    def encode(self, texts):
        batch = self.tokenizer.encode_batch(texts)
        features = {
            "input_ids": np.asarray([item.ids for item in batch], dtype=np.int64),
            "attention_mask": np.asarray([item.attention_mask for item in batch], dtype=np.int64),
            "token_type_ids": np.asarray([item.type_ids for item in batch], dtype=np.int64),
        }
        output = self.session.run(None, {key: features[key] for key in self.inputs})[0]
        return output[:, 0, :] if output.ndim == 3 else output


def reciprocal_rank_fusion(rankings: list[list[str]], *, k: int = 60,
                           weights: list[float] | None = None) -> list[str]:
    if k < 1:
        raise ValueError("RRF k must be positive")
    scores: dict[str, float] = {}
    weights = weights if weights is not None else [1.0] * len(rankings)
    for ranking, weight in zip(rankings, weights, strict=True):
        for position, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] = scores.get(key, 0.0) + weight / (k + position)
    return sorted(scores, key=lambda key: -scores[key])


def hybrid_order(query, lexical, semantic, candidates):
    from axiom.ranking import tokenize

    tokens = set(tokenize(query))
    leading = set(tokenize(candidates[lexical[0]].title)) if lexical else set()
    title_coverage = len(tokens & leading) / max(len(tokens), 1)
    if title_coverage < 0.5 and semantic:
        # A top semantic match can rescue queries with little keyword overlap.
        # Preserve lexical tail coverage after the semantic shortlist.
        lexical_head = [url for url in lexical if url in semantic[:5]]
        head = reciprocal_rank_fusion([lexical_head, semantic[:5]], weights=[0.01, 1.0])
        return list(dict.fromkeys([*head, *lexical]))
    return reciprocal_rank_fusion([lexical, semantic[:5]])


def unit_rows(vectors):
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim != 2 or not np.isfinite(vectors).all():
        raise ValueError("Invalid embedding batch")
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)


class SemanticRanker:
    def __init__(self, encoder: Embeddings, *, cache_size: int = 512):
        if cache_size < 1:
            raise ValueError("Expected a positive embedding cache size")
        self.encoder = encoder
        self.cache_size = cache_size
        self.cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self.lock = Lock()
        self.pending = Lock()
        self.executor = ThreadPoolExecutor(max_workers=1)

    def search_bounded(self, query, candidates, *, deadline, private=False):
        if not self.pending.acquire(blocking=False):
            return []
        try:
            future = self.executor.submit(
                self.search, query, candidates, deadline=deadline, private=private
            )
        except RuntimeError:
            self.pending.release()
            return []
        future.add_done_callback(lambda _: self.pending.release())
        try:
            return future.result(timeout=max(0, deadline - monotonic()))
        except (TimeoutError, RuntimeError, ValueError, TypeError):
            return []

    def search(self, query: str, candidates: list[Candidate], *, deadline: float,
               private: bool = False) -> list[str]:
        if not candidates or not self.lock.acquire(blocking=False):
            return []
        try:
            if monotonic() >= deadline:
                return []
            texts = ["\n".join((doc.title, *doc.headings, doc.snippet))[:1200] for doc in candidates]
            vectors = {} if private else {text: self.cache[text] for text in texts if text in self.cache}
            missing = [text for text in dict.fromkeys(texts) if text not in vectors]
            instruction = "Represent this sentence for searching relevant passages: "
            encoded = unit_rows(self.encoder.encode([instruction + query[:1000], *missing]))
            if monotonic() >= deadline or len(encoded) != len(missing) + 1:
                return []
            vectors.update(zip(missing, encoded[1:]))
            if not private:
                for key in texts:
                    self.cache[key] = vectors[key]
                    self.cache.move_to_end(key)
                while len(self.cache) > self.cache_size:
                    self.cache.popitem(last=False)
            scores = np.stack([vectors[text] for text in texts]) @ encoded[0]
            return [candidates[idx].url for idx in np.argsort(-scores, kind="stable")]
        finally:
            self.lock.release()
