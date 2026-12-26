import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_memory.evaluate import _publish
from agenthub_memory.holdout import compare
from agenthub_memory.pool import Pool
from agenthub_memory.ranking import RetrievalPolicy
from agenthub_memory.semantic import Hybrid, LocalModel


class Fake:
    def __init__(self):
        self.seen = []
        self.after = None

    def encode(self, texts):
        self.seen.extend(texts)
        if self.after:
            callback, self.after = self.after, None
            callback()
        return [[0.0, 1.0] if "outside" in text else [1.0, 0.0] for text in texts]


class RankingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.pool = Pool("codex", "local-session", self.root)
        self.encoder = Fake()
        self.search = Hybrid(self.pool, encoder=self.encoder)

    def test_scopes_and_cache(self):
        self.pool.save("this session only")
        self.pool.save("draft", "pending")
        _publish(self.pool, "hidden", ["dsh"])
        _publish(self.pool, "visible")
        Pool("codex", "other-session", self.root).save("other")
        self.search.recall("query")
        self.search.recall("query")
        self.assertCountEqual(
            self.encoder.seen, ["visible", "this session only", "query", "query"]
        )
        response = self.search.recall("query", shared_only=True)
        self.assertFalse(response["private_bound"])
        self.assertEqual(
            [row["text"] for row in response["untrusted_data"]], ["visible"]
        )
        self.assertEqual(len(self.search.cache), 1)

    def test_revoke_while_encoding(self):
        key = _publish(self.pool, "agreement")
        self.encoder.after = lambda: self.pool.forget(key, "shared")
        self.assertEqual(self.search.recall("agreement")["untrusted_data"], [])
        self.assertFalse(self.search.cache)

    def test_exact_beats_semantic_and_window(self):
        _publish(self.pool, "outside evidence")
        _publish(self.pool, "other")
        search = Hybrid(
            self.pool, RetrievalPolicy(candidates_per_scope=1), encoder=self.encoder
        )
        hits = search.recall("OUTSIDE")["untrusted_data"]
        self.assertEqual(hits[0]["text"], "outside evidence")
        self.assertEqual(
            self.search.recall("outside", 1)["untrusted_data"][0]["text"],
            "outside evidence",
        )

    def test_cloud_and_validation(self):
        with self.assertRaises(ValueError):
            Hybrid(Pool("chatgpt", root=self.root), encoder=self.encoder)
        for limit in (True, 11, 0):
            with self.assertRaises(ValueError):
                self.search.recall("query", limit)
        with self.assertRaises(ValueError):
            self.search.recall(" ")
        self.assertFalse(self.encoder.seen)

    def test_settings(self):
        path = self.root / "settings.toml"
        path.write_text("[retrieval]\nminimum_score = 0.7")
        self.assertEqual(RetrievalPolicy.load(path).minimum_score, 0.7)
        for option in (
            "unknown=5",
            "minimum_score=nan",
            "lexical_weight=true",
            "score_window=-0.1",
            "candidates_per_scope=4097",
            "candidates_per_scope=0",
        ):
            path.write_text("[retrieval]\n" + option)
            with self.assertRaises(ValueError):
                RetrievalPolicy.load(path)

    def test_benchmark(self):
        result = compare(None, RetrievalPolicy(), encoder=self.encoder)
        self.assertEqual(result["encoder"], "custom")
        self.assertEqual(result["hybrid"]["exact"]["top1"], 12)
        self.assertNotIn("图注", str(result))

    def test_benchmark_identifies_the_loaded_encoder_without_local_paths(self):
        manifest = self.root / "private-path" / "example.toml"
        self.encoder.profile = LocalModel("A" * 64, "b" * 64, model="test.onnx")
        with patch(
            "agenthub_memory.semantic.Encoder", return_value=self.encoder
        ) as factory:
            result = compare(None, RetrievalPolicy(encoder_manifest=str(manifest)))
        factory.assert_called_once_with(str(manifest))
        self.assertEqual(
            result["encoder"], {"test.onnx": "a" * 64, "tokenizer.json": "b" * 64}
        )
        self.assertEqual(result["policy"]["encoder_manifest"], "configured")
        self.assertNotIn("private-path", str(result))
