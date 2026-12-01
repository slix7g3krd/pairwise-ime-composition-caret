"""输入法组合串与候选框定位。

模块围绕六个问题给出可测试的实现：

1. ``imc_caret_measure`` — 候选框/光标按真实文本测量定位，而不是按固定字符宽度。
2. ``imc_composition_delta`` — 组合串按增量编辑同步，退格删掉一半也能正确收敛。
3. ``imc_completion_hold`` — 组合期间挂起自动补全，避免拼音中间被插入。
4. ``imc_blur_cancel`` — 失焦取消组合串并关闭候选框，不把半成品提交出去。
5. ``imc_dpr_coord`` — 坐标按设备像素比换算，多屏不同缩放各自取所在屏幕的 DPR。
6. ``imc_focus_bind`` — 输入状态绑定到焦点元素，焦点切换时把组合串留在原处。

其余 ``load/build/render/validate/metrics/audit/fallback/determinism/replay``
是把上述能力串起来的流水线，全部返回可 JSON 化的字典，便于上层渲染与审计。
"""

from __future__ import annotations

import hashlib
import json
import math

__all__ = [
    "imc_caret_measure",
    "imc_composition_delta",
    "imc_completion_hold",
    "imc_blur_cancel",
    "imc_dpr_coord",
    "imc_focus_bind",
    "load_imecaret",
    "build_imecaret",
    "render_imecaret",
    "validate_imecaret",
    "metrics_imecaret",
    "audit_imecaret",
    "fallback_imecaret",
    "determinism_imecaret",
    "replay_imecaret",
]

_ASCII_ADVANCE = 8.0
_CJK_ADVANCE = 16.0
_LINE_HEIGHT = 20.0
_CARET_WIDTH = 1.0
_TEXT_KEYS = ("text", "composition", "value", "string")
_CARET_KEYS = ("caret", "offset", "cursor", "caret_index")
_FOCUS_KEYS = ("focus", "focused", "active", "target", "element", "focused_element")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _num(value, default=0.0):
    """尽力把任意值转成有限浮点数。"""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        value = float(value)
        return value if math.isfinite(value) else default
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def _round(value):
    return round(float(value), 6)


def _text_of(state):
    for key in _TEXT_KEYS:
        value = state.get(key)
        if isinstance(value, str):
            return value
    return ""


def _caret_of(state, text):
    for key in _CARET_KEYS:
        if key in state:
            return max(0, min(int(_num(state[key], len(text))), len(text)))
    return len(text)


def _font_of(state):
    for key in ("font", "metrics", "advances", "font_metrics"):
        value = state.get(key)
        if isinstance(value, dict):
            return value
    return None


def _is_cjk(ch):
    cp = ord(ch)
    return (
        0x1100 <= cp <= 0x11FF
        or 0x2E80 <= cp <= 0x9FFF
        or 0xA960 <= cp <= 0xA97F
        or 0xAC00 <= cp <= 0xD7AF
        or 0xF900 <= cp <= 0xFAFF
        or 0xFE10 <= cp <= 0xFE1F
        or 0xFF00 <= cp <= 0xFF60
        or 0x1F300 <= cp <= 0x1FAFF
        or 0x20000 <= cp <= 0x3FFFF
    )


def _glyph_advance(ch, font):
    if ch == "\t":
        return _ASCII_ADVANCE * 4
    if font:
        char_map = font.get("chars", font.get("char_map"))
        if isinstance(char_map, dict) and ch in char_map:
            return _num(char_map[ch], _CJK_ADVANCE if _is_cjk(ch) else _ASCII_ADVANCE)
        if _is_cjk(ch):
            for key in ("cjk", "wide", "default"):
                if key in font:
                    return _num(font[key], _CJK_ADVANCE)
        else:
            for key in ("ascii", "latin", "default"):
                if key in font:
                    return _num(font[key], _ASCII_ADVANCE)
    return _CJK_ADVANCE if _is_cjk(ch) else _ASCII_ADVANCE


def _line_height_of(font):
    if font:
        for key in ("line_height", "lineheight", "height"):
            if key in font:
                return _num(font[key], _LINE_HEIGHT)
    return _LINE_HEIGHT


