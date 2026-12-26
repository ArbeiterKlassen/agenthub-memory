"""Optional local retrieval. Only trusted, operator-pinned ONNX files are loaded."""

import hashlib
import re
import sys
import tomllib
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock
from time import perf_counter_ns

from .pool import default_root
from .ranking import RetrievalPolicy, TextEncoder, rank
from .vector_cache import VectorCache

FILES = {
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "model_quantized.onnx": "15b717c382bcB518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
}


@dataclass(frozen=True)
class LocalModel:
    model_sha256: str
    tokenizer_sha256: str
    model: str = "model_quantized.onnx"
    tokenizer: str = "tokenizer.json"
    pooling: str = "cls"
    output: str = ""
    query_prefix: str = ""
    document_prefix: str = ""
    max_length: int = 256
    batch_size: int = 12

    def __post_init__(self):
        for name in (self.model, self.tokenizer):
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", name):
                raise ValueError("use local filenames beside the encoder manifest")
        for digest in (self.model_sha256, self.tokenizer_sha256):
            if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
                raise ValueError("expected a SHA-256 digest")
        if self.pooling not in ("cls", "mean", "sentence"):
            raise ValueError("unknown pooling method")
        for n in (self.max_length, self.batch_size):
            if type(n) is not int or n <= 0:
                raise ValueError("expected positive integer length and batch size")
        if not all(
            isinstance(s, str) for s in (self.output, self.query_prefix, self.document_prefix)
        ):
            raise ValueError("expected strings for prefixes and output name")

    @classmethod
    def load(cls, manifest):
        if manifest is None:
            return cls(FILES["model_quantized.onnx"], FILES["tokenizer.json"])
        with Path(manifest).open("rb") as stream:
            data = tomllib.load(stream)
        if set(data) != {"encoder"} or not isinstance(data["encoder"], dict):
            raise ValueError("expected one [encoder] section")
        try:
            return cls(**data["encoder"])
        except TypeError as exc:
            raise ValueError("missing hashes or unknown encoder options") from exc


def _verified(path, digest):
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("expected a local model or tokenizer file")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest.lower():
        raise ValueError("unexpected model or tokenizer checksum")
    return data


def _tokenizer(legacy_libs):
    try:
        from tokenizers import Tokenizer
    except ModuleNotFoundError as error:
        # Legacy built-in installations kept tokenizers in a private libs folder.
        # Custom model folders must never be Python import roots.
        if error.name != "tokenizers" or legacy_libs is None or not legacy_libs.is_dir():
            raise
        path = str(legacy_libs)
        sys.path.append(path)
        try:
            from tokenizers import Tokenizer
        finally:
            sys.path.remove(path)
    return Tokenizer


def _padding(tokenizer):
    """Some XLM tokenizers ship without a padding policy and reserve zero for BOS."""
    for candidate in ("[PAD]", "<pad>"):
        index = tokenizer.token_to_id(candidate)
        if index is not None:
            return {"pad_id": index, "pad_token": candidate}
    return {}


def prepare_batch(tokenizer, max_length, *, legacy_libs=None):
    """Load verified bytes only. Older releases configure a mutable tokenizer,
    while 1.x separates the specification from its compiled implementation.
    """
    factory = _tokenizer(legacy_libs)
    if hasattr(factory, "from_buffer"):
        codec = factory.from_buffer(tokenizer)
        if codec.padding is None:
            codec.enable_padding(**_padding(codec))
        codec.enable_truncation(max_length=max_length)
        return codec.encode_batch

    from tokenizers import Padding, Truncation

    spec = factory.from_str(tokenizer.decode("utf-8"))
    codec = spec.compile()
    return partial(
        codec.encode_batch,
        padding=spec.padding or Padding(**_padding(codec)),
        truncation=Truncation(max_length=max_length),
    )


def integer_inputs(np, batch, names):
    fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
    return {
        key: np.asarray([getattr(e, attr) for e in batch], dtype=np.int64)
        for key, attr in fields.items()
        if key in names
    }


class Encoder:
    def __init__(self, manifest=None):
        import numpy as np
        import onnxruntime as ort

        profile = self.profile = LocalModel.load(manifest)
        folder = (
            default_root() / "models" / "bge-small-zh-v1.5"
            if manifest is None
            else Path(manifest).parent
        )
        tokenizer = _verified(folder / profile.tokenizer, profile.tokenizer_sha256)
        model = _verified(folder / profile.model, profile.model_sha256)
        self._batch = prepare_batch(
            tokenizer, profile.max_length, legacy_libs=folder / "libs" if manifest is None else None
        )
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.model = ort.InferenceSession(model, opts, providers=["CPUExecutionProvider"])
        self.inputs = {spec.name for spec in self.model.get_inputs()}
        if (
            not {"input_ids", "attention_mask"}
            <= self.inputs
            <= {"input_ids", "attention_mask", "token_type_ids"}
        ):
            raise ValueError("unsupported ONNX input names")
        outputs = [spec.name for spec in self.model.get_outputs()]
        self.output = profile.output or outputs[0]
        if self.output not in outputs:
            raise ValueError("unknown ONNX output")
        self.np = np

    def encode_query(self, query):
        return self._encode([query], self.profile.query_prefix)[0]

    def encode(self, texts):
        return self._encode(texts, self.profile.document_prefix)

    def _encode(self, texts, prefix):
        np = self.np
        embeddings = []
        size = self.profile.batch_size
        for start in range(0, len(texts), size):
            batch = self._batch([prefix + text for text in texts[start : start + size]])
            inputs = integer_inputs(np, batch, self.inputs)
            output = self.model.run([self.output], inputs)[0]
            mat = self._pool(output, inputs["attention_mask"])
            embeddings.extend(mat / np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-8))
        return embeddings

    def _pool(self, output, mask):
        np = self.np
        if self.profile.pooling == "sentence":
            if output.ndim != 2 or output.shape[0] != mask.shape[0]:
                raise ValueError("expected [batch, hidden] output")
            return output
        if output.ndim != 3 or output.shape[:2] != mask.shape:
            raise ValueError("expected [batch, sequence, hidden] output")
        if self.profile.pooling == "cls":
            return output[:, 0, :]
        weights = mask[:, :, None].astype(output.dtype)
        return (output * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1)


