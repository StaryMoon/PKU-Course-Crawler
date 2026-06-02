# PKU 教学网课程下载工具（pku-course-crawler）

一个**可复用、跨机器**的命令行工具：登录北京大学教学网（`course.pku.edu.cn`，基于 Blackboard），
按课程 / 日期 / 类型把课程资料批量抓到本地，并为每门课生成 `index.csv` 清单。

**可下载的内容：**

- **课件**（document）—— 课程内容区里的文档及其附件
- **作业附件**（assignment）—— 作业说明里挂的文件
- **课堂回放**（playback）—— **一体化下载**：自动解析出稳定下载直链并直接把 `.mp4` 下到本地；
  同时把所有直链导出到 `playback_links.txt` 作为兜底（可改用 IDM 等工具下载）
- **公告**（announcement）—— 默认不抓，可显式开启

**特点：**

- 通过北大统一身份认证（IAAA）登录，账号密码只从 `.env` / 环境变量读取，**绝不硬编码、绝不写进日志**
- 登录后缓存 session，下次运行若仍有效则直接复用
- 课程匹配“确认到唯一一门”：关键词命中多门时列出候选让你选，或用 `--course-id` 精确指定
- 可交互式逐条挑选要下载的内容（`--interactive`）
- 大文件稳下：流式写入 + 失败重试 + 断点续传（整文件级）
- 请求间隔随机 1–2 秒；对 `*.pku.edu.cn` 自动绕过本机代理直连
- 模块化：登录 / 课程列表 / 内容抓取 / 下载 / 日期过滤各自独立，可单独 import 复用

---

## 安装

需要 **Python ≥ 3.10**（受 `truststore` 限制；已在 3.13 上验证）。

```powershell
# 1.（可选）创建虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # Windows PowerShell
# source .venv/bin/activate       # macOS / Linux

# 2. 安装依赖
pip install -r requirements.txt

# 3. 配置凭据：复制 .env.example 为 .env，填入学号密码
```

`.env` 内容：

```
PKU_USERNAME=你的学号
PKU_PASSWORD=你的密码
```

`.env` 已被 `.gitignore` 忽略，不会被提交；密码与登录 token 会在日志中自动脱敏为 `***`。
也可改用环境变量 `PKU_USERNAME` / `PKU_PASSWORD`。

> **Playwright 为可选后备**：课件 / 作业 / 课堂回放全部用纯 `requests`，开箱即用、无需浏览器。
> 只有在“接口登录失败、需走真实浏览器登录”这一后备场景才需要它，到时再手动装：
>
> ```powershell
> pip install playwright==1.49.1
> playwright install chromium
> ```

---

## 用法

```text
python -m pku_course_crawler [选项]
```

| 选项 | 说明 |
| --- | --- |
| `--list-courses` | 只列出可访问的全部课程（ID + 课程名 + 教师），不爬取 |
| `--course KEYWORD` | 课程名关键词或课程ID（模糊匹配；命中多门会让你选一门） |
| `--course-id _NNN_1` | 课程ID精确指定，跳过关键词匹配 |
| `--type ...` | 内容类型，可多选：`announcement` / `document` / `assignment` / `playback` / `all`。**默认 `document assignment playback`**（不含公告）；传 `all` 额外包含公告 |
| `--start YYYY-MM-DD` | 起始日期 |
| `--end YYYY-MM-DD` | 结束日期 |
| `--date YYYY-MM-DD` | 单个日期（等价 start=end=该日期；与 `--start/--end` 互斥） |
| `--max-size MB` | 跳过超过该大小(MB)的附件/回放，仍在 index.csv 记为 SKIPPED；默认不限 |
| `--interactive`（`--select`） | 交互式选择：先列出条目再按编号挑（单个/多个/范围/全选/取消） |
| `--playback-links-only` | 课堂回放只导直链到 `playback_links.txt`，不下载本体 |
| `-o, --output DIR` | 本地输出目录（默认 `./downloads`） |
| `--no-proxy` | 忽略系统/环境代理，全部直连 |
| `--browser` / `--headless` | 走真实浏览器登录 / 浏览器登录时无界面（验证码、接口直登失败时用） |
| `--relogin` | 忽略本地缓存强制重新登录 |
| `-v, --verbose` | 输出调试日志 |

### 各选项示例

**查看课程**

```powershell
# 列出我能访问的所有课程（含 ID 和授课教师），先拿到课程ID
python -m pku_course_crawler --list-courses
```

**按范围下载**

```powershell
# 关键词匹配（命中多门会让你选一门），默认抓 课件+作业+回放
python -m pku_course_crawler --course 高等数学

# 课程ID精确指定，免去关键词匹配
python -m pku_course_crawler --course-id _94996_1

# 日期范围：只抓 5 月的内容（对回放同样生效）
python -m pku_course_crawler --course-id _94996_1 --start 2026-05-01 --end 2026-05-31
# 只抓某一天
python -m pku_course_crawler --course-id _94996_1 --date 2026-05-19

# 输出到指定目录
python -m pku_course_crawler --course-id _94996_1 -o D:\pku
```

