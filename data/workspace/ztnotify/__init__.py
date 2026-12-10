"""ztnotify —— 禅道 → 钉钉机器人通知工具（纯标准库实现）。

模块划分：
    config          配置加载（.env / 环境变量）
    models          与平台无关的领域模型（Item / Event）
    transport       HTTP 传输层（urllib，可注入假实现用于离线测试）
    zentao_client   禅道 REST API 客户端
    dingtalk        钉钉自定义机器人客户端（加签 + markdown + @）
    formatter       事件 → 钉钉 markdown 文本
    store           sqlite 去重状态库
    scanner         扫描编排（拉取 → 比对 → 推送）
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
