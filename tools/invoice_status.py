"""Shared interpretation of supplied official invoice verification states."""

from unicodedata import normalize


def official_state(value):
    status = " ".join(normalize("NFKC", str(value or "")).split())
    if status in {"正常", "通过", "有效"}:
        return "valid"
    if status in {"作废", "已作废", "查无此票", "不存在", "异常", "红冲", "已红冲", "全额红冲", "失控", "已失控"}:
        return "invalid"
    if status in {"部分红冲", "部分已红冲"}:
        return "partial"
    return "unknown"
