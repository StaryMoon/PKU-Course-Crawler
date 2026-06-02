"""内容抓取：公告 / 文档 / 作业（基于 Blackboard 公共 REST API）。

REST 端点（均返回 JSON，自带 created/modified 日期）：
  GET /courses/{cid}/announcements                          公告
  GET /courses/{cid}/contents                               顶层内容区
  GET /courses/{cid}/contents/{id}/children                 子内容（递归）
  GET /courses/{cid}/contents/{id}/attachments              内容附件
  下载： /courses/{cid}/contents/{id}/attachments/{aid}/download

每条内容统一抽象成 ContentItem，向上层屏蔽差异。
"""
from __future__ import annotations

import base64
import datetime as _dt
import json
import re
from dataclasses import dataclass, field
from typing import List, Optional, Set
from urllib.parse import urljoin, urlparse, unquote, parse_qs

import requests
from bs4 import BeautifulSoup
from dateutil import parser as _dtparser

from . import config
from .courses import Course, _get_json
from .utils import get_logger

log = get_logger()

# 内容类型常量
T_ANNOUNCEMENT = "announcement"
T_DOCUMENT = "document"
T_ASSIGNMENT = "assignment"
T_PLAYBACK = "playback"
ALL_TYPES = (T_ANNOUNCEMENT, T_DOCUMENT, T_ASSIGNMENT, T_PLAYBACK)
# 默认聚焦在课件、作业、课堂回放；公告可选但不默认下载
DEFAULT_TYPES = (T_DOCUMENT, T_ASSIGNMENT, T_PLAYBACK)


@dataclass
class Attachment:
    filename: str
    url: str


@dataclass
class ContentItem:
    title: str
    content_type: str
    source_url: str
    publish_date: Optional[_dt.date] = None
    body_text: str = ""
    attachments: List[Attachment] = field(default_factory=list)
    # 该条目在教学网里的父栏目/文件夹层级（面包屑，如 "课程内容 / 2026 / 作业"）。
    # 仅文档/作业（来自内容树）会带；公告/回放为空。
    folder: str = ""
    # 列表展示用的简洁标题（回放专用，如 "2026-05-29 周五 第7-8节"）。
    # 为空则展示时回退到 title；index.csv 始终用完整的 title，不受影响。
    display_title: str = ""


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _iso_date(value: Optional[str]) -> Optional[_dt.date]:
    """解析 ISO8601（如 2026-03-04T07:34:57.000Z）为 date。"""
    if not value:
        return None
    try:
        return _dtparser.isoparse(value).date()
    except (ValueError, TypeError):
        return None


def _html_to_text(html: Optional[str]) -> str:
    if not html:
        return ""
    return BeautifulSoup(html, "lxml").get_text("\n", strip=True)


def _extract_embedded_files(html: Optional[str], base_url: str) -> List[Attachment]:
    """从内容/公告正文 HTML 里提取内嵌的 bbcswebdav 文件链接。"""
    if not html:
        return []
    out: List[Attachment] = []
    seen: Set[str] = set()
    soup = BeautifulSoup(html, "lxml")
    # 只取 <a> 链接的文件：作者主动链接的才是真附件；<img> 多为正文内嵌的
    # 装饰图/图标，且其签名 URL 常已过期（下载会 404），不作为附件。
    for tag in soup.find_all("a", href=True):
        href = tag["href"]
        if "bbcswebdav" not in href:
            continue
        url = urljoin(base_url, href)
        if url in seen:
            continue
        seen.add(url)
        name = tag.get_text(strip=True) or _filename_from_url(url)
        out.append(Attachment(filename=name, url=url))
    return out


def _filename_from_url(url: str) -> str:
    path = urlparse(url).path
    return unquote(path.rsplit("/", 1)[-1]) or "attachment"


def _course_view_url(cid: str, content_id: str) -> str:
    return (f"{config.COURSE_BASE}/webapps/blackboard/content/listContent.jsp"
            f"?course_id={cid}&content_id={content_id}")


