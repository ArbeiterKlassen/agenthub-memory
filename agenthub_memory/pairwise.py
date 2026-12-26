"""Optional local query/passage scoring. No model resolution or network fallback."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from threading import Lock


@dataclass(frozen=True)
class PairPolicy:
    """Thresholds are raw relevance logits, specific to the chosen model."""

    minimum_logit: float
    logit_window: float | None = None
    candidates: int = 5

    def __post_init__(self):
        if type(self.candidates) is not int or not 1 <= self.candidates <= 10:
            raise ValueError("pair candidates must be in 1..10")
        for value in (self.minimum_logit, self.logit_window):
            if value is not None and (
                type(value) not in (int, float) or not math.isfinite(value)
            ):
                raise ValueError("expected finite relevance logits")
        if self.minimum_logit is None or (
            self.logit_window is not None and self.logit_window < 0
        ):
            raise ValueError("set a minimum logit and a nonnegative optional window")

    def order(self, scores, count):
        """Stable ordering retains upstream rank on a tie. Invalid scores fail closed."""
        values = [float(v) for v in scores]
        if len(values) != count or not all(math.isfinite(v) for v in values):
            raise ValueError("expected one finite logit per passage")
        floor = self.minimum_logit
        if values and self.logit_window is not None:
            floor = max(floor, max(values) - self.logit_window)
        return [
            i
            for i in sorted(range(count), key=lambda i: -values[i])
            if values[i] >= floor
        ]


class PairScorer:
    """One local CPU session per service. Only currently visible original text is scored."""

    def __init__(
        self,
        folder: Path,
        *,
        model: str,
        model_sha256: str,
        tokenizer_sha256: str,
        minimum_logit: float,
        tokenizer: str = "tokenizer.json",
        output: str = "logits",
        max_length: int = 256,
        batch_size: int = 5,
        candidates: int = 5,
        logit_window: float | None = None,
    ):
        from .semantic import LocalModel, _verified, prepare_batch

        self.policy = PairPolicy(minimum_logit, logit_window, candidates)
        profile = LocalModel(
            model_sha256,
            tokenizer_sha256,
            model,
            tokenizer,
            output=output,
            max_length=max_length,
            batch_size=batch_size,
        )
        if not output or not 8 <= max_length <= 4096 or batch_size > 10:
            raise ValueError("invalid output, pair length or batch size")
        vocab = _verified(folder / profile.tokenizer, profile.tokenizer_sha256)
        weights = _verified(folder / profile.model, profile.model_sha256)

        import numpy as np
        import onnxruntime as ort

        self._batch = prepare_batch(vocab, max_length)
        self._np = np
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            weights, options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {item.name for item in self._session.get_inputs()}
        if not {"input_ids", "attention_mask"} <= self._inputs <= {
            "input_ids",
            "attention_mask",
            "token_type_ids",
        } or output not in {item.name for item in self._session.get_outputs()}:
            raise ValueError("unsupported pair model interface")
        self._output = output
        self._size = batch_size
        self._lock = Lock()

    def score(self, query, texts):
        from .semantic import integer_inputs

        if not 1 <= len(texts) <= self.policy.candidates:
            raise ValueError("unexpected number of evidence candidates")
        scores = []
        with self._lock:
            for start in range(0, len(texts), self._size):
                batch = [(query, text) for text in texts[start : start + self._size]]
                inputs = integer_inputs(self._np, self._batch(batch), self._inputs)
                values = self._session.run([self._output], inputs)[0]
                if values.shape not in ((len(batch),), (len(batch), 1)):
                    raise ValueError("expected one scalar logit per pair")
                scores.extend(values.reshape(-1).tolist())
        return scores
