"""命令行入口（argparse）。

所有可变信息均通过参数传入，不硬编码任何课程名或日期。
"""
from __future__ import annotations

import argparse
import sys
import unicodedata
from typing import List, Optional, Set

from .auth import AuthError, get_authenticated_session
from .content import (ALL_TYPES, DEFAULT_TYPES, ContentItem, fetch_course_content,
                      T_ANNOUNCEMENT, T_ASSIGNMENT, T_DOCUMENT, T_PLAYBACK)
from .courses import Course, fetch_courses, match_courses
from .datefilter import DateRange, build_range
from .storage import save_course
from .utils import get_logger

log = get_logger()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pku-course-crawler",
        description="北京大学教学网（course.pku.edu.cn / Blackboard）课程内容爬虫。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "\n"
            "  【查看课程】\n"
            "    # 列出我能访问的所有课程（含 ID 和授课教师）\n"
            "    python -m pku_course_crawler --list-courses\n"
            "\n"
            "  【按范围下载】\n"
            "    # 下某门课某时间段的内容\n"
            "    python -m pku_course_crawler --course \"高等数学\" --start 2026-02-01 --end 2026-06-01\n"
            "    # 用课程ID精确指定，免去关键词匹配\n"
            "    python -m pku_course_crawler --course-id _94996_1\n"
            "\n"
            "  【交互 / 筛选】\n"
            "    # 交互式挑选要下载的内容（先列出条目再按编号选）\n"
            "    python -m pku_course_crawler --course \"高等数学\" --interactive\n"
            "    # 只要课件、不要回放\n"
            "    python -m pku_course_crawler --course \"高等数学\" --type document\n"
            "    # 限制单文件大小（超过 500MB 跳过，仍记入 index.csv）\n"
            "    python -m pku_course_crawler --course \"高等数学\" --max-size 500\n"
            "\n"
            "  【回放】\n"
            "    # 默认一体化下载回放本体（同时导出直链备查）\n"
            "    python -m pku_course_crawler --course \"高等数学\" --type playback\n"
            "    # 回放只导直链到 playback_links.txt（交给 IDM 等批量下载）\n"
            "    python -m pku_course_crawler --course \"高等数学\" --type playback --playback-links-only\n"
        ),
    )

    g_course = p.add_argument_group("课程选择（--course 与 --course-id 二选一）")
    g_course.add_argument("--course", help="课程名关键词或课程ID（模糊匹配；命中多门会让你选一门）")
    g_course.add_argument("--course-id", help="课程ID精确指定（如 _94996_1），跳过关键词匹配")
    g_course.add_argument("--list-courses", action="store_true",
                          help="只列出可访问的全部课程（ID + 课程名 + 教师），不爬取")

    g_date = p.add_argument_group("日期范围（不传=全部；--date 与 --start/--end 互斥）")
    g_date.add_argument("--start", help="起始日期 YYYY-MM-DD")
    g_date.add_argument("--end", help="结束日期 YYYY-MM-DD")
    g_date.add_argument("--date", help="单个日期 YYYY-MM-DD（等价 start=end=该日期）")

    g_content = p.add_argument_group("内容与筛选")
    g_content.add_argument(
        "--type", nargs="+", default=None, metavar="TYPE",
        choices=["announcement", "document", "assignment", "playback", "all"],
        help="内容类型，可多选，取值：announcement / document / assignment / playback / all。"
             "默认 document assignment playback（不含公告）；传 all 额外包含公告",
    )
    g_content.add_argument("--max-size", type=float, default=None, metavar="MB",
                           help="跳过超过该大小(MB)的附件/回放，仍在 index.csv 记录为 SKIPPED；默认不限制")
    g_content.add_argument("--interactive", "--select", action="store_true", dest="interactive",
                           help="交互式选择要下载的具体条目：先按 --type 和日期范围列出全部，"
                                "再让你按编号挑（单个/多个/范围/全选）；不加则下载全部")
    g_content.add_argument("--playback-links-only", action="store_true",
                           help="课堂回放只导出直链到 playback_links.txt，不下载视频本体"
                                "（默认会一体化下载本体；想用 IDM 等外部工具下超大文件时加此项）")

    g_output = p.add_argument_group("输出")
    g_output.add_argument("-o", "--output", default="./downloads",
                          help="本地输出目录（默认 ./downloads）")

    g_net = p.add_argument_group("登录与网络")
    g_net.add_argument("--browser", action="store_true",
                       help="走真实浏览器登录（验证码 / 接口直登失败时使用）")
    g_net.add_argument("--headless", action="store_true",
                       help="浏览器登录时无界面运行（默认有界面，便于手动过验证码）")
    g_net.add_argument("--relogin", action="store_true", help="忽略本地缓存强制重新登录")
    g_net.add_argument("--no-proxy", action="store_true",
                       help="忽略系统/环境代理，直连教学网（校内代理无法访问教学网时用）")

    g_misc = p.add_argument_group("其他")
    g_misc.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    return p


def _resolve_types(raw: Optional[List[str]]) -> Set[str]:
    if not raw:
        return set(DEFAULT_TYPES)
    if "all" in raw:
        return set(ALL_TYPES)
    return set(raw)