# ---------------------------------------------------------------------------
# 公告
# ---------------------------------------------------------------------------
def fetch_announcements(session: requests.Session, course: Course) -> List[ContentItem]:
    data = _get_json(session, f"{config.REST_BASE}/courses/{course.course_id}/announcements")
    if not data:
        log.debug("课程[%s] 无公告或接口不可用", course.name)
        return []

    base = config.COURSE_BASE
    items: List[ContentItem] = []
    for a in data.get("results", []):
        body_html = a.get("body", "")
        # 发布日期优先用 availability.duration.start，其次 created
        start = ((a.get("availability") or {}).get("duration") or {}).get("start")
        pub = _iso_date(start) or _iso_date(a.get("created"))
        items.append(ContentItem(
            title=a.get("title") or "(无标题公告)",
            content_type=T_ANNOUNCEMENT,
            source_url=f"{base}/webapps/blackboard/execute/announcement"
                       f"?method=search&context=course&course_id={course.course_id}",
            publish_date=pub,
            body_text=_html_to_text(body_html),
            attachments=_extract_embedded_files(body_html, base),
        ))
    log.info("课程[%s] 公告 %d 条", course.name, len(items))
    return items


# ---------------------------------------------------------------------------
# 文档 / 作业（递归遍历内容树）
# ---------------------------------------------------------------------------
# 设计：用 REST 枚举内容树（可靠地拿到 标题/类型/created/modified 日期），
# 但**附件文件改从每个文件夹的 listContent.jsp HTML 里按内容ID 抓取**——
# 因为实测 REST 的 attachments 接口对作业/部分文档返回空，而 HTML 页面里
# 每个 <li id="contentListItem:_NNN_1"> 都带着真实的 bbcswebdav 文件链接。
def fetch_content_items(
    session: requests.Session,
    course: Course,
    want_documents: bool,
    want_assignments: bool,
) -> List[ContentItem]:
    out: List[ContentItem] = []
    visited: Set[str] = set()

    top = _get_json(session, f"{config.REST_BASE}/courses/{course.course_id}/contents")
    if not top:
        log.debug("课程[%s] 内容树不可用", course.name)
        return out

    for node in top.get("results", []):
        _walk(session, course, node, {}, out, visited,
              want_documents, want_assignments, depth=0, path=[])

    docs = sum(1 for i in out if i.content_type == T_DOCUMENT)
    asgs = sum(1 for i in out if i.content_type == T_ASSIGNMENT)
    log.info("课程[%s] 文档 %d 条，作业 %d 条", course.name, docs, asgs)
    return out


def _walk(
    session: requests.Session,
    course: Course,
    node: dict,
    parent_attach_map: dict,
    out: List[ContentItem],
    visited: Set[str],
    want_documents: bool,
    want_assignments: bool,
    depth: int,
    path: List[str],
) -> None:
    content_id = node.get("id")
    if not content_id or content_id in visited or depth > config.MAX_CONTENT_DEPTH:
        return
    visited.add(content_id)

    handler = (node.get("contentHandler") or {}).get("id", "")
    is_folder = "folder" in handler
    is_assignment = "assignment" in handler
    title = node.get("title") or "(无标题)"
    pub = _iso_date(node.get("modified")) or _iso_date(node.get("created"))

    if not is_folder:
        ctype = T_ASSIGNMENT if is_assignment else T_DOCUMENT
        want = want_assignments if is_assignment else want_documents
        if want:
            # 附件来自父文件夹的 listContent HTML（按内容ID 映射），REST 兜底
            attachments = list(parent_attach_map.get(content_id, []))
            if not attachments:
                attachments = _fetch_attachments_rest(session, course.course_id, content_id)
            attachments += _extract_embedded_files(node.get("body"), config.COURSE_BASE)
            out.append(ContentItem(
                title=title,
                content_type=ctype,
                source_url=_course_view_url(course.course_id, content_id),
                publish_date=pub,
                body_text=_html_to_text(node.get("body")),
                attachments=attachments,
                folder=" / ".join(path),   # 父栏目/文件夹层级面包屑
            ))

    # 递归子节点：先抓本文件夹的 HTML 附件映射，再用 REST 枚举子项。
    # 进入子节点时把当前文件夹标题压入 path，子项即记录到完整层级。
    if node.get("hasChildren"):
        child_map = _listcontent_attachment_map(session, course.course_id, content_id)
        children = _get_json(
            session,
            f"{config.REST_BASE}/courses/{course.course_id}/contents/{content_id}/children",
        )
        for child in (children or {}).get("results", []):
            _walk(session, course, child, child_map, out, visited,
                  want_documents, want_assignments, depth + 1, path + [title])


