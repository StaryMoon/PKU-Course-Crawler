"""北京大学教学网（course.pku.edu.cn / Blackboard）课程内容爬虫。

模块划分：
    config      —— 所有可配置的端点、常量、请求头（站点升级时只改这里）
    utils       —— 通用工具：限速会话、文件名清洗、日志（带密码脱敏）
    datefilter  —— 日期参数解析、发布日期解析与区间过滤
    auth        —— IAAA 统一身份认证登录 + session 本地缓存复用 + Playwright 回退
    courses     —— 课程列表抓取与模糊匹配
    content     —— 公告 / 文档 / 作业 内容抓取
    download    —— 附件下载与断点续传
    storage     —— 输出目录结构与 index.csv
    cli         —— argparse 命令行入口
"""

__version__ = "1.0.0"
