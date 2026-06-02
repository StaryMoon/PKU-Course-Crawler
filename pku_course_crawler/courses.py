"""课程列表抓取与模糊匹配（基于 Blackboard 公共 REST API）。

实测 course.pku.edu.cn 已开放 /learn/api/public/v1：
  GET /users/me/courses        -> 当前账号的选课关系（含内部 courseId，如 _94996_1）
  GET /courses/{courseId}      -> 课程详情（name 显示名）

内部 courseId（_NNN_1 形式）同时也是旧版页面 course_id= 参数所需的值，
公告 / 内容接口都用它。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import requests

from . import config
from .utils import get_logger

log = get_logger()


@dataclass
class Course:
    course_id: str          # Blackboard 内部 PK，例如 _94996_1
    name: str               # 课程显示名
    url: str                # courseMain 链接（便于人工在浏览器打开）
    code: str = ""          # 课程代码（如 25262-00001-...），仅展示用
    # 授课教师完整名单，每项形如 "黄得（数学学院）"；取不到为空列表。
    instructor_list: List[str] = field(default_factory=list)

    @property
    def instructors(self) -> str:
        """全部教师，以 "、" 连接，形如 "黄得（数学学院）、王润声（集成电路学院）"。"""
        return "、".join(self.instructor_list)

    def __str__(self) -> str:
        return f"{self.course_id}  {self.name}"


def _get_json(session: requests.Session, url: str, **kw) -> Optional[dict]:
    try:
        r = session.get(url, allow_redirects=True, **kw)
    except requests.RequestException as exc:
        log.debug("REST 请求失败 %s：%s", url, exc)
        return None
    ctype = r.headers.get("Content-Type", "")
    if r.status_code != 200 or "json" not in ctype:
        log.debug("REST 非预期响应 %s：status=%s ctype=%s", url, r.status_code, ctype)
        return None
    try:
        return r.json()
    except ValueError:
        return None


def fetch_courses(session: requests.Session, with_instructors: bool = False) -> List[Course]:
    """抓取当前账号可访问的全部课程。

    with_instructors=True 时额外查询每门课的授课教师（多一次请求/课，仅在
    需要展示时开启，如 --list-courses 或课程选择菜单）。
    """
    data = _get_json(session, f"{config.REST_BASE}/users/me/courses")
    if not data:
        log.warning("无法通过 REST 获取选课列表（接口可能未开放或会话失效）。")
        return []

    memberships = data.get("results", [])
    courses: List[Course] = []
    for m in memberships:
        # 跳过已被禁用的课程注册
        if (m.get("availability") or {}).get("available") == "Disabled":
            continue
        cid = m.get("courseId")
        if not cid:
            continue
        detail = _get_json(
            session,
            f"{config.REST_BASE}/courses/{cid}",
            params={"fields": "id,courseId,name"},
        ) or {}
        name = detail.get("name") or detail.get("courseId") or cid
        inst_list = _fetch_instructors(session, cid) if with_instructors else []
        courses.append(Course(
            course_id=cid,
            name=name,
            code=detail.get("courseId", ""),
            instructor_list=inst_list,
            url=f"{config.COURSE_BASE}/webapps/blackboard/execute/courseMain?course_id={cid}",
        ))

    courses.sort(key=lambda c: c.name)
    log.info("共发现 %d 门可访问课程", len(courses))
    return courses


def _fetch_instructors(session: requests.Session, cid: str) -> List[str]:
    """查询课程授课教师，返回每项形如 "黄得（数学学院）" 的列表。
    任何异常都返回 []，不中断课程列表。

    实测北大 REST 把教师**姓名**放在 name.given、**院系**放在 name.family
    （jobTitle/department 均为 null）。两者是分开的字段，故用全角括号清晰拼接；
    缺院系时只显示姓名。
    """
    try:
        data = _get_json(
            session,
            f"{config.REST_BASE}/courses/{cid}/users",
            params={"role": "Instructor", "expand": "user", "fields": "user"},
        )
        out: List[str] = []
        for u in (data or {}).get("results", []):
            nm = (u.get("user") or {}).get("name") or {}
            given = (nm.get("given") or "").strip()
            family = (nm.get("family") or "").strip()
            if given and family:
                out.append(f"{given}（{family}）")
            elif given or family:
                out.append(given or family)
        return list(dict.fromkeys(out))
    except Exception:  # noqa: BLE001 教师信息拿不到不应影响主流程
        return []


def match_courses(courses: List[Course], keyword: str) -> List[Course]:
    """按关键词/课程ID 模糊匹配。

    任一命中即可：
      - keyword 恰好等于内部 course_id（精确优先）
      - keyword 是 course_id / 课程代码的子串
      - keyword（忽略大小写）是课程名的子串
    """
    if not keyword:
        return []
    kw = keyword.strip()
    kw_lower = kw.lower()

    exact = [c for c in courses if c.course_id == kw]
    if exact:
        return exact

    return [
        c
        for c in courses
        if kw in c.course_id or kw in c.code or kw_lower in c.name.lower()
    ]
