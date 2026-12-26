"""Conservative vetoes for common unsupported answers. No text leaves the caller."""

import re

from .anchors import CODE, codes, versions
from .ranking import normalize

# Explicit requests for a task's status can legitimately match "pending".
_STATUS = re.compile(
    r"进度|状态|进展|是否已|待办|待定|待确认|未确定|过期|作废|撤回|"
    r"(?:哪些|是否|仍是|还是|处于)(?:是|为)?(?:草案|草稿)|"
    r"\b(?:status|progress|pending|withdrawn|obsolete|unconfirmed)\b|"
    r"\b(?:still (?:a )?draft|which drafts|is (?:it|this|that) a draft)\b"
)
_UNRESOLVED = re.compile(
    r"待(?:确认|核实|定|填写|补充|核对|公布|审批)|尚未(?:明确|确定|公布|决定|核实|确认|填写)|"
    r"未(?:知|确认|核实|确定|填写|提供|记录|公布|定(?!义)|决定)|暂无(?:数据|结论|记录|答案)|"
    r"已(?:失效|作废|撤销|撤回|废弃|废止)|仅供讨论|(?:暂定|猜测|草拟|误记|未经确认|已被取代)|"
    r"\b(?:tbd|tbc|unknown|undecided|unconfirmed|unverified|unresolved|"
    r"withdrawn|superseded|retracted|obsolete|outdated|tentative|pending|placeholder|"
    r"not (?:yet )?(?:set|confirmed|decided|specified|known|recorded|available|verified))\b|"
    r"(?:^|[:=])\s*(?:\?+|[-—]+|n/a|none supplied|暂缺|略)?\s*[.。]?$"
)
_PROGRESS = re.compile(
    r"(?:提交|收到|登记|等待|安排|补充)(?:了)?[\u3400-\u9fff]{0,4}(?:申请|讨论|校对|审核|审查|修订)|"
    r"(?:已经?|正在|等待)(?:登记|录入|归档|提交|移交)[^。:=]{0,12}[。.]?$|"
    r"(?:申请|校对|草稿|审核|审查|核查|复核|登记|审批)(?:已|正在|尚在)?(?:中|完成|排队|提交)|"
    r"\b(?:awaiting (?:review|approval)|under review|submitted for|in the queue)\b"
)
_QUESTION = re.compile(
    r"什么|哪个|多少|几[个次遍种份天号点轮年月时分钟页名人米块克升秒本]|哪[里儿天]|"
    r"如何|怎么|谁|为何|为什么|多[大重高远热长久]|[?]|"
    r"\b(?:how|which|who|where|when|what|whose|why)\b"
)

_NUMERAL = r"(?:\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万两半]+)"
_NUMBER = re.compile(
    r"\d+(?:[.,]\d+)*|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand|million|billion)\b|"
    + _NUMERAL
    + r"(?=[次个分秒天时年月周米克页遍名人轮期份票小时度本台岁章册件%])"
)
_QUANTITY = re.compile(
    r"多少|(?<!哪)几(?!何|乎|率|点|时|号|内亚|十|百|千)[\u3400-\u9fff]|多[大重高远热长久]|上限|下限|"
    r"\b(?:how (?:many|much|long|far|often)|number of|maximum|minimum|cost|price|size)\b"
)
_UNIT = re.compile(
    r"(?:多少|几)(毫秒|分钟|小时|千克|公斤|毫升|公里|千米|厘米|毫米|赫兹|平方米|[本页米克升元件岁秒天度人册])"
)
_TIME = re.compile(
    r"几点|日期|星期几|哪天|截止时间|\b(?:what time|which day|deadline|what date)\b"
)
_WHEN = re.compile(
    _NUMERAL + r"\s*(?:[:年月日号点时分]|[ap]\.?m\b)|\d{1,4}[-/]\d{1,2}|"
    r"周[一二三四五六日天]|星期|早上|夜间|黎明|中午|上午|下午|晚上|明早|明天|今天|"
    r"\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|urday)?\b|"
    r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d|"
    r"\b(?:noon|midnight|today|tomorrow|morning|evening)\b"
)
_MONEY = re.compile(
    r"[¥$€£]|(?<=[\d零〇一二三四五六七八九十百千万])元|美元|人民币|英镑|欧元|\b(?:usd|eur|gbp|cny|dollars?|euros?|yuan)\b"
)
_PRICE = re.compile(
    r"费用|价格|多少钱|[票单售]价|成本|预算|\b(?:costs?|price|budget|fee)\b"
)
_FREE = re.compile(
    r"免费|免收费用|不收费|\b(?:free of charge|no charge|no fee|is free)\b"
)
_PERSON = re.compile(r"谁|哪位|\b(?:who|whom|whose)\b")
_PERSON_HINT = re.compile(
    r"由|人[员名]|负责|主管|管理|主编|姓名|组长|作者|保管|签[字署]|导师|老师|先生|女士|团队|"
    r"\b(?:by|owner|manager|author|leader|lead|maintainer|coordinator|team|editor|staff|"
    r"operator|chair|contact|responsible|assigned|named|signed|person)\b"
)
_ALTERNATIVE = re.compile(
    r"([\u3400-\u9fff]{2})还是([\u3400-\u9fff]{2})|\b(\w+)\s+or\s+(\w+)\b"
)
_FOCUS = re.compile(
    r"(?:哪(?:一种|一|些|种|个|几种|几个|项|类|位|套|款|家)|多大)([\u3400-\u9fff]{2,})|"
    r"\b(?:which|what)\s+([a-z][a-z-]+)\b"
)
_STOP = frozenset(
    [
        "is",
        "are",
        "was",
        "were",
        "do",
        "did",
        "does",
        "can",
        "should",
        "will",
        "would",
        "the",
        "a",
        "kind",
        "type",
        "about",
        "time",
        "day",
        "date",
    ]
)
_FIELD = re.compile(
    r"(?:的|,)\s*([\u3400-\u9fff]{2,12}?)(?:是|为|有)?(?:多少|几[个次遍种份天号年月分钟页名人米克升秒本])|"
    r"[,;]\s*([\u3400-\u9fff]{2,12}?)(?:是谁|是哪位|是什么|在哪里|在哪儿)[?.。]?$|"
    r"\b(?:what|which) (?:is|was) (?:the )?([a-z-]+) of\b"
)
# Exclude product codes, issue IDs and version numbers when asking for a quantity.
_INDEX = re.compile(
    r"(?:#|编号|序号|版本|第|\b(?:version|release|issue|id)\s*)\s*\d+(?:\.\d+)*"
)