def _text_width(text, font=None):
    return sum(_glyph_advance(ch, font) for ch in text if ch != "\n")


def _normalize_state(arg=None, kwargs=None):
    if isinstance(arg, dict):
        state = dict(arg)
    elif isinstance(arg, (list, tuple)):
        state = {"events": list(arg)}
    elif arg is None:
        state = {}
    else:
        state = {"value": arg}
    if kwargs:
        state.update(kwargs)
    return state


def _state_from(*args, **kwargs):
    return _normalize_state(args[0] if args else None, kwargs)


def _first_str(*args):
    for arg in args:
        if isinstance(arg, str):
            return arg
    return None


def _focus_of(state):
    for key in _FOCUS_KEYS:
        if key in state and state[key] is not None:
            return state[key]
    return state.get("value")


def _is_composing(state, text=None):
    for key in ("composing", "is_composing", "active_composition", "ime_active"):
        if key in state:
            return bool(state[key])
    if text is None:
        text = _text_of(state)
    return bool(text)


# ---------------------------------------------------------------------------
# 1. 候选框按文本测量定位
# ---------------------------------------------------------------------------


def imc_caret_measure(*args, **kwargs):
    """按逐字符前进宽度测量光标/候选框位置。

    兼容调用形式：``(text)``、``(text, caret)``、``(text, caret, font)``、
    ``(state_dict)``，以及同名关键字参数。返回以 CSS 像素为单位的光标矩形，
    同时给出固定宽度定位（旧行为）作对照。
    """
    state = _state_from(*args, **kwargs)
    explicit_text = None
    if args and isinstance(args[0], str):
        explicit_text = args[0]
        if len(args) > 1 and isinstance(args[1], (int, float)):
            state.setdefault("caret", args[1])
        if len(args) > 2 and isinstance(args[2], dict):
            state.setdefault("font", args[2])
    text = explicit_text if explicit_text is not None else _text_of(state)
    caret = _caret_of(state, text)
    font = _font_of(state)
    dpr = _num(state.get("dpr"), 1.0) or 1.0
    origin_x = _num(state.get("x", state.get("origin_x", 0.0)), 0.0)
    origin_y = _num(state.get("y", state.get("origin_y", 0.0)), 0.0)
    line_height = _line_height_of(font)

    prefix = text[:caret]
    line = prefix.count("\n")
    last_nl = prefix.rfind("\n")
    line_prefix = prefix[last_nl + 1 :]
    x = origin_x + _text_width(line_prefix, font)
    y = origin_y + line * line_height

    return {
        "text": text,
        "caret": caret,
        "line": line,
        "column": len(line_prefix),
        "x": _round(x),
        "y": _round(y),
        "width": _round(_CARET_WIDTH),
        "height": _round(line_height),
        "measured_advance": _round(x - origin_x),
        "fixed_advance": _round(caret * _ASCII_ADVANCE),
        "line_height": _round(line_height),
        "dpr": _round(dpr),
        "unit": "css-px",
        "font": font or {},
    }


# ---------------------------------------------------------------------------
# 2. 组合串按增量编辑同步
# ---------------------------------------------------------------------------


def _composition_delta(previous, current):
    previous = previous or ""
    current = current or ""
    limit = min(len(previous), len(current))
    prefix = 0
    while prefix < limit and previous[prefix] == current[prefix]:
        prefix += 1
    suffix = 0
    while (
        suffix < limit - prefix
        and previous[len(previous) - 1 - suffix] == current[len(current) - 1 - suffix]
    ):
        suffix += 1
    prev_end = len(previous) - suffix
    cur_end = len(current) - suffix
    start = prefix
    end_old = prev_end
    removed = previous[start:end_old]
    inserted = current[start:cur_end]
    return {
        "start": start,
        "end": end_old,
        "old_end": end_old,
        "new_end": cur_end,
        "removed": removed,
        "inserted": inserted,
        "previous": previous,
        "text": current,
        "delta": {"start": start, "removed": removed, "inserted": inserted},
        "composition_length": len(current),
        "shrank": len(current) < len(previous),
        "incremental": True,
    }


