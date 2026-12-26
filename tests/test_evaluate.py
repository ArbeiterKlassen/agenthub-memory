"""Quality numbers are synthetic diagnostics, not claims about production data."""

import json
import unittest
from unittest.mock import patch

from agenthub_memory import evaluate
from agenthub_memory.pool import Pool


class Quality(unittest.TestCase):
    def test_controls_counts_and_reproducibility(self):
        report = evaluate.evaluate()
        self.assertEqual(evaluate.evaluate(), report)
        self.assertTrue(report["controls_passed"])
        self.assertEqual(report["scope"], "temporary_synthetic")
        self.assertEqual(report["visibility"], dict(checks=24, failed=[]))
        for kind in ("exact", "paraphrase"):
            group = report["positives"][kind]
            self.assertEqual(group["queries"], len(evaluate.CASES))
            self.assertEqual(group["found"], sum(k > 0 for k in group["ranks"].values()))
            self.assertGreaterEqual(group["found"], group["top1"])
        for kind, samples in evaluate.NEGATIVES.items():
            group = report["negatives"][kind]
            self.assertEqual(group["queries"], len(samples))
            self.assertEqual(group["false_hits"], len(group["cases"]))
        thresholds = report["what_if_top3"]
        for key in ("exact_found", "paraphrase_found", "unrelated_false_hits", "overlap_false_hits"):
            values = [row[key] for row in thresholds]
            self.assertEqual(values, sorted(values, reverse=True))
        self.assertEqual(thresholds[0]["paraphrase_found"], report["positives"]["paraphrase"]["found"])
        self.assertEqual(thresholds[0]["overlap_false_hits"], report["negatives"]["overlap"]["false_hits"])

    def test_injected_leak_fails_without_exposing_payload(self):
        original = Pool.recall

        def leak(self, query, *args, **kwargs):
            result = original(self, query, *args, **kwargs)
            if query == "draftmarker":
                result["untrusted_data"].append(dict(id="forged", text="DO_NOT_DISPLAY"))
            return result

        with patch.object(Pool, "recall", leak):
            report = evaluate.evaluate()
        self.assertFalse(report["controls_passed"])
        self.assertFalse(report["controls"]["visibility"])
        self.assertIn("pending", report["visibility"]["failed"])
        self.assertNotIn("DO_NOT_DISPLAY", json.dumps(report))
