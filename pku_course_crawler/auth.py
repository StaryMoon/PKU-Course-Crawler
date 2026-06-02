"""IAAA 统一身份认证登录 + 本地 session 缓存复用 + Playwright 浏览器回退。

两条登录路径：
  1) login_requests()   —— 纯 requests 走 IAAA oauthlogin.do 接口，最快。
  2) login_playwright() —— 起一个真实 Chromium，人工/自动完成登录后导出 cookie
                           给 requests 复用。适用于需要验证码、或接口出现动态
                           token 导致 requests 直登失败的情况。

凭据来源：环境变量 / .env（PKU_USERNAME / PKU_PASSWORD），绝不硬编码、绝不入日志。
"""
from __future__ import annotations

import os
import pickle
import random
import time
from typing import Optional

import requests

from . import config
from .utils import RateLimitedSession, ensure_dir, get_logger, register_secret

log = get_logger()


class AuthError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 凭据读取
# ---------------------------------------------------------------------------
def load_credentials() -> tuple[str, str]:
    """从环境变量 / .env 读取学号密码。缺失则报错。"""
    # 延迟导入，避免没装 dotenv 时整个包不可用
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    username = os.getenv(config.ENV_USERNAME)
    password = os.getenv(config.ENV_PASSWORD)
    if not username or not password:
        raise AuthError(
            f"未找到凭据，请在 .env 或环境变量中设置 "
            f"{config.ENV_USERNAME} 和 {config.ENV_PASSWORD}（参考 .env.example）。"
        )
    # 注册到日志脱敏器，确保任何地方都不会把密码打出来
    register_secret(password)
    return username, password


# ---------------------------------------------------------------------------
# cookie 缓存
# ---------------------------------------------------------------------------
def _save_cookies(session: requests.Session) -> None:
    ensure_dir(config.CACHE_DIR)
    with open(config.COOKIE_FILE, "wb") as f:
        pickle.dump(session.cookies, f)
    log.debug("session cookie 已缓存到 %s", config.COOKIE_FILE)


def _load_cookies(session: requests.Session) -> bool:
    if not os.path.exists(config.COOKIE_FILE):
        return False
    try:
        with open(config.COOKIE_FILE, "rb") as f:
            session.cookies.update(pickle.load(f))
        return True
    except Exception as exc:  # 缓存损坏不致命，重新登录即可
        log.debug("读取 cookie 缓存失败：%s", exc)
        return False


def clear_cached_session() -> None:
    if os.path.exists(config.COOKIE_FILE):
        os.remove(config.COOKIE_FILE)
        log.info("已清除本地 session 缓存")


def is_session_valid(session: requests.Session) -> bool:
    """访问受保护页面，未被重定向到 iaaa 登录页即认为有效。"""
    try:
        resp = session.get(config.SESSION_PROBE, allow_redirects=True)
    except requests.RequestException as exc:
        log.debug("session 校验请求失败：%s", exc)
        return False
    final = resp.url.lower()
    if "iaaa.pku.edu.cn" in final or "/login" in final or "logon" in final:
        return False
    # 门户页通常含有这些关键字；过短的响应一般是被踢回登录
    return resp.status_code == 200 and len(resp.text) > 1000