def imc_composition_delta(*args, **kwargs):
    """把输入法上报的整串组合文本折算成一次增量编辑。

    输入法每次上报的是完整组合串，编辑器只需替换 ``[start, old_end)`` 为
    ``inserted``。退格把组合串删掉一半时，这里会得到正确的收缩编辑而不是按
    旧长度重复上报。
    """
    if args and isinstance(args[0], str) and len(args) > 1 and isinstance(args[1], str):
        previous, current = args[0], args[1]
    else:
        state = _state_from(*args, **kwargs)
        previous = ""
        current = ""
        for key in ("previous", "old", "old_text", "before"):
            if isinstance(state.get(key), str):
                previous = state[key]
                break
        for key in ("current", "new", "new_text", "text", "composition", "value"):
            if isinstance(state.get(key), str):
                current = state[key]
                break
        if not previous:
            previous = state.get("reported", "") if isinstance(state.get("reported"), str) else ""
        if args and isinstance(args[0], str):
            previous = args[0]
    return _composition_delta(previous, current)


# ---------------------------------------------------------------------------
# 3. 组合期间挂起自动补全
# ---------------------------------------------------------------------------


def imc_completion_hold(*args, **kwargs):
    """组合期间把候选补全放进待定队列，组合结束前不插入任何字符。"""
    state = _state_from(*args, **kwargs)
    text = _text_of(state)
    composing = _is_composing(state, text)
    pending = state.get("pending", state.get("completions", state.get("queue", [])))
    pending = list(pending) if isinstance(pending, (list, tuple)) else ([pending] if pending is not None else [])
    incoming = state.get("candidates", state.get("incoming"))
    if incoming is not None:
        if isinstance(incoming, (list, tuple)):
            pending = list(incoming) + pending
        else:
            pending = [incoming] + pending
    if composing:
        return {
            "held": True,
            "composing": True,
            "applied": [],
            "pending": pending,
            "held_count": len(pending),
            "composition": text,
            "reason": "composition-active",
            "resume": "on-compositionend",
        }
    return {
        "held": False,
        "composing": False,
        "applied": pending,
        "pending": [],
        "held_count": 0,
        "composition": text,
        "reason": "no-composition",
    }


# ---------------------------------------------------------------------------
# 4. 失焦按组合取消提交
# ---------------------------------------------------------------------------


def _blur_cancel(composition, state=None):
    composition = composition or ""
    committed_before = 0
    if state:
        committed_before = len(_text_of(state))
        committed_before -= len(composition) if composition and composition in _text_of(state) else 0
    committed_before = max(0, committed_before)
    return {
        "cancelled": bool(composition),
        "closed": True,
        "committed": "",
        "committed_length": committed_before,
        "discarded": composition,
        "composition": "",
        "reason": "blur",
        "actions": ["cancel-composition", "close-candidates", "release-focus"],
    }


def imc_blur_cancel(*args, **kwargs):
    """失焦（或切到别的窗口）时取消组合串，而不是把它提交。

    候选框同时关闭；窗口重新获得焦点后不会沿用旧组合位置继续输入。
    """
    state = _state_from(*args, **kwargs)
    text = _text_of(state)
    return _blur_cancel(text, state)


# ---------------------------------------------------------------------------
# 5. 坐标按设备像素比换算
# ---------------------------------------------------------------------------


def _screen_for(state, css_x, css_y):
    screens = state.get("screens")
    if not isinstance(screens, list):
        return None
    for screen in screens:
        if not isinstance(screen, dict):
            continue
        rect = screen.get("rect", screen)
        left = _num(rect.get("x", rect.get("left", 0.0)), 0.0)
        top = _num(rect.get("y", rect.get("top", 0.0)), 0.0)
        width = _num(rect.get("width", rect.get("w", 0.0)), 0.0)
        height = _num(rect.get("height", rect.get("h", 0.0)), 0.0)
        if width <= 0 or height <= 0:
            continue
        if left <= css_x < left + width and top <= css_y < top + height:
            return screen, (left, top)
    return None