def _values(q, fact):
    mentioned = codes(q)

    def placeholder(match):
        token = match[0]
        if token in mentioned or re.match(r"[a-z_-]+\d", token):
            return " "
        return token

    return CODE.sub(placeholder, _INDEX.sub(" ", fact))


def _type_error(q, fact):
    # A schedule or a price alone cannot identify a person.
    if (
        _PERSON.search(q)
        and not _PERSON_HINT.search(fact)
        and (_WHEN.search(fact) or _MONEY.search(fact))
    ):
        return "missing_person"
    if _TIME.search(q) or _QUANTITY.search(q) or _PRICE.search(q):
        values = _values(q, fact)
        if _TIME.search(q) and not _WHEN.search(values):
            return "missing_time"
        if (_QUANTITY.search(q) or _PRICE.search(q)) and not (
            _PRICE.search(q) and _FREE.search(fact)
        ):
            if not _NUMBER.search(values):
                return "missing_quantity"
            if _PRICE.search(q) and not (
                _MONEY.search(values) or _PRICE.search(values)
            ):
                return "missing_price"
            if (
                "how many" in q
                and _MONEY.search(values)
                and not _MONEY.search(q)
                and len(_NUMBER.findall(values)) == 1
            ):
                return "missing_quantity"
        for unit in _UNIT.findall(q):
            if not re.search(_NUMERAL + r"\s*" + unit, values):
                return "missing_unit"
    for match in _ALTERNATIVE.finditer(q):
        if not any(term in fact for term in match.groups() if term):
            return "missing_alternative"
    return None


def _missing_focus(q, fact):
    for match in _FOCUS.finditer(q):
        han, latin = match.groups()
        if (
            latin
            and latin not in _STOP
            and not re.search(r"\b" + re.escape(latin) + r"\b", fact)
        ):
            return True
        if han == "单位" and re.search("秒|米|克|升|赫兹|瓦|单位", fact):
            continue
        if han and han.split("的")[0][:2] not in fact:
            return True
    for match in _FIELD.finditer(q):
        field = next(v for v in match.groups() if v)
        if field not in fact:
            return True
    return False


def rejection(query, text, settings):
    """Return one coarse reason. No matched strings or hidden record IDs are disclosed."""
    q, fact = normalize(query), normalize(text)
    if any(normalize(t) not in fact for t in settings.required):
        return "missing_phrase"
    if settings.identifiers and (
        not codes(q) <= codes(fact) or not versions(q) <= versions(fact)
    ):
        return "identifier"
    if settings.assertions:
        if not _STATUS.search(q) and (
            _UNRESOLVED.search(fact) or _PROGRESS.search(fact)
        ):
            return "unconfirmed"
        if fact.endswith("?") or (
            _QUESTION.search(q) and q.rstrip("?") == fact.rstrip("?.。")
        ):
            return "question_only"
    if q in fact and not _QUESTION.search(q):
        return None
    if settings.typed and (issue := _type_error(q, fact)):
        return issue
    if settings.focus and _missing_focus(q, fact):
        return "missing_focus"
    return None