**交互 / 筛选**

```powershell
# 交互式挑选：先列出所有条目，再输入编号（如 1,3-5）只下选中的
python -m pku_course_crawler --course 高等数学 --interactive

# 只抓课件和作业（不抓回放）
python -m pku_course_crawler --course-id _94996_1 --type document assignment
# 用 all 把公告也抓上
python -m pku_course_crawler --course-id _94996_1 --type all

# 跳过超过 200MB 的文件（仍记入 index.csv 标 SKIPPED）
python -m pku_course_crawler --course-id _94996_1 --max-size 200
```

**回放**

```powershell
# 默认一体化下载回放本体（同时导出直链备查）
python -m pku_course_crawler --course 高等数学 --type playback

# 回放只导直链、不下本体（之后用 IDM 等批量下载 playback_links.txt）
python -m pku_course_crawler --course-id _94996_1 --type playback --playback-links-only
```

**网络**

```powershell
# 身处“必须经代理才能访问教学网”的网络时，关掉默认的 pku 直连绕过
$env:PKU_PROXY_BYPASS = ""
python -m pku_course_crawler --course-id _94996_1
# 或彻底不走任何代理
python -m pku_course_crawler --course-id _94996_1 --no-proxy
```

### 日期逻辑

| 传参 | 含义 |
| --- | --- |
| 不传任何日期 | 抓全部 |
| 只传 `--start` | 该日期至今 |
| 只传 `--end` | 最早至该日期 |
| 传 `--date` | 只抓当天 |

> 解析不到发布日期的内容默认**保留**（宁可多抓不漏抓）。

### 交互式选择（`--interactive`）

加上 `--interactive` 后，工具会先按 `--type` 和日期范围把待下载条目列出来：
课件 / 作业按它们在教学网里的**原始栏目/文件夹层级**缩进分组，公告 / 回放各自成组，
编号全局连续。然后输入编号挑选：

```
选择要下载的编号：单个 3 | 多个 1,3,5 | 范围 2-8 | 全选 all | 取消 q
```

只下载选中的条目，其余跳过。不加 `--interactive` 时按 type + 日期范围全下。

---

## 课堂回放（重点）

`--type playback` 会枚举课程的全部课堂回放，自动复现“播放器签名 SSO → 流媒体接口”链路，
解析出**稳定下载直链**，并：

- **默认一体化下载** `.mp4` 到 `课程/` 目录（纯 `requests`，无需浏览器）；
- **同时**始终把所有直链写到课程目录下的 `playback_links.txt`，零成本留一份备查 / 可整份导入 IDM；
- 加 `--playback-links-only` 则只导链接、不下本体。

### 回放文件命名

格式为 **`课程名_教师_日期_周几.mp4`**（下划线连接，不含课次），例如：

```
程序设计实习_杨帅_2026-05-29_周五.mp4
高等数学A（二）_黄得_2026-05-19_周二.mp4
```

- 星期几按日期自动算出。
- 课程名自动去掉**学期标签**（如 `(25-26学年第2学期)`），保留其它括号信息（如 `(实验班)`、`(二)`）。
- 缺失字段自动省略（不出现 `_None_`）：无教师 → `课程名_日期_周几.mp4`；全缺 → `回放_日期_周几.mp4`。
- 同名去重：同课同师同日的多个回放自动追加 `_2`、`_3`，绝不覆盖。
- `index.csv` 仍保留完整原始标题（含课次/精确时间/教师）。

### ⚠ 体积提醒

课堂回放通常**每个 1–2 GB**，一门课一学期可能有几十个（例如某门高数 25 个回放 ≈ 40+ GB）。
**默认会一体化下载本体**，不加限制很容易塞满硬盘。建议：

- 用 `--start/--end` 或 `--date` **限定日期范围**，分批下载；
- 用 `--interactive` 只挑需要的几条；
- 用 `--max-size` 设上限，超大回放会被跳过但其直链仍写入 `playback_links.txt` 和 `index.csv`（标 SKIPPED）；
- 想交给 IDM 多线程下载时，用 `--playback-links-only` 只导链接。

> 断点续传：教学网回放下载接口**不返回 `Accept-Ranges`、且忽略 `Range`**（对半截续传请求会
> 重发整个文件）。因此**已完整下载的文件**重跑会跳过；**下到一半中断的文件**无法从断点续传、
> 会从头重下（工具会安全截断重写，不损坏文件）。同样地 IDM 对这些回放也无法真正断点续传/多线程
> ——这是服务端限制，非本工具所致。

---

## 输出结构