_LI_ID_RE = re.compile(r"contentListItem:(_\d+_\d+)")


def _listcontent_attachment_map(
    session: requests.Session, cid: str, folder_id: str
) -> dict:
    """抓取某文件夹的 listContent.jsp，返回 {内容ID: [Attachment, ...]}。

    每个 <li id="contentListItem:_NNN_1"> 内的 bbcswebdav 链接即该项的附件文件。
    """
    try:
        r = session.get(
            config.LIST_CONTENT_URL,
            params={"course_id": cid, "content_id": folder_id},
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        log.debug("listContent 抓取失败 %s：%s", folder_id, exc)
        return {}
    if r.status_code != 200:
        return {}

    soup = BeautifulSoup(r.text, "lxml")
    container = soup.select_one("#content_listContainer") or soup
    result: dict = {}
    for li in container.find_all("li"):
        m = _LI_ID_RE.match(li.get("id") or "")
        if not m:
            continue
        item_id = m.group(1)
        atts: List[Attachment] = []
        seen: Set[str] = set()
        for a in li.find_all("a", href=True):
            if "bbcswebdav" not in a["href"]:
                continue
            url = urljoin(r.url, a["href"])
            if url in seen:
                continue
            seen.add(url)
            name = a.get_text(strip=True) or _filename_from_url(url)
            atts.append(Attachment(filename=name, url=url))
        if atts:
            result[item_id] = atts
    return result


def _fetch_attachments_rest(session: requests.Session, cid: str, content_id: str) -> List[Attachment]:
    """REST 附件接口兜底（部分“文件”类型内容用得上）。"""
    data = _get_json(
        session,
        f"{config.REST_BASE}/courses/{cid}/contents/{content_id}/attachments",
    )
    out: List[Attachment] = []
    for f in (data or {}).get("results", []):
        att_id = f.get("id")
        name = f.get("fileName") or att_id or "attachment"
        if not att_id:
            continue
        out.append(Attachment(
            filename=name,
            url=f"{config.REST_BASE}/courses/{cid}/contents/{content_id}"
                f"/attachments/{att_id}/download",
        ))
    return out


# ---------------------------------------------------------------------------
# 课堂回放（流媒体）
# ---------------------------------------------------------------------------
# 思路（纯 requests 复现，无需浏览器）：
#   1) videoList.action 列出本课程所有回放，每条是 playVideo.action?token=<JWT>，
#      JWT 载荷里带 recordTime（录制日期）。
#   2) playVideo.action 页面服务端直出一个带 sign+timestamp 的 yjapise 签名 SSO
#      iframe，跟随它会带着 auth_data 跳到 onlineroomse 播放器。
#   3) 用该 auth_data 调 onlineroomse 的 get-sub-info-by-auth-data 接口，拿到
#      sub_content.save_playback；其中 m3u8 地址里的 HASH 拼成稳定下载直链
#      downloadVideo.action?resourceId=HASH（用已登录 course.pku Cookie 即可下载）。
_TOKEN_RE = re.compile(r"playVideo\.action\?token=([A-Za-z0-9_\-\.]+)")
_IFRAME_SRC_RE = re.compile(r'<iframe[^>]+allowfullscreen[^>]+src="([^"]+)"', re.I)
_HASH_RE = re.compile(r"/([0-9a-fA-F]{16,})/\d+/playlist\.m3u8")
_HASH_RE_FALLBACK = re.compile(r"/([0-9a-fA-F]{32})/")


def _jwt_payload(token: str) -> dict:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


def fetch_playbacks(session: requests.Session, course: Course) -> List[ContentItem]:
    """枚举课程所有课堂回放，解析出可下载直链。"""
    try:
        r = session.get(config.VIDEO_LIST_URL,
                        params={"course_id": course.course_id, "mode": "view"},
                        allow_redirects=True)
    except requests.RequestException as exc:
        log.debug("课程[%s] 回放列表请求失败：%s", course.name, exc)
        return []
    if r.status_code != 200 or "videoList" not in r.url:
        log.debug("课程[%s] 无课堂回放入口", course.name)
        return []

    soup = BeautifulSoup(r.text, "lxml")
    seen: Set[str] = set()
    items: List[ContentItem] = []
    for a in soup.find_all("a", href=_TOKEN_RE):
        m = _TOKEN_RE.search(a["href"])
        if not m:
            continue
        token = m.group(1)
        if token in seen:
            continue
        seen.add(token)

        payload = _jwt_payload(token)
        rec_time = payload.get("recordTime", "")
        pub = _iso_date(rec_time.replace(" ", "T")) if rec_time else None
        # 标题：保留整行文本（含 节次/时间/教师 等），供 index.csv 完整记录；
        # 只去掉“观看/下载/播放”等按钮字样。
        row = a.find_parent(["tr", "li", "div"])
        row_text = row.get_text(" ", strip=True) if row else ""
        title = re.sub(r"\s+", " ", re.sub(r"观看|下载|播放", "", row_text)).strip()
        if not title:
            title = f"课堂回放 {pub or rec_time or len(items) + 1}"
        teacher = _extract_teacher(row_text)
        display = _playback_display(title, pub)

        watch_url = f"{config.PLAY_VIDEO_URL}?token={token}"
        dl_url = _resolve_playback_link(session, token)

        att = []
        if dl_url:
            # 文件名：课程名_教师_日期_周几.mp4（下划线连接，不含课次）；缺失字段自动省略，
            # 同名（同课同师同日）的去重在 storage 落盘时统一加序号。
            fname = playback_filename(course.name, teacher, pub)
            att = [Attachment(filename=fname, url=dl_url)]
        items.append(ContentItem(
            title=title,                       # 完整原始信息（含教师/精确时间），写进 index.csv
            content_type=T_PLAYBACK,
            source_url=dl_url or watch_url,   # 优先记直链，拿不到记观看页
            publish_date=pub,
            body_text="",
            attachments=att,
            display_title=display,             # 列表展示用的简洁标题
        ))

    log.info("课程[%s] 课堂回放 %d 条", course.name, len(items))
    return items


_TEACHER_RE = re.compile(r"教师[:：]\s*(.*?)\s*(?:操作[:：]?|$)")
# 节次，如 第7-8节 / 第1-2节 / 第3节
_JIE_RE = re.compile(r"第\s*\d+(?:\s*[-–]\s*\d+)?\s*节")
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _playback_display(title: str, pub) -> str:
    """回放列表/文件名用的简洁标题：'日期 周几 第X-Y节'（如 '2026-05-29 周五 第7-8节'）。
    星期几按日期自动算；节次从原标题提取；去掉重复的时间/教师/操作字样。
    日期缺失则退回原始标题。"""
    parts: List[str] = []
    if pub:
        parts.append(pub.isoformat())
        parts.append(_WEEKDAYS[pub.weekday()])
    m = _JIE_RE.search(title or "")
    if m:
        parts.append(re.sub(r"\s+", "", m.group(0)))
    return " ".join(parts) if parts else (title or "回放")


def _extract_teacher(text: str) -> str:
    """从回放行文本里抽取授课教师姓名（形如 '教师: 黄得 操作:'）。取不到返回 ""。"""
    if not text:
        return ""
    m = _TEACHER_RE.search(text)
    name = (m.group(1) if m else "").strip()
    # 防止把后续字段一起吞进来；姓名一般不含空白
    return name.split()[0] if name else ""


# 匹配一对括号分组（全角 （…） 或半角 (…)），用于剔除“学期标签”。
_BRACKET_GROUP = re.compile(r"（[^（）]*）|\([^()]*\)")


def _clean_course_label(name: str) -> str:
    """把课程显示名清成适合放进文件名的短标签：
    只删除“学期标签”括号分组（内含“学年”或“学期”字样，如 (25-26学年第2学期)），
    其余括号内容一律保留（如 (实验班)(二)(英文班)）。全角/半角括号都处理。
    例：'高等数学A（二）(25-26学年第2学期)' -> '高等数学A（二）'
        '线性代数(实验班)'                  -> '线性代数(实验班)'
        '某课(英文班)(24-25学年第1学期)'    -> '某课(英文班)'"""
    if not name:
        return ""

    def _drop_semester(m: "re.Match") -> str:
        g = m.group(0)
        return "" if ("学年" in g or "学期" in g) else g

    s = _BRACKET_GROUP.sub(_drop_semester, name)
    return re.sub(r"\s+", " ", s).strip()


def playback_filename(course_name: str, teacher: str, pub) -> str:
    """构造回放文件名：课程名_教师_日期_周几.mp4（下划线连接，不含课次）。
    例：'程序设计实习_杨帅_2026-05-29_周五.mp4'。
    缺失的字段自动跳过（不出现 '_None_' / 空标签）；全缺时退化为 '回放[_日期_周几]'。
    不含课次，故同课同师同日的多个回放会重名，由 storage 落盘时统一加 _2/_3 区分。"""
    bits = [b for b in (_clean_course_label(course_name), (teacher or "").strip()) if b]
    core = "_".join(bits) if bits else "回放"
    if pub:
        core = f"{core}_{pub.isoformat()}_{_WEEKDAYS[pub.weekday()]}"
    # sanitize_filename 负责去掉 Windows 非法字符、合并空白
    from .utils import sanitize_filename
    return sanitize_filename(core, default="回放") + ".mp4"


def _resolve_playback_link(session: requests.Session, token: str) -> Optional[str]:
    """复现 playVideo → 签名SSO → onlineroomse 接口，返回 downloadVideo 直链。"""
    try:
        pv = session.get(config.PLAY_VIDEO_URL, params={"token": token}, allow_redirects=True)
        m = _IFRAME_SRC_RE.search(pv.text)
        if not m:
            return None
        # 注意：URL 含 &timestamp=，不能用 html.unescape（&times 会被误转），只还原 &amp;
        signed = m.group(1).replace("&amp;", "&")
        ph = session.get(signed, allow_redirects=True)   # → onlineroomse player?auth_data=...
        q = {k: v[0] for k, v in parse_qs(urlparse(ph.url).query).items()}
        if "auth_data" not in q:
            return None
        api = session.get(config.SUB_INFO_API, params=q,
                          headers={"Referer": ph.url, "X-Requested-With": "XMLHttpRequest"})
        data = api.json()
        if data.get("code") != 0 or not data.get("list"):
            log.debug("回放接口返回异常：code=%s msg=%s", data.get("code"), data.get("msg"))
            return None
        sub = json.loads(data["list"][0].get("sub_content") or "{}")
        sp = sub.get("save_playback") or {}
        contents = sp.get("contents") or ""
        if str(sp.get("is_m3u8", "")).lower() == "yes":
            hm = _HASH_RE.search(contents) or _HASH_RE_FALLBACK.search(contents)
            if hm:
                return f"{config.DOWNLOAD_VIDEO_URL}?resourceId={hm.group(1)}"
            return contents or None   # 退而用 m3u8 本身
        return contents or None
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.debug("解析回放直链失败：%s", exc)
        return None


# ---------------------------------------------------------------------------
# 对外聚合入口
# ---------------------------------------------------------------------------
def fetch_course_content(
    session: requests.Session,
    course: Course,
    types: Set[str],
) -> List[ContentItem]:
    """按所选类型抓取一门课程的全部内容（未做日期过滤，过滤在上层做）。"""
    items: List[ContentItem] = []
    if T_ANNOUNCEMENT in types:
        items.extend(fetch_announcements(session, course))
    if T_DOCUMENT in types or T_ASSIGNMENT in types:
        items.extend(fetch_content_items(
            session, course,
            want_documents=T_DOCUMENT in types,
            want_assignments=T_ASSIGNMENT in types,
        ))
    if T_PLAYBACK in types:
        items.extend(fetch_playbacks(session, course))
    return items