def _validate(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.date and (args.start or args.end):
        parser.error("--date 不能与 --start/--end 同时使用（--date 已等价于 start=end=该日期）。")
    if args.course and args.course_id:
        parser.error("--course 与 --course-id 二选一，不能同时使用。")
    if not args.list_courses and not (args.course or args.course_id):
        parser.error("必须指定 --course 或 --course-id（或使用 --list-courses 先查课程）。")
    if args.max_size is not None and args.max_size <= 0:
        parser.error("--max-size 必须为正数（单位 MB）。")


# 列显示宽度（按“显示宽度”而非字符数对齐，因为一个汉字占两个英文字符的宽度）。
# ID(12)+2 + 名(46)+2 + "教师: "(6) + 教师(≤32) ≈ 100，整行不超常见终端宽度、不换行。
_ID_COL = 12
_NAME_COL = 46
_TEACHER_COL = 32


def _disp_width(s: str) -> int:
    """字符串的终端显示宽度：East Asian Wide/Fullwidth 记 2，其余记 1。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _clip(s: str, width: int) -> str:
    """按显示宽度把 s 截断到不超过 width（超出加 '…'），不补空格。"""
    if _disp_width(s) <= width:
        return s
    out, w = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width - 1:        # 预留 1 列给 '…'
            break
        out += ch
        w += cw
    return out + "…"


def _fit(s: str, width: int) -> str:
    """把 s 调整到正好 width 个显示宽度：超出截断加 '…'，不足右侧补空格。"""
    s = _clip(s, width)
    return s + " " * (width - _disp_width(s))


def _teacher_display(c: Course) -> str:
    """教师列显示：单个 -> '姓名（学院）'；多个 -> '姓名（学院） 等N人'。
    按显示宽度裁剪，优先保住第一位教师姓名，整体不超过 _TEACHER_COL，防止换行。
    完整名单见 c.instructors。"""
    lst = c.instructor_list
    if not lst:
        return "N/A"
    if len(lst) == 1:
        return _clip(lst[0], _TEACHER_COL)
    suffix = f" 等{len(lst)}人"
    return _clip(lst[0], _TEACHER_COL - _disp_width(suffix)) + suffix


def _fmt_course_line(idx: Optional[int], c: Course) -> str:
    prefix = f"[{idx}] " if idx is not None else ""
    # ID 与 课程名 两列按显示宽度对齐；教师列裁剪后跟在最后
    return (f"{prefix}{_fit(c.course_id, _ID_COL)}  {_fit(c.name, _NAME_COL)}"
            f"  教师: {_teacher_display(c)}")


def _select_one(matched: List[Course]) -> Optional[Course]:
    """命中多门时让用户输入编号选其一；命中一门直接返回。"""
    if len(matched) == 1:
        log.info("匹配到课程：%s", _fmt_course_line(None, matched[0]))
        return matched[0]

    print(f"\n关键词匹配到 {len(matched)} 门课程，请选择其中一门：\n")
    for i, c in enumerate(matched, 1):
        print("  " + _fmt_course_line(i, c))
    print()
    while True:
        try:
            raw = input(f"输入编号 (1-{len(matched)})，或回车取消：").strip()
        except EOFError:
            return None
        if not raw:
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(matched):
            return matched[int(raw) - 1]
        print("输入无效，请重试。")


# ---------------------------------------------------------------------------
# 交互式内容选择
# ---------------------------------------------------------------------------
_INVALID = object()  # _parse_selection 的“非法输入”哨兵（区别于“取消”的 None）


def _parse_selection(raw: str, n: int):
    """解析选择输入。返回选中的 0-based 下标列表；取消(q/空)返回 None；非法返回 _INVALID。
    支持：单个 3 | 多个 1,3,5 | 范围 2-8 | 全选 all。"""
    raw = raw.strip().lower().replace("，", ",").replace("－", "-")
    if raw in ("q", ""):
        return None
    if raw == "all":
        return list(range(n))
    chosen: Set[int] = set()
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if "-" in tok:
            a, _, b = tok.partition("-")
            a, b = a.strip(), b.strip()
            if not (a.isdigit() and b.isdigit()):
                return _INVALID
            lo, hi = sorted((int(a), int(b)))
            for k in range(lo, hi + 1):
                if 1 <= k <= n:
                    chosen.add(k - 1)
        elif tok.isdigit():
            k = int(tok)
            if not (1 <= k <= n):
                return _INVALID
            chosen.add(k - 1)
        else:
            return _INVALID
    return sorted(chosen) if chosen else _INVALID


def _group_key(it: ContentItem):
    """分组键。课件/作业按原始栏目/文件夹层级分组；公告/回放各自成组。"""
    if it.content_type in (T_DOCUMENT, T_ASSIGNMENT):
        return ("folder", it.folder or "(根目录)")
    if it.content_type == T_PLAYBACK:
        return ("flat", "课堂回放")
    if it.content_type == T_ANNOUNCEMENT:
        return ("flat", "公告")
    return ("flat", "其它")


def _group_prio(key) -> int:
    """组排序优先级：课件/作业的文件夹组在前，然后 公告、回放、其它。"""
    kind, label = key
    if kind == "folder":
        return 0
    return {"公告": 1, "课堂回放": 2, "其它": 3}.get(label, 3)


def _select_items(items: List[ContentItem]) -> Optional[List[ContentItem]]:
    """列出待下载条目让用户挑选：课件/作业按教学网原始层级分组缩进，公告/回放各成组；
    编号全局连续唯一。返回选中的条目；用户取消返回 None。"""
    # 按分组键聚合，保留首次出现顺序，再按优先级稳定排序
    buckets: dict = {}
    seen_order: List[tuple] = []
    for it in items:
        key = _group_key(it)
        if key not in buckets:
            buckets[key] = []
            seen_order.append(key)
        buckets[key].append(it)
    group_keys = sorted(seen_order, key=lambda k: (_group_prio(k), seen_order.index(k)))

    n = len(items)
    print(f"\n按当前条件共 {n} 条可下载内容：\n")
    ordered: List[ContentItem] = []
    idx = 0
    for key in group_keys:
        kind, label = key
        its = buckets[key]
        if kind == "folder":
            depth = 0 if label == "(根目录)" else label.count(" / ")
            indent = "  " * depth
            print(f"  {indent}▸ {label}  ({len(its)})")
            item_indent = f"  {indent}    "
        else:
            print(f"  ── {label} ({len(its)}) ──")
            item_indent = "    "
        for it in its:
            idx += 1
            ordered.append(it)
            date = it.publish_date.isoformat() if it.publish_date else "无日期"
            print(f"{item_indent}[{idx:>2}] {_fit(date, 11)} {_clip(it.display_title or it.title, 60)}")
        print()
    print("选择要下载的编号：单个 3 | 多个 1,3,5 | 范围 2-8 | 全选 all | 取消 q")

    while True:
        try:
            raw = input("> ").strip()
        except EOFError:
            return None
        res = _parse_selection(raw, n)
        if res is None:
            return None
        if res is _INVALID:
            print("输入无效，请重试（如 1,3,5 或 2-8 或 all，或 q 取消）。")
            continue
        chosen = [ordered[i] for i in res]
        print(f"已选 {len(chosen)} 条。")
        return chosen


def _pick_course(session, args) -> Optional[Course]:
    if args.course_id:
        courses = fetch_courses(session, with_instructors=False)
        for c in courses:
            if c.course_id == args.course_id:
                log.info("已指定课程：%s (%s)", c.name, c.course_id)
                return c
        log.error("没有课程ID为 %r 的课程。用 --list-courses 查看可用ID。", args.course_id)
        return None

    # 关键词：需要教师信息以便选择展示
    courses = fetch_courses(session, with_instructors=True)
    matched = match_courses(courses, args.course)
    if not matched:
        log.error("没有匹配 %r 的课程。可先用 --list-courses 查看可用课程。", args.course)
        return None
    return _select_one(matched)


def _filter_by_date(items: List[ContentItem], rng: DateRange) -> List[ContentItem]:
    if rng.is_unbounded():
        return items
    return [it for it in items if rng.contains(it.publish_date)]


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    global log
    log = get_logger(verbose=args.verbose)
    _validate(args, parser)

    try:
        date_range = build_range(args.start, args.end, args.date)
    except ValueError as exc:
        parser.error(str(exc))

    try:
        session = get_authenticated_session(
            force_login=args.relogin,
            use_browser=args.browser,
            headless=args.headless,
            no_proxy=args.no_proxy,
        )
    except AuthError as exc:
        log.error("登录失败：%s", exc)
        return 2

    # 仅列课程
    if args.list_courses:
        courses = fetch_courses(session, with_instructors=True)
        if not courses:
            print("未发现可访问课程（可能未选课，或登录态异常）。")
            return 0
        print(f"\n共 {len(courses)} 门可访问课程：\n")
        for c in courses:
            print("  " + _fmt_course_line(None, c))
        return 0

    course = _pick_course(session, args)
    if not course:
        return 1

    types = _resolve_types(args.type)
    max_bytes = int(args.max_size * 1024 * 1024) if args.max_size else None
    log.info("内容类型：%s | 日期范围：%s | 输出目录：%s%s",
             ", ".join(sorted(types)), date_range.describe(), args.output,
             f" | 上限 {args.max_size}MB" if max_bytes else "")

    log.info("==== 抓取课程：%s (%s) ====", course.name, course.course_id)
    items = fetch_course_content(session, course, types)
    items = _filter_by_date(items, date_range)
    if not items:
        log.info("课程[%s] 在该条件下无内容", course.name)
        return 0

    if args.interactive:
        selected = _select_items(items)
        if selected is None:
            log.info("已取消，未下载任何内容。")
            return 0
        items = selected
        log.info("已选择 %d 条内容准备下载。", len(items))

    save_course(session, course, items, args.output,
                max_size_bytes=max_bytes,
                download_playback=not args.playback_links_only)
    log.info("完成：课程 %s，共 %d 条内容。输出在 %s", course.name, len(items), args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
