"""Check the self-contained comparison page against fresh synthetic results, offline."""

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "docs/evaluation.html").as_uri()


def report(*flags):
    return json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-B",
                "-I",
                "-X",
                "utf8",
                "tests/evidence_suite.py",
                "--json",
                *flags,
            ],
            cwd=ROOT,
            timeout=120,
        )
    )


def upload(page, position, data, ok=True):
    slot = page.locator(".slot").nth(position)
    if slot.locator(".clear").is_visible():
        slot.locator(".clear").click()
    label = "not-for-display"
    slot.locator("input").set_input_files(
        {
            "name": label + ".json",
            "mimeType": "application/json",
            "buffer": data if isinstance(data, bytes) else json.dumps(data).encode(),
        }
    )
    expect(slot.locator(".clear")).to_be_visible()
    expect(slot.locator(".state.ok")).to_have_count(int(ok))
    assert label not in page.content() and not slot.locator("input").input_value()
    if not ok:
        assert not page.locator(".delta").count()


def check(page, a, b):
    errors, unexpected = [], []
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.on(
        "request",
        lambda r: unexpected.append(r.resource_type) if r.url != PAGE else None,
    )
    page.goto(PAGE)
    upload(page, 0, a)
    upload(page, 1, b)
    for split in ("primary", "cross"):
        page.locator(f'#split button[value="{split}"]').click()
        for lang in ("all", "zh", "en"):
            page.locator(f'#lang button[value="{lang}"]').click()
            cells = page.locator(".plot > table tbody").evaluate_all(
                "ts => ts.map(t => [...t.rows].map(r => [...r.cells].slice(1).map(c => Number(c.textContent))))"
            )
            for i, (kind, fields) in enumerate(
                (
                    (
                        "positive",
                        (
                            "top1",
                            "unsupported_first",
                            "empty",
                            "top3",
                            "correct_plus_trap",
                            "correct_no_trap",
                        ),
                    ),
                    ("negative", ("empty", "returned", "trap_first", "trap_any")),
                )
            ):
                parts = (a["summary"][split], b["summary"][split])
                left, right = (
                    (s["all"] if lang == "all" else s["lang"][lang])[kind]
                    for s in parts
                )
                assert cells[i] == [
                    [left[k], right[k], right[k] - left[k]] for k in fields
                ]
    for width in (320, 768, 1280):
        page.set_viewport_size({"width": width, "height": 920})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    corrupt = copy.deepcopy(b)
    corrupt["summary"]["primary"]["all"]["positive"]["top1"] += 1
    uncontrolled = copy.deepcopy(b)
    uncontrolled["visibility"]["found_before"]["own"] = False
    uncontrolled["visibility"]["all_controls"] = False
    for damaged in (
        corrupt,
        uncontrolled,
        b"{}",
        b"x" * 65537,
        {**b, "fixture_sha256": "0" * 64},
        b'{"limit":3,' + json.dumps(b).encode()[1:],
    ):
        upload(page, 1, damaged, ok=False)
    page.reload()
    expect(page.locator("#results")).not_to_be_visible()
    assert not errors and not unexpected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", help="e.g. msedge or chrome")
    args = parser.parse_args()
    a, b = report("--raw"), report()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel)
        try:
            page = browser.new_page(offline=True, service_workers="block")
            check(page, a, b)
            print(
                "PASS offline comparison, 6 result slices, 3 widths, 6 rejected reports"
            )
        finally:
            browser.close()


if __name__ == "__main__":
    main()
