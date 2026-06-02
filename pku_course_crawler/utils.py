"""通用工具：限速会话、文件名清洗、带密码脱敏的日志。"""
from __future__ import annotations

import logging
import os
import random
import re
import time
from typing import Iterable

import requests

from . import config

# course.pku.edu.cn 默认只发送服务器证书、不带完整中间证书链，Python 自带的
# certifi 无法补全 -> 触发 "unable to get local issuer certificate"。
# truststore 改用操作系统证书库验证（Windows 能补全中间链），
# 这样既能正常连上，又**保持 TLS 证书校验开启**（不降级安全）。
try:
    import truststore as _truststore

    _truststore.inject_into_ssl()
except Exception:  # 未安装则退回默认验证；连不上时 README 有说明
    pass


# ---------------------------------------------------------------------------
# 日志（密码脱敏）
# ---------------------------------------------------------------------------
class _RedactFilter(logging.Filter):
    """把疑似密码 / token 的内容从日志里抹掉，避免凭据泄露到终端或日志文件。"""

    def __init__(self, secrets: Iterable[str] = ()):
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def add_secret(self, secret: str) -> None:
        if secret:
            self._secrets.append(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        redacted = msg
        for s in self._secrets:
            if s and s in redacted:
                redacted = redacted.replace(s, "***")
        # 额外兜底：password=xxx / token=xxx 形式
        redacted = re.sub(r"(password=)[^&\s]+", r"\1***", redacted, flags=re.I)
        redacted = re.sub(r"(token=)[^&\s]+", r"\1***", redacted, flags=re.I)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


_redactor = _RedactFilter()


def register_secret(secret: str) -> None:
    """注册一个需要在所有日志里脱敏的字符串（如密码、token）。"""
    _redactor.add_secret(secret)


def get_logger(name: str = "pku_crawler", verbose: bool = False) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
        handler.addFilter(_redactor)
        logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    return logger


# ---------------------------------------------------------------------------
# 文件名 / 目录名清洗
# ---------------------------------------------------------------------------
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str, default: str = "untitled", max_len: int = 150) -> str:
    """把任意字符串清洗成 Windows / *nix 都安全的文件夹或文件名。"""
    if not name:
        return default
    name = name.strip()
    name = _INVALID_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    # Windows 保留名
    if name.upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = f"_{name}"
    if len(name) > max_len:
        name = name[:max_len].rstrip(" .")
    return name or default


def human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(num) < 1024:
            return f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}TB"


# ---------------------------------------------------------------------------
# 限速会话
# ---------------------------------------------------------------------------
class RateLimitedSession(requests.Session):
    """在每个请求前随机休眠 [delay_min, delay_max] 秒，规避风控。

    用法与 requests.Session 完全一致，可直接传给其它模块复用。
    """

    def __init__(
        self,
        delay_min: float = config.REQUEST_DELAY_MIN,
        delay_max: float = config.REQUEST_DELAY_MAX,
        timeout: float = config.REQUEST_TIMEOUT,
    ):
        super().__init__()
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.default_timeout = timeout
        self._last_request_ts = 0.0
        # 需要绕过代理直连的主机名后缀（逗号分隔）。空字符串表示不绕过。
        self.proxy_bypass = config.PROXY_BYPASS
        self.headers.update({"User-Agent": config.USER_AGENT})

    def request(self, method, url, **kwargs):  # type: ignore[override]
        # 节流：与上一个请求至少间隔随机时长
        wait = random.uniform(self.delay_min, self.delay_max)
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < wait:
            time.sleep(wait - elapsed)
        kwargs.setdefault("timeout", self.default_timeout)
        # 让 *.pku.edu.cn 绕过系统/环境代理直连（requests 内置 no_proxy 机制按
        # 主机后缀匹配；非匹配主机不受影响，仍走 trust_env 的代理设置）。
        if self.proxy_bypass and "proxies" not in kwargs:
            kwargs["proxies"] = {"no_proxy": self.proxy_bypass}
        try:
            return super().request(method, url, **kwargs)
        finally:
            self._last_request_ts = time.monotonic()


def ensure_dir(path) -> "Path":
    from pathlib import Path

    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p
