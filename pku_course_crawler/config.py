"""集中存放所有可配置常量。

站点（IAAA / Blackboard）升级后通常只需要改动本文件，无需动业务逻辑。
所有 URL 都允许通过环境变量覆盖，方便在不同部署 / 镜像下复用。
"""
from __future__ import annotations

import os

# ---------------------------------------------------------------------------
# IAAA 统一身份认证
# ---------------------------------------------------------------------------
# 登录接口：POST 表单 -> 返回 JSON {"success": true, "token": "..."}
IAAA_OAUTH_LOGIN = os.getenv(
    "PKU_IAAA_OAUTH_LOGIN",
    "https://iaaa.pku.edu.cn/iaaa/oauthlogin.do",
)

# 教学网在 IAAA 注册的 appid
IAAA_APPID = os.getenv("PKU_IAAA_APPID", "blackboard")

# ---------------------------------------------------------------------------
# Blackboard 教学网
# ---------------------------------------------------------------------------
COURSE_BASE = os.getenv("PKU_COURSE_BASE", "https://course.pku.edu.cn").rstrip("/")

# Blackboard 公共 REST API 根。实测教学网已开放，返回标准 JSON，
# 比抓 HTML 稳得多，且自带 created/modified 日期，便于按日期过滤。
REST_BASE = f"{COURSE_BASE}/learn/api/public/v1"

# IAAA 拿到 token 后回跳的 SSO 校验地址（会写入 Blackboard 会话 cookie）。
# ⚠ 这个值必须与 IAAA 为本 appid 注册的 redirectUrl 逐字符一致，否则会报
#    E12 "App's redirect URL is NOT correct."。
#    实测教学网注册的就是 http://（注意是 http 不是 https），由 login.html
#    的隐藏表单确认；写成 https:// 会被 IAAA 拒绝。
#    站点升级后若变化，用 .env 里的 PKU_SSO_VALIDATE 覆盖即可。
SSO_VALIDATE = os.getenv(
    "PKU_SSO_VALIDATE",
    "http://course.pku.edu.cn/webapps/bb-sso-BBLEARN/execute/authValidate/campusLogin",
)

# 登录后用来判断 session 是否仍有效的受保护页面：
# 已登录会返回门户内容；未登录会被 302 重定向到 iaaa 登录页。
SESSION_PROBE = os.getenv(
    "PKU_SESSION_PROBE",
    f"{COURSE_BASE}/webapps/portal/execute/tabs/tabAction?tab_tab_group_id=_1_1",
)

# 课程列表所在的门户标签页（"我的课程"）。不同账号 module/tab id 可能不同，
# courses.py 不依赖具体 id，而是从页面里正则抓取所有 course_id 链接，
# 这里列出几个候选页面依次尝试以提高命中率。
COURSE_LIST_PAGES = [
    f"{COURSE_BASE}/webapps/portal/execute/tabs/tabAction?tab_tab_group_id=_2_1",
    f"{COURSE_BASE}/webapps/portal/execute/tabs/tabAction?tab_tab_group_id=_1_1",
    f"{COURSE_BASE}/webapps/portal/execute/defaultTab",
]

# 公告接口（按课程列出全部公告，含发布日期）
ANNOUNCEMENT_URL = f"{COURSE_BASE}/webapps/blackboard/execute/announcement"

# 课程左侧菜单（返回内容区/工具的链接树）
COURSE_MENU_URL = f"{COURSE_BASE}/webapps/blackboard/execute/courseMenu"

# 内容列表页（文档、作业等都挂在内容区下）
LIST_CONTENT_URL = f"{COURSE_BASE}/webapps/blackboard/content/listContent.jsp"

# ---------------------------------------------------------------------------
# 课堂回放（流媒体）
# ---------------------------------------------------------------------------
# 教学网用 bb-streammedia-hqy 建块挂载“课堂实录/回放”。
# 链路：videoList.action 列出回放(每条是 playVideo.action?token=JWT) →
#       playVideo 内嵌 yjapise 签名 SSO，转到 onlineroomse 播放器(带 auth_data) →
#       onlineroomse courseapi 用 auth_data 取 sub_content.save_playback，
#       其中 m3u8 地址里的 HASH 可拼成稳定下载直链 downloadVideo.action?resourceId=HASH。
STREAMMEDIA_BASE = f"{COURSE_BASE}/webapps/bb-streammedia-hqy-BBLEARN"
VIDEO_LIST_URL = f"{STREAMMEDIA_BASE}/videoList.action"
PLAY_VIDEO_URL = f"{STREAMMEDIA_BASE}/playVideo.action"
DOWNLOAD_VIDEO_URL = f"{STREAMMEDIA_BASE}/downloadVideo.action"

# onlineroomse 播放系统（回放真正的元信息接口所在），可被环境变量覆盖
ONLINEROOM_BASE = os.getenv("PKU_ONLINEROOM_BASE", "https://onlineroomse.pku.edu.cn").rstrip("/")
SUB_INFO_API = f"{ONLINEROOM_BASE}/courseapi/v2/schedule/get-sub-info-by-auth-data"

# ---------------------------------------------------------------------------
# 请求行为
# ---------------------------------------------------------------------------
USER_AGENT = os.getenv(
    "PKU_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
)

# 请求间隔（秒）：在 [MIN, MAX] 间随机休眠，规避风控
REQUEST_DELAY_MIN = float(os.getenv("PKU_REQUEST_DELAY_MIN", "1.0"))
REQUEST_DELAY_MAX = float(os.getenv("PKU_REQUEST_DELAY_MAX", "2.0"))

REQUEST_TIMEOUT = float(os.getenv("PKU_REQUEST_TIMEOUT", "30"))

# 代理绕过：本工具只访问 *.pku.edu.cn（教学网/IAAA/流媒体），这些都是校内/公网
# 可直连的站点。但本机若开了 clash 等代理（HTTP(S)_PROXY），代理常常无法连通
# 流媒体签名网关 yjapise.pku.edu.cn / onlineroomse.pku.edu.cn（实测 Read timeout），
# 导致回放直链解析失败。这里默认让 *.pku.edu.cn 全部绕过代理直连（实测更快也更稳），
# 代理仍对其它站点（本工具其实不访问）生效。
#   - 校外需要靠代理隧道访问教学网的特殊情况：设 PKU_PROXY_BYPASS="" 关闭绕过。
#   - 想绕过更多/更少域名：设 PKU_PROXY_BYPASS 为逗号分隔的主机名后缀。
PROXY_BYPASS = os.getenv("PKU_PROXY_BYPASS", "pku.edu.cn")

# 下载失败重试次数（大文件回放/弱网下用 Range 续传后重试）
DOWNLOAD_RETRIES = int(os.getenv("PKU_DOWNLOAD_RETRIES", "3"))

# ---------------------------------------------------------------------------
# 本地缓存
# ---------------------------------------------------------------------------
CACHE_DIR = os.getenv("PKU_CACHE_DIR", os.path.join(os.getcwd(), ".pku_cache"))
COOKIE_FILE = os.path.join(CACHE_DIR, "session.pkl")

# 内容类型递归抓取的最大文件夹深度（防止异常情况下无限递归）
MAX_CONTENT_DEPTH = int(os.getenv("PKU_MAX_CONTENT_DEPTH", "6"))

# 环境变量里凭据的键名
ENV_USERNAME = "PKU_USERNAME"
ENV_PASSWORD = "PKU_PASSWORD"
