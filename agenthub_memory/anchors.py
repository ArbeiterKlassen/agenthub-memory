"""Discriminators shared by history retrieval and local evidence checks."""

import re

CODE = re.compile(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*")
_FIRST = re.compile(r"(?:最早|起初|最初|原始|第一)(?:的|那)?(?:一|个)?版|初版|首版")
_VERSION = re.compile(
    r"初版|第[一二三四五六七八九十\d]+版|修订版|最终版|终版|\b(?:first|original|second|third|final|revised) (?:release|edition|version)\b"
)


def canonical(text):
    return re.sub(
        r"\b(?:first|original) (edition|release|version)\b",
        r"first \1",
        _FIRST.sub("初版", text),
    )


def versions(text):
    return set(_VERSION.findall(canonical(text)))


def codes(text):
    return {c for c in CODE.findall(text) if any(ch.isdigit() for ch in c)}