def imc_dpr_coord(*args, **kwargs):
    """把 CSS 像素坐标换算成物理像素坐标。

    单屏时直接用 ``dpr``；多屏时按坐标所属屏幕各自的缩放换算，副屏上不再
    因为错用主屏 DPR 而偏到屏幕外。
    """
    if args and all(isinstance(a, (int, float)) for a in args[:2]) and len(args) >= 2:
        x = _num(args[0], 0.0)
        y = _num(args[1], 0.0)
        dpr = _num(args[2], 1.0) if len(args) > 2 else 1.0
        state = dict(kwargs)
        state.setdefault("x", x)
        state.setdefault("y", y)
        state.setdefault("dpr", dpr)
    else:
        state = _state_from(*args, **kwargs)
        x = _num(state.get("x", state.get("css_x", state.get("left", 0.0))), 0.0)
        y = _num(state.get("y", state.get("css_y", state.get("top", 0.0))), 0.0)
    dpr = _num(state.get("dpr", state.get("device_pixel_ratio", 1.0)), 1.0)
    dpr = dpr if dpr > 0 else 1.0

    screen_x = 0.0
    screen_y = 0.0
    matched = _screen_for(state, x, y)
    if matched:
        screen, origin = matched
        dpr = _num(screen.get("dpr", screen.get("scale", dpr)), dpr) or dpr
        screen_x = _num(screen.get("physical_x", origin[0] * dpr), origin[0] * dpr)
        screen_y = _num(screen.get("physical_y", origin[1] * dpr), origin[1] * dpr)
        device_x = screen_x + (x - origin[0]) * dpr
        device_y = screen_y + (y - origin[1]) * dpr
    else:
        origin_css_x = _num(state.get("screen_x", 0.0), 0.0)
        origin_css_y = _num(state.get("screen_y", 0.0), 0.0)
        screen_x = _num(state.get("physical_x", origin_css_x * dpr), origin_css_x * dpr)
        screen_y = _num(state.get("physical_y", origin_css_y * dpr), origin_css_y * dpr)
        device_x = screen_x + (x - origin_css_x) * dpr
        device_y = screen_y + (y - origin_css_y) * dpr

    return {
        "x": _round(device_x),
        "y": _round(device_y),
        "css_x": _round(x),
        "css_y": _round(y),
        "dpr": _round(dpr),
        "device_pixel_ratio": _round(dpr),
        "screen_x": _round(screen_x),
        "screen_y": _round(screen_y),
        "unit": "device-px",
        "screen_matched": bool(matched),
    }


# ---------------------------------------------------------------------------
# 6. 输入按焦点元素绑定
# ---------------------------------------------------------------------------


def _focus_bind(state):
    focused = _focus_of(state)
    previous = None
    for key in ("previous_focus", "previous", "bound_to"):
        if state.get(key) is not None:
            previous = state[key]
            break
    text = _text_of(state)
    composing = _is_composing(state, text)
    changed = previous is not None and focused != previous
    reset = bool(composing and changed)
    actions = ["bind-input-to-focus"]
    if reset:
        actions = ["cancel-composition", "close-candidates", "bind-input-to-focus"]
    return {
        "bound": focused,
        "element": focused,
        "previous": previous,
        "focus_changed": changed,
        "composition_reset": reset,
        "composition": "" if reset else text,
        "composing": False if reset else composing,
        "actions": actions,
    }


def imc_focus_bind(*args, **kwargs):
    """把输入/组合状态绑定到当前焦点元素。

    如果焦点在组合期间换到别的元素，组合串会在原元素上取消，不会跟着
    光标落到新的输入框里。
    """
    return _focus_bind(_state_from(*args, **kwargs))


# ---------------------------------------------------------------------------
# 流水线
# ---------------------------------------------------------------------------


_DEFAULTS = {
    "text": "",
    "caret": 0.0,
    "dpr": 1.0,
    "focus": None,
    "composing": False,
    "events": [],
}


def load_imecaret(*args, **kwargs):
    """把外部输入（配置字典或任意标量）规范成内部状态。"""
    state = _state_from(*args, **kwargs)
    normalized = dict(_DEFAULTS)
    normalized.update(state)
    text = _text_of(normalized)
    normalized["text"] = text
    normalized["caret"] = _caret_of(normalized, text)
    normalized["dpr"] = _num(normalized.get("dpr"), 1.0) or 1.0
    normalized["composing"] = _is_composing(normalized, text)
    events = normalized.get("events")
    normalized["events"] = list(events) if isinstance(events, (list, tuple)) else []
    normalized["loaded"] = True
    normalized["source"] = state.get("value", state.get("source"))
    return normalized


