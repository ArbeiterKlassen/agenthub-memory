"""Tokenizer API contracts. The live smoke test uses only an in-memory WordLevel vocabulary."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub_memory import semantic


class TokenizerAPI(unittest.TestCase):
    def test_mutable_codec_preserves_declared_padding(self):
        codec = Mock(padding={"pad_id": 3})
        factory = SimpleNamespace(from_buffer=Mock(return_value=codec))
        with patch.object(semantic, "_tokenizer", return_value=factory):
            encode = semantic.prepare_batch(b"verified", 64)
        factory.from_buffer.assert_called_once_with(b"verified")
        codec.enable_padding.assert_not_called()
        codec.enable_truncation.assert_called_once_with(max_length=64)
        encode(["one"])
        codec.encode_batch.assert_called_once_with(["one"])

    def test_compiled_codec_passes_padding_and_truncation_per_call(self):
        codec = Mock()
        codec.token_to_id.side_effect = lambda t: 1 if t == "<pad>" else None
        spec = Mock(padding=None)
        spec.compile.return_value = codec
        factory = SimpleNamespace(from_str=Mock(return_value=spec))
        module = SimpleNamespace(Tokenizer=factory, Padding=Mock(), Truncation=Mock())
        with patch.dict(sys.modules, tokenizers=module):
            encode = semantic.prepare_batch(b"verified", 32)
        factory.from_str.assert_called_once_with("verified")
        module.Padding.assert_called_once_with(pad_id=1, pad_token="<pad>")
        module.Truncation.assert_called_once_with(max_length=32)
        batch = [("question", "answer")]
        encode(batch)
        codec.encode_batch.assert_called_once_with(
            batch,
            padding=module.Padding.return_value,
            truncation=module.Truncation.return_value,
        )

    def test_load_error_cannot_change_import_roots(self):
        initial = list(sys.path)
        with (
            patch.dict(sys.modules, tokenizers=None),
            self.assertRaises(ModuleNotFoundError),
        ):
            semantic.prepare_batch(b"invalid", 32)
        self.assertEqual(sys.path, initial)


def installed():
    import tokenizers

    data = {
        "version": "1.0",
        "truncation": None,
        "padding": None,
        "added_tokens": [],
        "normalizer": None,
        "pre_tokenizer": {"type": "Whitespace"},
        "post_processor": None,
        "decoder": None,
        "model": {
            "type": "WordLevel",
            "vocab": {"[UNK]": 0, "<pad>": 1, "red": 2, "blue": 3, "纸": 4},
            "unk_token": "[UNK]",
        },
    }
    encode = semantic.prepare_batch(json.dumps(data, ensure_ascii=False).encode(), 4)
    for batch in (
        ["red blue red blue red", "纸"],
        [("red blue", "red blue"), ("纸", "blue")],
    ):
        encoded = encode(batch)
        length = 2 if isinstance(batch[0], tuple) else 1
        if (
            list(encoded[0].ids) != [2, 3, 2, 3]
            or list(encoded[0].attention_mask) != [1] * 4
        ):
            raise AssertionError("incorrect truncation or token IDs")
        if list(encoded[1].ids) != [4, 3][:length] + [1] * (4 - length):
            raise AssertionError("incorrect padding")
        if list(encoded[1].attention_mask) != [1] * length + [0] * (4 - length):
            raise AssertionError("incorrect attention mask")
    print("PASS tokenizers", tokenizers.__version__, "single and paired inputs")


if __name__ == "__main__":
    if sys.argv[1:] == ["--installed"]:
        installed()
    else:
        unittest.main()
