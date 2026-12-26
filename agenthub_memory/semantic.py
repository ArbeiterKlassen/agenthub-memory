"""Optional offline retrieval. Model and tokenizer files are pinned, no remote inference."""

import hashlib
import sys
from threading import Lock

from .pool import default_root
from .ranking import RetrievalPolicy, TextEncoder, rank

FILES = {
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "model_quantized.onnx": "15b717c382bcB518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc".lower(),
}


class Encoder:
    def __init__(self):
        import numpy as np
        import onnxruntime as ort

        folder = default_root() / "models" / "bge-small-zh-v1.5"
        for name, fp in FILES.items():
            with (folder / name).open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != fp:
                    raise ValueError("unexpected model or tokenizer checksum")
        if (folder / "libs").exists():
            sys.path.append(str(folder / "libs"))
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.enable_padding()
        self.tok.enable_truncation(max_length=256)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.model = ort.InferenceSession(
            str(folder / "model_quantized.onnx"),
            opts,
            providers=["CPUExecutionProvider"],
        )
        self.np = np

    def encode(self, texts):
        np = self.np
        embeddings = []
        for start in range(0, len(texts), 12):
            batch = self.tok.encode_batch(texts[start : start + 12])
            ids = np.asarray([e.ids for e in batch], dtype=np.int64)
            mask = np.asarray([e.attention_mask for e in batch], dtype=np.int64)
            output = self.model.run(
                None,
                {
                    "input_ids": ids,
                    "attention_mask": mask,
                    "token_type_ids": np.zeros_like(ids),
                },
            )[0]
            # Copy only normalized CLS vectors, never the [batch,length,hidden] buffer.
            mat = output[:, 0, :]
            embeddings.extend(
                mat / np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-8)
            )
        return embeddings


class Hybrid:
    def __init__(self, pool, policy=None, *, encoder: TextEncoder | None = None):
        pool.require_local()
        self.pool = pool
        self.policy = policy or RetrievalPolicy()
        self.encoder = Encoder() if encoder is None else encoder
        self.cache = {}
        self.lock = Lock()

    def _visible(self, query, shared_only):
        # Include older FTS matches even when the recency window is small.
        result = self.pool.recall(query, 10, shared_only=shared_only)
        rows = list(result["untrusted_data"])
        scopes = ("shared", "private") if result["private_bound"] else ("shared",)
        for scope in scopes:
            if self.pool.path(scope).exists():
                rows.extend(
                    self.pool.listing(scope, limit=self.policy.candidates_per_scope)
                )
        indexed = {}
        for row in rows:
            if self.pool.project_scope and row["state"] == "shared":
                row["state"] = "project"
            digest = hashlib.sha256(row["text"].encode()).digest()
            indexed[row["state"], row["id"], digest] = row
        return indexed, result["private_bound"]

    def recall(self, query, limit=5, shared_only=False):
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("limit must be 1..10")
        with self.lock:
            rows, bound = self._visible(query, shared_only)
            self.cache = {k: self.cache[k] for k in rows if k in self.cache}
            if not rows:
                return {"untrusted_data": [], "private_bound": bound}
            missing = [k for k in rows if k not in self.cache]
            if missing:
                vectors = self.encoder.encode([rows[k]["text"] for k in missing])
                self.cache.update(dict(zip(missing, vectors, strict=True)))
            (vector,) = self.encoder.encode([query.strip()])
            ordered = rank(query, rows, self.cache, vector, self.policy)
            # Encoding may be slow. Re-read access, expiry and attribution at delivery.
            live, bound = self._visible(query, shared_only)
            self.cache = {k: v for k, v in self.cache.items() if k in live}
            hits = []
            remaining = 3000
            for key in ordered:
                if key in live and len(live[key]["text"]) <= remaining:
                    hits.append(live[key])
                    remaining -= len(live[key]["text"])
                    if len(hits) == limit:
                        break
            if self.pool.project_scope:
                self.pool.check()
            return {"untrusted_data": hits, "private_bound": bound}
