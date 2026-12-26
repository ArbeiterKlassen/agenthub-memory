import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agenthub_memory import encoder_check
from agenthub_memory.evaluate import _publish
from agenthub_memory.pool import Pool
from agenthub_memory.projects import Projects
from agenthub_memory.ranking import RetrievalPolicy
from agenthub_memory.semantic import Hybrid, LocalModel, _verified


class TinyEncoder:
    """A query-specific adapter with mutable document output buffers."""

    def __init__(self):
        self.documents = []
        self.queries = []
        self.vector = [1.0, 0.0]

    def encode(self, texts):
        self.documents.extend(texts)
        return [self.vector for _ in texts]

    def encode_query(self, query):
        self.queries.append(query)
        return [1.0, 0.0]


class CacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pool = Pool("codex", "session-a", self.root)
        self.model = TinyEncoder()
        self.events = []

    def make(self, **options):
        return Hybrid(
            self.pool,
            RetrievalPolicy(**options),
            encoder=self.model,
            observer=self.events.append,
        )

    def test_hot_prefix_is_bounded_even_when_candidates_overflow(self):
        for text in ("云朵", "山岳", "archipelago"):
            _publish(self.pool, text)
        for entries, nbytes, expected in (
            (2, 128, 2),
            (3, 16, 1),
            (0, 32, 0),
            (3, 15, 0),
        ):
            search = self.make(cache_entries=entries, cache_bytes=nbytes)
            cold = search.recall("cloud")
            warm = search.recall("cloud")
            self.assertEqual(cold, warm)
            self.assertEqual(len(warm["untrusted_data"]), 3)
            self.assertEqual(len(search.cache), expected)
            self.assertEqual(self.events[-1]["cache_bytes"], expected * 16)
            self.assertEqual(self.events[-1]["cache_hits"], expected)
            self.assertEqual(self.events[-1]["encoded"], 3 - expected)

    def test_new_records_incremental_and_query_vectors_never_cached(self):
        search = self.make()
        key = _publish(self.pool, "anchor")
        search.recall("harbor")
        _publish(self.pool, "ferry")
        search.recall("harbor")
        self.pool.forget(key, "shared")
        search.recall("harbor")
        self.assertEqual(self.model.documents, ["anchor", "ferry"])
        self.assertEqual(self.model.queries, ["harbor"] * 3)
        self.assertNotIn(key, search.cache)
        search.clear_cache()
        search.recall("harbor")
        self.assertEqual(self.events[-1]["cache_hits"], 0)

    def test_changed_text_cannot_reuse_same_id(self):
        search = self.make()
        key = _publish(self.pool, "archive")
        search.recall("archive")
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.pool.shared)) as db, db:
            db.execute("UPDATE notes SET text=? WHERE id=?", ("catalogue", key))
        search.recall("catalogue")
        self.assertEqual(self.model.documents, ["archive", "catalogue"])
        self.assertEqual(self.events[-1]["cache_hits"], 0)

    def test_isolation_and_cross_session_rebinding(self):
        self.pool.save("only one")
        other = Pool("codex", "session-b", self.root)
        other.save("only two")
        first = self.make()
        first.recall("only")
        second = Hybrid(other, encoder=self.model, observer=self.events.append)
        second.recall("only")
        self.assertEqual(self.events[-1]["cache_hits"], 0)
        self.assertEqual(self.model.documents, ["only one", "only two"])
        self.pool.private = other.private
        with self.assertRaises(ValueError):
            first.recall("only")
        self.assertFalse(first.cache)

    def test_project_revocation_clears_previously_visible_vectors(self):
        projects = Projects(self.root)
        projects.configure(self.root, "demo", ["codex"])
        self.pool = projects.pool("codex", self.root, "project-session")
        self.pool.save("private note")
        search = self.make()
        search.recall("private")
        self.assertTrue(search.cache)
        projects.configure(self.root, "demo", ["dsh"])
        with self.assertRaises(ValueError):
            search.recall("private")
        self.assertFalse(search.cache)

    def test_vector_buffers_detached_and_poisoned_batches_discarded(self):
        search = self.make()
        _publish(self.pool, "mug")
        self.assertTrue(search.recall("cup")["untrusted_data"])
        self.model.vector[:] = [0.0, 1.0]
        self.assertTrue(search.recall("cup")["untrusted_data"])
        _publish(self.pool, "glass")
        for bad in ([float("nan"), 1], [float("inf"), 0], [1], [0, 0], [], [2, 2]):
            self.model.vector = bad
            with self.assertRaises(ValueError):
                search.recall("cup")
            self.assertFalse(search.cache)
            self.assertEqual(set(self.events[-1]), {"ok", "elapsed_ns"})
            self.assertFalse(self.events[-1]["ok"])
        self.model.vector = [1, 0]
        self.assertEqual(len(search.recall("cup")["untrusted_data"]), 2)

    def test_incomplete_encoder_output_rejected(self):
        self.pool.save("record")
        search = self.make()
        with (
            patch.object(self.model, "encode", return_value=[]),
            self.assertRaises(ValueError),
        ):
            search.recall("record")
        self.assertFalse(search.cache)

    def test_observer_has_only_counters_and_cannot_break_search(self):
        self.pool.save("private record")
        search = self.make()
        self.assertEqual(
            search.recall("secret", shared_only=True)["untrusted_data"], []
        )
        search.recall("secret")
        for event in self.events:
            self.assertEqual(
                set(event),
                {
                    "ok",
                    "elapsed_ns",
                    "candidates",
                    "encoded",
                    "cache_hits",
                    "cache_entries",
                    "cache_bytes",
                    "returned",
                },
            )
            self.assertTrue(all(type(v) in (int, bool) for v in event.values()))

        def broken(_):
            raise OSError("telemetry unavailable")

        another = Hybrid(self.pool, encoder=self.model, observer=broken)
        self.assertTrue(another.recall("secret")["untrusted_data"])

    def test_concurrent_requests_encode_each_visible_record_once(self):
        self.pool.save("orchard")
        search = self.make()
        with ThreadPoolExecutor(max_workers=4) as threads:
            results = list(threads.map(search.recall, ["fruit"] * 8))
        self.assertEqual(self.model.documents, ["orchard"])
        self.assertTrue(all(result == results[0] for result in results))


