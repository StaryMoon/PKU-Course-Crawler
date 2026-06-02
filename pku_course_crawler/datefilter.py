"""日期参数解析、发布日期解析与区间过滤。

设计目标：
  - 不传任何日期      -> 抓全部
  - 只传 --start      -> 从 start 至今
  - 只传 --end        -> 从最早到 end
  - 传 --date         -> 只抓当天（等价 start=end=date）
  - --date 与 --start/--end 互斥（在 cli 层校验）

Blackboard 页面上的发布日期格式多样（中英文 locale 都可能出现），
parse_publish_date 用 dateutil + 中文正则尽量兼容。
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from typing import Optional

from dateutil import parser as _dtparser


@dataclass(frozen=True)
class DateRange:
    """[start, end] 闭区间；任一端为 None 表示该方向不设限。"""
    start: Optional[_dt.date] = None
    end: Optional[_dt.date] = None

    def contains(self, d: Optional[_dt.date]) -> bool:
        """判断日期 d 是否落在区间内。

        约定：当 d 为 None（解析不到发布日期）时返回 True —— 宁可多抓不漏抓，
        避免因为某些内容拿不到日期就被静默丢弃。可由 cli 的 --strict-date 改变。
        """
        if d is None:
            return True
        if self.start and d < self.start:
            return False
        if self.end and d > self.end:
            return False
        return True

    def is_unbounded(self) -> bool:
        return self.start is None and self.end is None

    def describe(self) -> str:
        if self.is_unbounded():
            return "全部日期"
        s = self.start.isoformat() if self.start else "最早"
        e = self.end.isoformat() if self.end else "至今"
        return f"{s} ~ {e}"


def parse_date_arg(value: str) -> _dt.date:
    """解析命令行传入的 YYYY-MM-DD。失败抛 ValueError（供 argparse 报错）。"""
    try:
        return _dt.datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"日期格式应为 YYYY-MM-DD，收到：{value!r}") from exc


def build_range(
    start: Optional[str],
    end: Optional[str],
    date: Optional[str],
) -> DateRange:
    """根据 cli 参数构造 DateRange。冲突校验在 cli 层完成，这里只负责构造。"""
    if date:
        d = parse_date_arg(date)
        return DateRange(start=d, end=d)
    s = parse_date_arg(start) if start else None
    e = parse_date_arg(end) if end else None
    return DateRange(start=s, end=e)


# 中文日期： 2024年3月5日 / 2024-03-05 / 2024/3/5
_CN_DATE = re.compile(r"(\d{4})\s*[年./-]\s*(\d{1,2})\s*[月./-]\s*(\d{1,2})\s*日?")
# Blackboard 公告常见前缀
_POSTED_PREFIX = re.compile(
    r"(?:Posted on|Posted|发布(?:于|时间)?|发表于|日期)\s*[:：]?\s*",
    re.IGNORECASE,
)


def parse_publish_date(text: Optional[str]) -> Optional[_dt.date]:
    """从一段文本里尽力解析出发布日期，解析不到返回 None。

    兼容：
      - "Posted on: Monday, March 4, 2024 9:00:00 AM CST"
      - "发布时间：2024年3月4日"
      - "2024-03-04"
    """
    if not text:
        return None
    text = text.strip()
    text = _POSTED_PREFIX.sub("", text).strip()

    # 1) 先试中文 / 数字格式
    m = _CN_DATE.search(text)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        try:
            return _dt.date(y, mo, d)
        except ValueError:
            return None

    # 2) 再交给 dateutil（处理英文月份、星期、时区等）
    try:
        dt = _dtparser.parse(text, fuzzy=True)
        return dt.date()
    except (ValueError, OverflowError, TypeError):
        return None