class Hybrid:
    def __init__(self, pool, policy=None, *, encoder: TextEncoder | None = None, observer=None):
        pool.require_local()
        self.pool = pool
        self.policy = policy or RetrievalPolicy()
        self._encoder = Encoder(self.policy.encoder_manifest) if encoder is None else encoder
        self._binding = self._identity()
        self._vectors = VectorCache()
        self._observer = observer
        self.lock = Lock()

    def _identity(self):
        p = self.pool
        return p.client, p.shared, p.private, p.project_scope

    def _check_binding(self):
        if self._identity() != self._binding:
            raise ValueError("use a new Hybrid instance after changing bindings")
        if self.pool.project_scope:
            self.pool.check()

    @property
    def encoder(self):
        return self._encoder

    @property
    def cache(self):
        """Compatibility view of admitted IDs. Vectors are never exposed."""
        with self.lock:
            return self._vectors.ids()

    def clear_cache(self):
        with self.lock:
            self._vectors.clear()

    def _visible(self, query, shared_only, seeds=()):
        # Include older FTS matches even when the recency window is small.
        result = self.pool.recall(query, 10, shared_only=shared_only)
        rows = list(result["untrusted_data"])
        if seeds:
            from .visibility import refresh

            rows.extend(refresh(self.pool, seeds, shared_only=shared_only))
        scopes = ("shared", "private") if result["private_bound"] else ("shared",)
        for scope in scopes:
            if self.pool.path(scope).exists():
                rows.extend(self.pool.listing(scope, limit=self.policy.candidates_per_scope))
        indexed = {}
        for row in rows:
            if self.pool.project_scope and row["state"] == "shared":
                row["state"] = "project"
            digest = hashlib.sha256(row["text"].encode()).digest()
            indexed[row["state"], row["id"], digest] = row
        return indexed, result["private_bound"]

    def recall(self, query, limit=5, shared_only=False):
        return self.recall_seeded(query, limit, shared_only, seeds=())

    def recall_seeded(self, query, limit, shared_only, *, seeds):
        """Only notes re-read from this pool can be added to the encoder input."""
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("limit must be 1..10")
        if self._observer is None:
            return self._search(query, limit, shared_only, None, seeds)
        start = perf_counter_ns()
        event = {"ok": False}
        try:
            result = self._search(query, limit, shared_only, event, seeds)
            event.update(ok=True, returned=len(result["untrusted_data"]))
            return result
        finally:
            event["elapsed_ns"] = perf_counter_ns() - start
            # Keep diagnostics outside the lock and out of the retrieval response.
            with suppress(Exception):
                self._observer(event)

    def _search(self, query, limit, shared_only, event, seeds):
        with self.lock:
            try:
                self._check_binding()
                rows, bound = self._visible(query, shared_only, seeds)
                if rows:
                    batch = self._vectors.encode(self.encoder, rows, query.strip())
                    ordered = rank(query, rows, batch.documents, batch.query, self.policy)
                    # Access, expiry, text and attribution may change during encoding.
                    live, bound = self._visible(query, shared_only, seeds)
                    self._check_binding()
                    self._vectors.commit(rows, batch.documents, live, self.policy)
                    hits = self._select(ordered, live, limit)
                    cached = batch.hits
                else:
                    self._vectors.clear()
                    hits, cached = [], 0
                if event is not None:
                    event.update(
                        candidates=len(rows),
                        cache_hits=cached,
                        encoded=len(rows) - cached,
                        cache_entries=len(self._vectors),
                        cache_bytes=self._vectors.nbytes,
                    )
                return {"untrusted_data": hits, "private_bound": bound}
            except Exception:
                # A partially failed batch must not contaminate the next request.
                self._vectors.clear()
                raise

    @staticmethod
    def _select(ordered, live, limit):
        hits = []
        remaining = 3000
        for key in ordered:
            if key in live and len(live[key]["text"]) <= remaining:
                hits.append(live[key])
                remaining -= len(live[key]["text"])
                if len(hits) == limit:
                    break
        return hits