def build_imecaret(*args, **kwargs):
    """根据状态构建一次渲染所需的测量模型。"""
    state = load_imecaret(*args, **kwargs)
    text = state["text"]
    font = _font_of(state)
    caret = imc_caret_measure(text, state["caret"], font) if font else imc_caret_measure(state)
    completion = imc_completion_hold(state)
    focus = imc_focus_bind(state)
    return {
        "state": state,
        "caret": caret,
        "composition_delta": _composition_delta("", text),
        "completion": completion,
        "focus": focus,
        "steps": ["load", "measure-caret", "sync-composition", "hold-completion", "bind-focus"],
    }


def render_imecaret(*args, **kwargs):
    """按测量结果给出候选框矩形（CSS 像素 + 物理像素）。"""
    model = build_imecaret(*args, **kwargs)
    caret = model["caret"]
    state = model["state"]
    candidates = state.get("candidates", state.get("candidate_text", ""))
    if isinstance(candidates, (list, tuple)):
        candidate_text = "".join(str(c) for c in candidates)
    else:
        candidate_text = str(candidates) if candidates is not None else ""
    font = _font_of(state)
    width = _text_width(candidate_text, font) if candidate_text else caret["measured_advance"] or _ASCII_ADVANCE
    height = caret["line_height"]
    box = {
        "x": caret["x"],
        "y": _round(caret["y"] + height),
        "width": _round(max(width, _CARET_WIDTH)),
        "height": _round(height),
        "dpr": caret["dpr"],
    }
    box["device"] = imc_dpr_coord({"x": box["x"], "y": box["y"], "dpr": box["dpr"], "screens": state.get("screens", [])})
    return {
        "caret": caret,
        "candidate_box": box,
        "composition": state["text"],
        "completion_held": model["completion"]["held"],
        "focus": model["focus"]["bound"],
        "visible": not model["completion"]["held"],
    }


def validate_imecaret(*args, **kwargs):
    """校验状态是否满足六条约束，返回逐项结论。"""
    state = load_imecaret(*args, **kwargs)
    text = state["text"]
    caret = imc_caret_measure(state)
    dpr = state["dpr"]
    issues = []
    checks = []

    checks.append({"check": "caret-within-text", "ok": 0 <= caret["caret"] <= len(text)})
    if not checks[-1]["ok"]:
        issues.append("caret-out-of-range")

    checks.append({"check": "dpr-positive", "ok": dpr > 0})
    if not checks[-1]["ok"]:
        issues.append("invalid-dpr")

    delta = _composition_delta(state.get("previous", ""), text)
    checks.append({"check": "composition-synced", "ok": delta["text"] == text})
    if not checks[-1]["ok"]:
        issues.append("composition-drift")

    completion = imc_completion_hold(state)
    checks.append({"check": "completion-suspended", "ok": (not completion["held"]) or not completion["applied"]})
    if not checks[-1]["ok"]:
        issues.append("completion-during-composition")

    focus = _focus_bind(state)
    checks.append({"check": "focus-bound", "ok": focus["bound"] is not None or not text})
    if not checks[-1]["ok"]:
        issues.append("input-not-bound")

    return {
        "valid": not issues,
        "checks": checks,
        "issues": issues,
        "caret": caret,
        "state": state,
    }


def metrics_imecaret(*args, **kwargs):
    """汇总一次会话的计数指标。"""
    state = load_imecaret(*args, **kwargs)
    text = state["text"]
    events = state["events"]
    composition_updates = sum(
        1 for e in events if isinstance(e, dict) and e.get("type", e.get("kind")) in ("composition", "input", "update")
    )
    blurs = sum(1 for e in events if isinstance(e, dict) and e.get("type", e.get("kind")) in ("blur", "focusout"))
    commit_events = sum(
        1 for e in events if isinstance(e, dict) and e.get("type", e.get("kind")) in ("commit", "submit")
    )
    completion = imc_completion_hold(state)
    caret = imc_caret_measure(state)
    return {
        "characters": len(text),
        "composition_length": len(text),
        "composition_updates": composition_updates,
        "blur_events": blurs,
        "commit_events": commit_events,
        "completion_held": completion["held_count"],
        "completion_pending": len(completion["pending"]),
        "caret_x": caret["x"],
        "caret_y": caret["y"],
        "dpr": state["dpr"],
        "events": len(events),
    }