所有内容（课件 / 作业 / 回放 / 公告）一律**平铺**在课程目录下，**不建日期子文件夹**：

```
downloads/
└── 高等数学A（二）(25-26学年第2学期)/        # 文件夹用完整课程名
    ├── index.csv                              # 内容清单（见下）
    ├── playback_links.txt                     # 每行一个回放直链（有回放时生成）
    ├── 第一讲-绪论.pptx
    ├── 高等数学A（二）_黄得_2026-05-19_周二.mp4
    └── 课程公告.txt
```

**`index.csv` 字段**（`utf-8-sig` 编码，Excel 打开中文不乱码）：

| 列 | 含义 |
| --- | --- |
| 标题 | 内容原始标题（回放含课次/时间/教师等完整信息） |
| 发布日期 | `YYYY-MM-DD`，解析不到为空 |
| 内容类型 | 公告 / 文档 / 作业 / 课堂回放 |
| 本地路径 | 相对 `downloads/` 的文件路径；或 `SKIPPED (超过 --max-size)` / `(下载失败)` / `(链接见 playback_links.txt)` |
| 原始链接 | 附件/回放的源链接 |

- 不建日期文件夹：发布日期记录在 `index.csv`，回放文件名本身也含日期，不丢时间信息。
- 同名去重：同一课程目录内同名文件（不论类型）自动加 `_2`、`_3`，绝不覆盖。
- 无附件的纯文本内容（如纯文字公告）会存成 `.txt`，同样记入 `index.csv`。
- `playback_links.txt`：每行一个回放直链，方便整份导入 IDM 批量下载。

---

## 其他环境运行说明（换机器 / 分享给别人时看这里）

本工具不含任何写死的本机 IP / 端口 / 代理地址 / 绝对路径，缓存与输出都用相对路径，
任何装好依赖、有北大账号、能连教学网的机器都能直接跑。要点：

- **没有任何代理的机器**：开箱即直连 `*.pku.edu.cn`，无需配置。
- **必须经代理才能访问教学网的网络**（代理本身能到 pku）：本工具默认让 pku 绕过代理，反而连不上
  —— 设 `PKU_PROXY_BYPASS=""` 关闭绕过，让流量改走代理。
- **本机开了 clash 等只代理国际流量的代理**：保持默认即可（pku 自动直连，不受代理影响）。
- **Python 版本**：需 **≥ 3.10**（`truststore` 要求）；更低版本 `pip install` 会因装不上 truststore 失败。
- **TLS / truststore**：用操作系统证书库补全 `course.pku.edu.cn` 不完整的证书链（Windows 尤其有效）。
  代码对它 `try/except` 优雅降级——装不上/inject 失败会自动回退标准 `certifi`。
  - 非 Windows（macOS / Linux）同样支持（需 3.10+），无需额外操作。
  - 若极简 Linux 仍报 `unable to get local issuer certificate`，多为系统 CA 不全：
    装系统根证书（如 `apt install ca-certificates`）或 `pip install -U certifi` 后重试。

可用环境变量覆盖端点/行为：`PKU_SSO_VALIDATE`、`PKU_COURSE_BASE`、`PKU_IAAA_APPID`、
`PKU_ONLINEROOM_BASE`、`PKU_PROXY_BYPASS`、`PKU_DOWNLOAD_RETRIES`、`PKU_CACHE_DIR` 等。

---

## 常见问题排查

1. **登录失败 / 课程列表为空** → 加 `-v` 看调试日志确认登录是否成功；接口要验证码或返回非 JSON 时
   加 `--browser` 走浏览器登录（首次需先 `playwright install chromium`）。
2. **报 `E12 redirect URL is NOT correct`** → 用浏览器开
   `course.pku.edu.cn/webapps/bb-sso-BBLEARN/login.html`，查看隐藏表单里的 `redirectUrl`，
   在 `.env` 设 `PKU_SSO_VALIDATE` 为该值（注意 http/https）。
3. **SSL 报 `unable to get local issuer certificate`** → 见上方“其他环境运行说明 / TLS”。
4. **回放解析超时 / 回放列表为空** → 多半是本机代理拦了 `yjapise`/`onlineroomse`；
   本工具默认已绕过，若仍异常可 `--no-proxy` 或检查 `PKU_PROXY_BYPASS`。
5. **某些栏目（学生成果 / 教学成果等）返回 403** → 对学生属正常，会自动跳过。
6. **缓存异常** → 加 `--relogin` 强制重新登录，或删除 `.pku_cache/`。

---

## 合规与使用须知

仅用于下载**你本人有权访问**的课程资料，供个人学习 / 备份；请遵守学校相关网络与数据使用规定，
已内置 1–2 秒请求间隔，请勿调小或并发轰炸服务器。使用风险自负。

<!-- 文档维护：保持请求间隔与合规说明同步更新。 -->