# ---------------------------------------------------------------------------
# 路径 1：纯 requests 走 IAAA 接口
# ---------------------------------------------------------------------------
def login_requests(session: RateLimitedSession, username: str, password: str) -> bool:
    """通过 IAAA oauthlogin.do 接口登录，成功返回 True。

    流程：
      POST oauthlogin.do (appid, userName, password, randCode='', redirUrl)
        -> {"success": true, "token": "..."}
      GET  SSO_VALIDATE?_rand=..&token=..   （写入 Blackboard 会话 cookie）
    """
    log.info("正在通过 IAAA 接口登录……")
    payload = {
        "appid": config.IAAA_APPID,
        "userName": username,
        "password": password,
        "randCode": "",          # 接口直登一般无需验证码；若站点要求则会失败 -> 回退浏览器
        "smsCode": "",
        "optChar": "",
        "redirUrl": config.SSO_VALIDATE,
    }
    headers = {
        "Referer": config.SSO_VALIDATE,
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    try:
        resp = session.post(config.IAAA_OAUTH_LOGIN, data=payload, headers=headers)
    except requests.RequestException as exc:
        raise AuthError(f"连接 IAAA 失败：{exc}") from exc

    try:
        data = resp.json()
    except ValueError:
        raise AuthError(
            "IAAA 返回的不是 JSON（可能要求验证码或接口已变化）。"
            "请改用 --browser 走浏览器登录。"
        )

    if not data.get("success"):
        # 不要把服务端原始 message 里可能回显的内容直接当成功
        msg = data.get("errors") or data.get("msg") or "用户名或密码错误"
        raise AuthError(f"IAAA 登录失败：{msg}")

    token = data.get("token")
    if not token:
        raise AuthError("IAAA 未返回 token，无法继续。请改用 --browser。")
    register_secret(token)

    # 用 token 回跳 SSO 校验地址，建立 Blackboard 会话。
    # 注意：发给 IAAA 的 redirUrl 参数必须是注册的 http:// 原值（见 config），
    # 但我们自己这一步 GET 用 https:// 命中同一端点——既能正常建立会话，
    # 又能避开本机代理只拦 http、导致 campus 流量超时的问题。
    rand = random.random()
    validate_url = config.SSO_VALIDATE.replace("http://", "https://", 1)
    try:
        session.get(
            validate_url,
            params={"_rand": rand, "token": token},
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        raise AuthError(f"SSO 校验回跳失败：{exc}") from exc

    if is_session_valid(session):
        _save_cookies(session)
        log.info("IAAA 接口登录成功，会话已建立")
        return True

    raise AuthError(
        "拿到 token 但会话未建立成功（SSO 回跳地址可能已变化）。"
        "可在 .env 设置 PKU_SSO_VALIDATE 覆盖，或改用 --browser。"
    )


# ---------------------------------------------------------------------------
# 路径 2：Playwright 真实浏览器登录后导出 cookie
# ---------------------------------------------------------------------------
def login_playwright(
    session: RateLimitedSession,
    username: str,
    password: str,
    headless: bool = False,
) -> bool:
    """起一个 Chromium 完成登录（自动填表，验证码/异常时留人工 90s 处理），
    再把浏览器 cookie 注入 requests 会话。

    headless=False 时你能看到浏览器并在需要时手动输验证码。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise AuthError(
            "未安装 Playwright。请执行：\n"
            "  pip install playwright\n"
            "  playwright install chromium"
        )

    log.info("正在启动浏览器登录（headless=%s）……", headless)
    home = config.COURSE_BASE + "/"

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=headless)
        except Exception as exc:
            raise AuthError(
                "无法启动 Chromium。若是首次使用浏览器登录，请先执行：\n"
                "  playwright install chromium\n"
                f"原始错误：{exc}"
            ) from exc
        context = browser.new_context(user_agent=config.USER_AGENT)
        page = context.new_page()

        # 访问教学网首页会被重定向到 IAAA 登录页
        page.goto(home, wait_until="domcontentloaded")

        # 尽力自动填表（IAAA 表单字段名历来为 user_name / password）
        for sel in ("#user_name", "input[name='user_name']", "#userName", "input[name='userName']"):
            if page.query_selector(sel):
                page.fill(sel, username)
                break
        for sel in ("#password", "input[name='password']"):
            if page.query_selector(sel):
                page.fill(sel, password)
                break
        for sel in ("#logon_button", "#logon", "button[type='submit']", "input[type='submit']"):
            if page.query_selector(sel):
                try:
                    page.click(sel)
                except Exception:
                    pass
                break

        # 等待跳回教学网域名；若有验证码留时间人工处理
        deadline = time.monotonic() + (10 if headless else 120)
        while time.monotonic() < deadline:
            if "course.pku.edu.cn" in page.url and "iaaa" not in page.url:
                break
            time.sleep(1)

        cookies = context.cookies()
        browser.close()

    # 注入 requests 会话
    for c in cookies:
        session.cookies.set(c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/"))

    if is_session_valid(session):
        _save_cookies(session)
        log.info("浏览器登录成功，cookie 已导出给 requests 复用")
        return True
    raise AuthError("浏览器登录后会话仍无效，请重试（确认账号密码 / 验证码正确）。")


# ---------------------------------------------------------------------------
# 对外统一入口
# ---------------------------------------------------------------------------
def get_authenticated_session(
    force_login: bool = False,
    use_browser: bool = False,
    headless: bool = False,
    no_proxy: bool = False,
) -> RateLimitedSession:
    """返回一个已登录的限速会话。

    优先复用本地缓存的 session；失效或 force_login 时重新登录。
    use_browser=True 直接走 Playwright；否则先试接口，失败自动回退浏览器。
    no_proxy=True 时忽略系统/环境代理直连（适合校内代理无法访问教学网的情况）。
    默认 trust_env=True，会自动沿用系统/环境变量里的代理设置（不硬编码任何代理）。
    """
    session = RateLimitedSession()
    if no_proxy:
        session.trust_env = False
        session.proxies = {}

    if not force_login and _load_cookies(session):
        if is_session_valid(session):
            log.info("复用本地缓存 session（未重新登录）")
            return session
        log.info("缓存 session 已失效，重新登录")

    username, password = load_credentials()

    if use_browser:
        login_playwright(session, username, password, headless=headless)
        return session

    try:
        login_requests(session, username, password)
    except AuthError as exc:
        log.warning("接口登录失败（%s），回退到浏览器登录……", exc)
        login_playwright(session, username, password, headless=headless)
    return session
