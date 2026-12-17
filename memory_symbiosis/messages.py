"""界面使用的普通中文。技术代码只出现在高级日志里。"""

from datetime import datetime


def phrase(code: str, **values) -> str:
    text = {
        "full_intro": "第一次会保存以前的聊天。",
        "working": "正在保存你的新回忆。",
        "saved": "今天新增 {count} 条，已成功保存。",
        "updated": "有 {count} 条聊天后来改过，已经更新。",
        "unchanged": "没有新的聊天。已经保存过的不会重复。",
        "need_close": "请先退出聊天软件，再点击继续。",
        "paused_format": "这个聊天软件更新后暂时无法读取，之前保存的回忆还在。",
        "unsupported": "暂不支持",
        "snapshot_failed": "这次没有取得完整记录，已暂停。已经保存的回忆还在。",
        "root_missing": "还没有获得 ROOT 权限。请先允许记忆共生使用 ROOT，再试一次。",
        "upload_failed": "这次没有保存成功。已经保存的回忆还在，可以再点一次同步。",
        "missing_image": "这张图片当时没有保存下来。",
    }[code]
    return text.format(**values)


def visible_text(raw: object) -> str:
    """空正文在网页上写成一句说明。有字的原文保持原样。"""
    text = str(raw or "")
    return text if text else "这条没有文字。"


def display_time(raw: str) -> str:
    """把常见的时间写成日期和钟点。原始字符串仍由调用方另外保留。"""
    text = str(raw or "")
    if text.isdigit() and 10 <= len(text) <= 13:
        try:
            number = int(text)
            millis = number * 1000 if len(text) <= 10 else number
            moment = datetime.fromtimestamp(millis / 1000.0)
        except (OverflowError, OSError, ValueError):
            return text
        return f"{moment.year}年{moment.month}月{moment.day}日 {moment.hour:02d}:{moment.minute:02d}"
    if len(text) < 16 or text[4] != "-" or text[7] != "-" or text[10] not in "T " or text[13] != ":":
        return text
    year, month, day, hour, minute = text[0:4], text[5:7], text[8:10], text[11:13], text[14:16]
    if not (year.isdigit() and month.isdigit() and day.isdigit() and hour.isdigit() and minute.isdigit()):
        return text
    return f"{year}年{int(month)}月{int(day)}日 {hour}:{minute}"