class EncoderTests(unittest.TestCase):
    def test_policy_config(self):
        for options in (
            {"cache_entries": -1},
            {"cache_bytes": True},
            {"cache_entries": 0.5},
            {"encoder_manifest": ""},
        ):
            with self.assertRaises(ValueError):
                RetrievalPolicy(**options)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "policy.toml"
            path.write_text(
                '[retrieval]\nencoder_manifest = "adapter.toml"\ncache_bytes = 0'
            )
            policy = RetrievalPolicy.load(path)
            self.assertEqual(
                Path(policy.encoder_manifest), path.parent / "adapter.toml"
            )
            self.assertEqual(policy.cache_bytes, 0)

    def test_local_manifest_validation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "adapter.toml"
            body = (
                '[encoder]\nmodel_sha256 = "'
                + "a" * 64
                + '"\ntokenizer_sha256 = "'
                + "b" * 64
                + '"\n'
            )
            path.write_text(body + 'pooling = "mean"\nquery_prefix = "query: "')
            self.assertEqual(LocalModel.load(path).query_prefix, "query: ")
            for option in (
                'model="../outside"',
                'pooling="unknown"',
                "batch_size=true",
                "max_length=0",
                'import="some.module"',
                "output=4",
            ):
                path.write_text(body + option)
                with self.assertRaises(ValueError):
                    LocalModel.load(path)
            with self.assertRaises(ValueError):
                _verified(path, "0" * 64)

    def test_probe_does_not_log_backend_exceptions(self):
        self.assertEqual(encoder_check.probe(TinyEncoder())["dimensions"], 2)
        out = io.StringIO()
        with (
            patch.object(
                encoder_check, "Encoder", side_effect=ValueError("private path")
            ),
            redirect_stdout(out),
        ):
            self.assertEqual(encoder_check.main([]), 1)
        self.assertEqual(
            json.loads(out.getvalue()),
            {
                "ok": False,
                "stage": "load",
                "error": "ValueError",
            },
        )
