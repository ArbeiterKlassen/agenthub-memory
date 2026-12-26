"""Conservative evidence selection over locally visible notes, never answer generation."""

from __future__ import annotations

import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import evolution, policy
from .pool import clean, connect
from .review import conflict_key, normalized

# A question that asks for a particular kind of value needs that type of evidence.
# These intentionally broad linguistic hints do not assert entailment.
NUMERAL = r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十百千万两半]+)"
NUMBER = (
    r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b|"
    + NUMERAL
    + r"[次个分秒天时年月周米克页遍名人轮期份票小时度本]"
)
UNIT = re.compile(r"(?:多少|几)(毫秒|分钟|小时|千克|毫升|公里|厘米|[本页米克升元件岁])")
QUANTITY = r"多少|几[个次遍种份天号点轮年月时分钟页名人米块克升]|多[大重高远热长久]|上限|下限|\b(?:how (?:many|much|long|far|often)|number of|maximum|minimum|cost|price|size)\b"
TIME = r"几点|日期|星期几|哪天|截止时间|\b(?:what time|which day|deadline|what date)\b"
WHEN = r"\d|[一二三四五六七八九十午晨晚]|周[日天]|星期|早上|夜间|黎明|中午|[ap]m\b|\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|urday)?\b"
ALTERNATIVE = re.compile(
    r"([\u3400-\u9fff]{2})还是([\u3400-\u9fff]{2})|\b(\w+)\s+or\s+(\w+)\b"
)
FOCUS = re.compile(
    r"(?:哪(?:一种|一|些|种|个|几种|几个|项|类|位|套|款|家)|多大)([\u3400-\u9fff]{2,})|"
    r"\b(?:which|what)\s+([a-z][a-z-]+)\b"
)
STOP = frozenset(
    "is are was were do did does can should will would the a kind type about".split()
)


@dataclass(frozen=True)
class EvidencePolicy:
    required: tuple[str, ...] = ()
    typed: bool = True
    focus: bool = True

    def __post_init__(self):
        if type(self.typed) is not bool or type(self.focus) is not bool:
            raise ValueError("typed and focus must be boolean")
        if not isinstance(self.required, tuple) or len(self.required) > 16:
            raise ValueError("expected at most 16 required phrases")
        for phrase in self.required:
            clean(phrase, 80)

    @classmethod
    def load(cls, path: Path | None):
        if path is None:
            return cls()
        with path.open("rb") as stream:
            doc = tomllib.load(stream)
        data = doc.get("evidence")
        if (
            set(doc) != {"evidence"}
            or not isinstance(data, dict)
            or set(data) - {"required", "typed", "focus"}
        ):
            raise ValueError("expected [evidence] with required, typed or focus")
        if not isinstance(data.get("required", []), list):
            raise ValueError("required must be an array")
        return cls(
            tuple(data.get("required", [])),
            data.get("typed", True),
            data.get("focus", True),
        )


def supported(query, text, settings):
    q, fact = normalized(query), normalized(text)
    if any(normalized(t) not in fact for t in settings.required):
        return False
    if q in fact:
        return True
    if settings.typed:
        if re.search(TIME, q) and not re.search(WHEN, fact):
            return False
        if re.search(QUANTITY, q) and not re.search(NUMBER, fact):
            return False
        for unit in UNIT.findall(q):
            if not re.search(NUMERAL + r"\s*" + unit, fact):
                return False
        for match in ALTERNATIVE.finditer(q):
            if not any(term in fact for term in match.groups() if term):
                return False
    if settings.focus:
        for match in FOCUS.finditer(q):
            han, latin = match.groups()
            if latin and latin not in STOP and latin not in fact:
                return False
            if han == "单位" and re.search("秒|米|克|升|赫兹|瓦|单位", fact):
                continue
            if han and han.split("的")[0][:2] not in fact:
                return False
    return True


def value(text):
    return normalized(re.split(r"[:：=]", normalized(text), maxsplit=1)[-1])


def inspect_candidates(pool, result):
    """Check selected IDs and equal keys against all visible notes, including beyond top-k."""
    rows = result["untrusted_data"]
    keys = {key for row in rows if (key := conflict_key(row["text"]))}
    wanted = {(row["id"], row["state"] == "private"): row["text"] for row in rows}
    values = {k: set() for k in keys}
    live = set()
    for scope in ("shared", "private") if result["private_bound"] else ("shared",):
        path = pool.path(scope)
        if not path.exists():
            continue
        with connect(path) as db:
            db.execute("BEGIN")
            where, params = pool._client_filter(db, scope)
            # Do not scan unrelated text when there is no structured field to compare.
            ids = [row["id"] for row in rows]
            marks = ",".join("?" for _ in ids)
            condition = f"n.id IN ({marks})"
            if keys:
                condition += " OR n.text GLOB '*[:：=＝]*'"
            for row in db.execute(
                f"""SELECT n.id,n.text FROM notes n WHERE ({where})
                    AND (expires IS NULL OR expires>?) AND ({condition})""",
                (*params, int(time.time()), *ids),
            ):
                pair = row["id"], scope == "private"
                if wanted.get(pair) == row["text"]:
                    live.add(pair)
                key = conflict_key(row["text"])
                if key in values and len(values[key]) < 2:
                    values[key].add(value(row["text"]))
    if pool.project_scope:
        pool.check()
    if live != set(wanted):
        return "changed"
    if any(len(v) > 1 for v in values.values()):
        return "conflict"
    return "candidate"


def select(pool, recall, query, limit=5, *, shared_only=False, settings=None, matcher=None):
    pool.require_local()
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("limit must be 1..10")
    settings = settings or EvidencePolicy()
    result = recall(query, limit, shared_only=shared_only)
    rows = result["untrusted_data"]
    status = inspect_candidates(pool, result) if rows else "empty"
    selected = []
    if status == "candidate":
        check = matcher or supported
        selected = [r for r in rows if check(query, r["text"], settings)]
        if not selected:
            status = "insufficient"
    return {**result, "untrusted_data": selected, "evidence_status": status}


def adjudicate(pool, keep, keep_token, retire, retire_token):
    """Explicit local owner action. Preserve losing text offline and never broaden access."""
    pool.require_local()
    from .lifecycle import _planned

    if keep == retire or not all(
        isinstance(t, str) and t for t in (keep_token, retire_token)
    ):
        raise ValueError("two different current records and versions required")
    with connect(pool.path("shared")) as db:
        db.execute("BEGIN IMMEDIATE")
        a, b = (evolution.note(db, k, "shared") for k in (keep, retire))
        evolution.verify(pool, db, a, keep_token)
        evolution.verify(pool, db, b, retire_token)
        key = conflict_key(a["text"])
        if (
            not key
            or key != conflict_key(b["text"])
            or value(a["text"]) == value(b["text"])
        ):
            raise ValueError("not a same-key conflict")
        if set(evolution._visible(pool, db, a)) != set(evolution._visible(pool, db, b)):
            raise ValueError("audiences differ; review visibility separately")
        now = int(time.time())
        if _planned(db, now).intersection((keep, retire)):
            raise ValueError("cancel the pending replacement before deciding")
        if (
            policy.exists(db, "cloud_access")
            and db.execute(
                "SELECT 1 FROM cloud_access WHERE id IN (?,?)", (keep, retire)
            ).fetchone()
        ):
            raise ValueError("review cloud grants separately before adjudicating")
        db.execute("UPDATE notes SET expires=? WHERE id=?", (now, retire))
        evolution.log(db, "retire", retire, keep)
        evolution.log(db, "retain", keep, retire)
        return {"kept": keep, "expired": retire}
