"""输出目录结构、index.csv、回放直链导出。

目录结构（pathlib 构造，跨平台）：所有内容（课件/作业/回放/公告）一律**平铺**在
    <output>/<课程名>/<文件名>
**不再建日期子文件夹**。文件名本身已含日期（如 课程名_教师_日期_周几.mp4），不丢时间信息；
发布日期仍记录在 index.csv 里。去掉日期层后，同一门课内同名文件自动加 _2/_3 序号去重，绝不覆盖。

每门课程在 <output>/<课程名>/ 下生成：
    index.csv            标题, 发布日期, 内容类型, 本地路径, 原始链接
    playback_links.txt   每行一个课堂回放直链（若有），方便整份导入 IDM 批量下载
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import List, Optional

from .content import ContentItem, T_PLAYBACK
from .courses import Course
from . import download as dl
from .utils import ensure_dir, get_logger, sanitize_filename

log = get_logger()

CSV_HEADER = ["标题", "发布日期", "内容类型", "本地路径", "原始链接"]

_TYPE_CN = {
    "announcement": "公告",
    "document": "文档",
    "assignment": "作业",
    "playback": "课堂回放",
}

_SKIPPED_LABEL = "SKIPPED (超过 --max-size)"
_FAILED_LABEL = "(下载失败)"
_PLAYBACK_LINK_LABEL = "(链接见 playback_links.txt)"


def _rel(path: Optional[Path], output_dir: Path) -> str:
    if not path:
        return ""
    try:
        return path.relative_to(output_dir).as_posix()
    except ValueError:
        return path.as_posix()


def _csv_local(outcome: str, path: Optional[Path], output_dir: Path) -> str:
    if outcome == dl.TOO_LARGE:
        return _SKIPPED_LABEL
    if outcome == dl.FAILED:
        return _FAILED_LABEL
    return _rel(path, output_dir)


def save_course(
    session,
    course: Course,
    items: List[ContentItem],
    output_dir,
    max_size_bytes: Optional[int] = None,
    download_playback: bool = False,
) -> Path:
    """把一门课程的内容落盘并生成 index.csv，返回课程目录路径。"""
    output_dir = Path(output_dir)
    course_dir = ensure_dir(output_dir / sanitize_filename(course.name))
    rows: List[list] = []
    playback_links: List[str] = []
    # 全门课共享一个去重表：所有内容平铺在同一课程目录下，任何同名文件（不论类型）
    # 都按抓取顺序（稳定）追加 _2/_3… 序号，保证不覆盖、且每次运行映射一致（利于续传）。
    name_seen: dict = {}

    for item in items:
        type_cn = _TYPE_CN.get(item.content_type, item.content_type)
        date_str = item.publish_date.isoformat() if item.publish_date else ""

        if item.content_type == T_PLAYBACK:
            _handle_playback(session, item, course_dir, output_dir, type_cn, date_str,
                             max_size_bytes, download_playback, rows, playback_links,
                             name_seen)
        elif item.attachments:
            for att in item.attachments:
                fname = _dedup_name(
                    sanitize_filename(att.filename, default="attachment"), name_seen)
                outcome, path = dl.download_file(
                    session, att.url, course_dir, fname, max_size_bytes)
                rows.append([item.title, date_str, type_cn,
                             _csv_local(outcome, path, output_dir), att.url])
        else:
            fname = _dedup_name(
                sanitize_filename(item.title, default="content") + ".txt", name_seen)
            txt_path = _save_text(course_dir, fname, item)
            rows.append([item.title, date_str, type_cn,
                         _rel(txt_path, output_dir), item.source_url])

    if playback_links:
        _write_playback_links(course_dir, playback_links)
    _write_index(course_dir, rows)
    log.info("课程[%s] 已保存 %d 行到 index.csv%s",
             course.name, len(rows),
             f"，回放直链 {len(playback_links)} 条 -> playback_links.txt" if playback_links else "")
    return course_dir


def _dedup_name(name: str, seen: dict) -> str:
    """同名文件追加 _2/_3… 序号，避免不同文件互相覆盖。"""
    n = seen.get(name, 0) + 1
    seen[name] = n
    if n == 1:
        return name
    stem, dot, ext = name.rpartition(".")
    return f"{stem}_{n}.{ext}" if dot else f"{name}_{n}"


def _handle_playback(session, item, course_dir, output_dir, type_cn, date_str,
                     max_size_bytes, download_playback, rows, playback_links,
                     name_seen):
    if not item.attachments:
        # 直链没解析出来，至少记观看页链接
        rows.append([item.title, date_str, type_cn,
                     "(回放直链解析失败，见原始链接)", item.source_url])
        return
    for att in item.attachments:
        playback_links.append(att.url)
        fname = _dedup_name(sanitize_filename(att.filename, default="回放"), name_seen)
        if download_playback:
            outcome, path = dl.download_file(
                session, att.url, course_dir, fname, max_size_bytes)
            local = _csv_local(outcome, path, output_dir)
        else:
            local = _PLAYBACK_LINK_LABEL
        rows.append([item.title, date_str, type_cn, local, att.url])


def _save_text(course_dir: Path, fname: str, item: ContentItem) -> Optional[Path]:
    path = course_dir / fname
    if path.exists():
        return path
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(item.title + "\n\n")
            if item.body_text:
                f.write(item.body_text + "\n")
        return path
    except OSError as exc:
        log.warning("写入正文失败 %s：%s", fname, exc)
        return None


def _write_index(course_dir: Path, rows: List[list]) -> None:
    # utf-8-sig 让 Excel 正确识别中文
    with open(course_dir / "index.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        writer.writerows(rows)


def _write_playback_links(course_dir: Path, links: List[str]) -> None:
    with open(course_dir / "playback_links.txt", "w", encoding="utf-8") as f:
        for url in links:
            f.write(url + "\n")
