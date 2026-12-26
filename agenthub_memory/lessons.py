"""Only structured, user-requested project notes. Never inspect conversations."""
from .pool import clean


def render(fields):
    parts = {"title": ("项目经验", 50), "context": ("适用条件", 150),
             "decision": ("做法", 320), "evidence": ("验证依据", 200)}
    if not isinstance(fields, dict) or set(fields) != set(parts):
        raise ValueError("expected title, context, decision and evidence")
    lines = []
    for key, (label, maximum) in parts.items():
        value = clean(fields[key], maximum)
        if len(value.splitlines()) != 1:
            raise ValueError("one line per field")
        lines.append(label + " · " + value if key == "title" else label + "：" + value)
    lines[0] += "："
    return "\n".join(lines)


def structured(text):
    """Recognize only complete, validated four-line entries, including old ones."""
    lines = text.split("\n")
    if len(lines) != 4:
        return False
    fields = dict(title=lines[0].removeprefix("项目经验 · ").removesuffix("："),
                  context=lines[1].removeprefix("适用条件："),
                  decision=lines[2].removeprefix("做法："),
                  evidence=lines[3].removeprefix("验证依据："))
    try:
        return render(fields) == text
    except ValueError:
        return False


def propose(pool, fields):
    if not (hasattr(pool, "projects") or getattr(pool, "project_scope", False)):
        raise ValueError("choose a project first")
    return pool.save(render(fields), "pending")

