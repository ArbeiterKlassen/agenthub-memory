"""Verify local MiniLM assets and emit operator-controlled retrieval presets.

No downloads, database access or model imports. See docs/polyglot.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import stat
from dataclasses import dataclass
from pathlib import Path

_REPOSITORY = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"


@dataclass(frozen=True)
class _Artifact:
    source: str
    size: int
    sha256: str

    @property
    def name(self):
        return Path(self.source).name


_TOKENIZER = _Artifact(
    "tokenizer.json",
    9081518,
    "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
)
_MODEL = _Artifact(
    "onnx/model_quint8_avx2.onnx",
    118453870,
    "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f",
)


def files():
    """Give the operator pinned public URLs without fetching any of them."""
    return {
        "repository": _REPOSITORY,
        "revision": _REVISION,
        "license": "Apache-2.0",
        "files": [
            {
                "name": item.name,
                "bytes": item.size,
                "sha256": item.sha256,
                "url": f"https://huggingface.co/{_REPOSITORY}/resolve/{_REVISION}/{item.source}",
            }
            for item in (_TOKENIZER, _MODEL)
        ],
    }


def _regular(path: Path, *, directory=False):
    info = path.lstat()
    linked = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if linked or not expected(info.st_mode):
        raise ValueError("use a regular file or directory, not a link")
    return info.st_size


def _verify(path: Path, expected: _Artifact):
    if _regular(path) != expected.size:
        raise ValueError(f"{expected.name} size mismatch")
    digest = hashlib.sha256()
    remaining = expected.size
    with path.open("rb") as stream:
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError(f"{expected.name} truncated")
            remaining -= len(chunk)
            digest.update(chunk)
        if stream.read(1) or digest.hexdigest() != expected.sha256:
            raise ValueError(f"{expected.name} checksum mismatch")


def _presets(wide):
    # The model card uses mean pooling without a query or passage prefix.
    encoder = f'''[encoder]
tokenizer_sha256 = "{_TOKENIZER.sha256}"
model_sha256 = "{_MODEL.sha256}"
model = "{_MODEL.name}"
pooling = "mean"
query_prefix = ""
document_prefix = ""
max_length = 128
batch_size = 8
'''
    retrieval = """[retrieval]
encoder_manifest = "encoder.toml"
minimum_score = {minimum}
lexical_weight = {weight}
score_window = {window}
"""
    history = """[history]
minimum_coverage = 0.8
semantic_weight = 1.0
"""
    configs = {
        "encoder.toml": encoder,
        "retrieval.toml": retrieval.format(minimum=0.50, weight=0.03, window=0.08),
        "history.toml": history,
    }
    if wide:
        configs["retrieval-wide.toml"] = retrieval.format(
            minimum=0.35, weight=0.10, window=0.09
        )
    return configs


def prepare(folder: Path, *, wide=False):
    """Check all inputs and conflicts before creating any files. Never overwrite."""
    if type(wide) is not bool:
        raise TypeError("wide must be boolean")
    folder = Path(folder)
    if str(folder.absolute()).startswith(("\\\\", "//")):
        raise ValueError("use a local model directory")
    _regular(folder, directory=True)
    for artifact in (_TOKENIZER, _MODEL):
        _verify(folder / artifact.name, artifact)
    pending = {}
    unchanged = []
    for name, config in _presets(wide).items():
        path = folder / name
        try:
            size = _regular(path)
        except FileNotFoundError:
            pending[path] = config.encode()
            continue
        if size <= 4096:
            with path.open("rb") as stream:
                if stream.read(4097).replace(b"\r\n", b"\n") == config.encode():
                    unchanged.append(name)
                    continue
        raise ValueError(f"{name} already contains different settings")
    for path, data in pending.items():
        with path.open("xb") as stream:
            stream.write(data)
    return {
        "verified": [_TOKENIZER.name, _MODEL.name],
        "created": [p.name for p in pending],
        "unchanged": unchanged,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("files", help="show the pinned model and tokenizer URLs and hashes")
    create = sub.add_parser("prepare", help="verify local files and write preset TOML")
    create.add_argument("folder", type=Path)
    create.add_argument(
        "--wide", action="store_true", help="also emit a higher-recall preset"
    )
    args = parser.parse_args(argv)
    try:
        result = (
            files() if args.action == "files" else prepare(args.folder, wide=args.wide)
        )
    except ValueError as exc:
        # Application errors refer only to the preset's public filenames.
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    except OSError as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__}))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