def audit_imecaret(*args, **kwargs):
    """在 validate 基础上给出可读的审计结论。"""
    validation = validate_imecaret(*args, **kwargs)
    metrics = metrics_imecaret(*args, **kwargs)
    violations = list(validation["issues"])
    summary = {
        "valid": validation["valid"],
        "violations": violations,
        "checks": len(validation["checks"]),
        "completion_held": metrics["completion_held"],
        "caret": {"x": validation["caret"]["x"], "y": validation["caret"]["y"]},
    }
    return {
        "passed": validation["valid"],
        "violations": violations,
        "summary": summary,
        "validation": validation,
        "metrics": metrics,
    }


def fallback_imecaret(*args, **kwargs):
    """字体度量缺失时的降级渲染：仍按字符类别估算，并强制 DPR 合法。"""
    state = load_imecaret(*args, **kwargs)
    text = state["text"]
    caret = imc_caret_measure(text, state["caret"], None)
    dpr = state["dpr"] if state["dpr"] > 0 else 1.0
    return {
        "used": True,
        "strategy": ["estimated-advance", "clamp-dpr", "keep-caret-in-text"],
        "caret": caret,
        "candidate_box": {
            "x": caret["x"],
            "y": _round(caret["y"] + caret["height"]),
            "width": _round(_ASCII_ADVANCE),
            "height": caret["height"],
            "dpr": _round(dpr),
        },
        "state": state,
    }


def determinism_imecaret(*args, **kwargs):
    """同一输入连续构建两次，比较规范化后的结果哈希。"""
    state = load_imecaret(*args, **kwargs)
    first = build_imecaret(state)
    second = build_imecaret(dict(state))
    payload_a = json.dumps(first, sort_keys=True, ensure_ascii=False, default=str)
    payload_b = json.dumps(second, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(payload_a.encode("utf-8")).hexdigest()
    return {
        "deterministic": payload_a == payload_b,
        "runs": 2,
        "hash": digest,
        "output": first,
    }


def replay_imecaret(*args, **kwargs):
    """按事件序列重放：组合增量、补全挂起、失焦取消、焦点切换。"""
    state = load_imecaret(*args, **kwargs)
    events = state["events"]
    composition = state["text"]
    committed = ""
    focused = state["focus"]
    transitions = []

    for event in events:
        if not isinstance(event, dict):
            event = {"type": "composition", "text": str(event)}
        kind = event.get("type", event.get("kind", "composition"))
        if kind in ("composition", "input", "update"):
            incoming = event.get("text", event.get("value", ""))
            incoming = incoming if isinstance(incoming, str) else str(incoming)
            delta = _composition_delta(composition, incoming)
            completion = imc_completion_hold({"text": incoming, "composing": True, "pending": event.get("candidates", [])})
            composition = incoming
            transitions.append({"event": kind, "delta": delta, "completion_held": completion["held"]})
        elif kind in ("commit", "submit", "compositionend"):
            committed += composition
            transitions.append({"event": kind, "committed": composition})
            composition = ""
        elif kind in ("blur", "focusout"):
            cancelled = _blur_cancel(composition)
            transitions.append({"event": kind, "cancelled": cancelled["cancelled"], "discarded": cancelled["discarded"]})
            composition = ""
        elif kind in ("focus", "focusin"):
            previous = focused
            focused = event.get("target", event.get("element", focused))
            reset = bool(composition) and previous is not None and focused != previous
            transitions.append({"event": kind, "focused": focused, "composition_reset": reset})
            if reset:
                composition = ""
        else:
            transitions.append({"event": kind, "ignored": True})

    completion = imc_completion_hold({**state, "text": composition, "composing": bool(composition)})
    return {
        "events": len(events),
        "transitions": transitions,
        "committed": committed,
        "composition": composition,
        "focus": focused,
        "completion": completion,
        "caret": imc_caret_measure({**state, "text": composition, "caret": len(composition)}),
        "state": {**state, "text": composition, "focus": focused},
    }
