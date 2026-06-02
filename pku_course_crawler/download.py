"""附件下载：流式写入 + 断点续传（Range）+ 失败重试。

返回 (outcome, path)：
    ("ok", path)          下载成功
    ("skip_exists", path) 已完整存在（大小匹配），跳过
    ("too_large", None)   超过 --max-size，按要求跳过但仍记录
    ("failed", None)      多次重试后仍失败

设计要点（大文件回放常上 G，必须稳）：
  - 流式写入（iter_content），不把整个文件读进内存；
  - 断点续传：未完成的 .part 文件用 Range: bytes=N- 续传；服务端不支持 Range
    （返回 200 而非 206）时自动从头重下，不会写坏文件；
  - 失败重试：网络中断/超时按 config.DOWNLOAD_RETRIES 次重试，每次都从 .part
    现有字节继续；
  - HTML 错误页防护：附件/视频本应是二进制，若服务端返回 text/html（登录失效、
    鉴权失败的错误页）则判为失败，绝不把错误页当成视频存盘。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Optional, Tuple

import requests

from . import config
from .utils import ensure_dir, get_logger, human_size, sanitize_filename

log = get_logger()

OK = "ok"
SKIP_EXISTS = "skip_exists"
TOO_LARGE = "too_large"
FAILED = "failed"

# 一次性读取的块大小（流式写入）
_CHUNK = 256 * 1024


def _remote_size(session: requests.Session, url: str) -> Optional[int]:
    try:
        r = session.head(url, allow_redirects=True)
        cl = r.headers.get("Content-Length")
        return int(cl) if cl and cl.isdigit() else None
    except (requests.RequestException, ValueError):
        return None


def _looks_like_html_error(content_type: str, dest_name: str) -> bool:
    """二进制附件却返回 text/html，基本是登录失效/鉴权错误页。
    （除非目标本身就是 .htm/.html 文件，那是合法的。）"""
    if "text/html" not in (content_type or "").lower():
        return False
    return not dest_name.lower().endswith((".htm", ".html"))


def download_file(
    session: requests.Session,
    url: str,
    dest_dir,
    filename: str,
    max_size_bytes: Optional[int] = None,
    retries: Optional[int] = None,
) -> Tuple[str, Optional[Path]]:
    """下载单个附件到 dest_dir/filename。"""
    dest_dir = ensure_dir(dest_dir)
    safe_name = sanitize_filename(filename, default="attachment")
    dest = dest_dir / safe_name
    tmp = dest.with_suffix(dest.suffix + ".part")
    if retries is None:
        retries = config.DOWNLOAD_RETRIES

    remote = _remote_size(session, url)

    # 超过体积上限：按要求跳过但不报错，让上层记入 index
    if max_size_bytes is not None and remote is not None and remote > max_size_bytes:
        log.info("跳过(超过 --max-size, %s)：%s", human_size(remote), safe_name)
        return TOO_LARGE, None

    # 已完整下载过：大小一致即跳过（断点续传的“整文件”层）
    if dest.exists():
        local = dest.stat().st_size
        if remote is None or local == remote:
            log.info("跳过已存在：%s", safe_name)
            return SKIP_EXISTS, dest
        log.info("大小不一致，重新下载：%s", safe_name)
        try:
            dest.unlink()
        except OSError:
            pass

    last_err = ""
    for attempt in range(1, retries + 1):
        try:
            done = _download_once(session, url, tmp, remote, safe_name)
            if done:
                tmp.replace(dest)
                log.info("已下载：%s (%s)", safe_name, human_size(dest.stat().st_size))
                return OK, dest
            # done=False 表示遇到不可重试的错误（HTTP 4xx / HTML 错误页），已记日志
            return FAILED, None
        except (requests.RequestException, OSError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            have = tmp.stat().st_size if tmp.exists() else 0
            if attempt < retries:
                wait = min(2 ** attempt, 15)
                log.warning("下载中断(%s/%s)：%s（已存 %s）%ss 后重试续传……",
                            attempt, retries, safe_name, human_size(have), wait)
                time.sleep(wait)
            else:
                log.warning("下载失败(%s 次重试用尽)：%s — %s", retries, safe_name, last_err)

    return FAILED, None


def _download_once(
    session: requests.Session,
    url: str,
    tmp: Path,
    remote: Optional[int],
    safe_name: str,
) -> bool:
    """执行一次（可续传的）下载。返回 True=完成；False=不可重试的失败；
    抛 RequestException/OSError 表示可重试的中断（由上层重试续传）。"""
    have = tmp.stat().st_size if tmp.exists() else 0

    # 已有部分等于/超过总大小：要么已完成，要么 .part 脏了
    if remote is not None and have >= remote:
        if have == remote:
            return True
        log.debug(".part 比远端还大，丢弃重下：%s", safe_name)
        tmp.unlink()
        have = 0

    headers = {"Range": f"bytes={have}-"} if have > 0 else {}
    with session.get(url, stream=True, allow_redirects=True, headers=headers) as r:
        status = r.status_code

        # 416：请求的范围不可满足，通常说明已下完
        if status == 416 and remote is not None and have >= remote:
            return True
        if status not in (200, 206):
            log.warning("下载失败 HTTP %s：%s", status, safe_name)
            return False

        ctype = r.headers.get("Content-Type", "")
        if _looks_like_html_error(ctype, safe_name):
            log.warning("服务端返回 HTML 错误页(可能登录失效/鉴权失败)，放弃：%s", safe_name)
            return False

        # 我们带了 Range 但服务端回 200（不支持续传）：忽略已存字节，从头重写
        mode = "ab"
        if have > 0 and status == 200:
            log.debug("服务端不支持 Range，从头重下：%s", safe_name)
            have = 0
            mode = "wb"
        elif have == 0:
            mode = "wb"

        with open(tmp, mode) as f:
            for chunk in r.iter_content(chunk_size=_CHUNK):
                if chunk:
                    f.write(chunk)

    # 校验：若已知总大小，必须刚好等于；不够说明中途断了 -> 抛错触发重试
    size = tmp.stat().st_size
    if remote is not None and size != remote:
        raise requests.RequestException(
            f"大小不符(得到 {size}, 期望 {remote})，需续传")
    if size == 0:
        log.warning("下载到 0 字节，放弃：%s", safe_name)
        return False
    return True
