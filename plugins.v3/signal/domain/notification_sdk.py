"""Signal 的插件通知类型声明（MoviePilot v3.3.6+ 通知 SDK）。

宿主会对所有已加载插件（含未启用）调用 ``get_notification_types()``，所以
本模块只放纯静态常量：不读配置、不发网络、不依赖实例状态。
"""

from typing import Any, Dict, List, Tuple


# 每个 type 对应一个用户可在「通知模板」里选择的 Signal 通知类别。
# sample_title / sample_text / variables 用于宿主通知模板设置页的预览样本。
NOTIFICATION_TYPES: Tuple[Dict[str, Any], ...] = (
    {
        "type": "backup",
        "name": "自动备份",
        "description": "自动备份成功、部分成功或失败时发送",
        "sample_title": "自动备份",
        "sample_text": "状态：成功；本地：成功",
        "variables": {"backup_status": "success", "target_count": 2, "backup_size_text": "1.2 GB"},
    },
    {
        "type": "downloader_helper",
        "name": "下载器助手",
        "description": "下载器助手执行完成或异常时发送",
        "sample_title": "下载器助手",
        "sample_text": "下载器助手完成：处理 10 个任务，标签 3，做种 2，清理 1",
        "variables": {"total": 10, "tagged": 3, "seeded": 2, "cleaned": 1, "failed": 0},
    },
    {
        "type": "health_check",
        "name": "健康巡查",
        "description": "健康巡查发现异常、完成或恢复时发送",
        "sample_title": "Signal - 健康巡查完成",
        "sample_text": "巡检完成，未发现异常",
        "variables": {"health_total": 8, "health_passed": 7, "health_failed": 1},
    },
    {
        "type": "log_clean",
        "name": "日志清理",
        "description": "插件日志清理完成或异常时发送",
        "sample_title": "日志清理",
        "sample_text": "已清理 5 个日志文件",
        "variables": {"file_count": 20, "cleaned_count": 5, "error_count": 0},
    },
    {
        "type": "market_update",
        "name": "插件库同步",
        "description": "插件库同步成功或异常时发送",
        "sample_title": "插件库同步",
        "sample_text": "已同步 2 处插件库配置",
        "variables": {"new_market_count": 2, "blocked_market_count": 0, "invalid_market_count": 0},
    },
    {
        "type": "mp_update",
        "name": "系统更新",
        "description": "MoviePilot 系统更新检查与升级时发送",
        "sample_title": "Signal - 系统更新",
        "sample_text": "发现新版本 3.3.8",
        "variables": {"local_version": "3.3.5", "latest_version": "3.3.8", "has_update": True},
    },
    {
        "type": "plugin_update_reminder",
        "name": "插件更新",
        "description": "插件更新检查、插件自动安装的通知",
        "sample_title": "插件更新检查",
        "sample_text": "发现 2 个可更新插件",
        "variables": {"updatable_count": 2, "updated_count": 1, "failed_count": 0},
    },
    {
        "type": "seed_clean",
        "name": "自动删种",
        "description": "自动删种执行结果的通知",
        "sample_title": "自动删种",
        "sample_text": "自动删种完成：已处理 3 个任务",
        "variables": {"attempted": 3, "removed": 1, "failed": 0},
    },
    {
        "type": "site_stat",
        "name": "站点统计",
        "description": "站点数据统计与站点异常的通知",
        "sample_title": "Signal - 站点统计",
        "sample_text": "站点统计完成",
        "variables": {"site_total": 10, "site_failed": 1, "has_increment": True},
    },
    {
        "type": "subscribe_reminder",
        "name": "订阅追新",
        "description": "订阅追新完成、部分失败或异常时发送",
        "sample_title": "Signal - 订阅追新",
        "sample_text": "今日订阅追新 3 项",
        "variables": {"item_count": 3, "is_partial": False},
    },
    {
        "type": "subfill",
        "name": "订阅规则填充",
        "description": "订阅规则填充（下载完成、二级分类）的通知",
        "sample_title": "Signal - 订阅规则填充（下载完成）",
        "sample_text": "下载完成填充完成",
        "variables": {"source_label": "下载完成", "success": True},
    },
    {
        "type": "fusion_notify",
        "name": "融合卡",
        "description": "融合卡刷新与订阅日历异常的通知",
        "sample_title": "Signal - 融合卡订阅日历异常",
        "sample_text": "融合卡读取订阅日历失败",
        "variables": {"error_count": 1},
    },
    {
        "type": "msgnotify",
        "name": "媒体事件通知",
        "description": "外部 webhook 转发的媒体事件通知",
        "sample_title": "媒体事件通知",
        "sample_text": "收到媒体事件",
        "variables": {"event_type": "MediaServer"},
    },
    {
        "type": "command_result",
        "name": "命令执行结果",
        "description": "Signal 命令执行的文字反馈",
        "sample_title": "Signal 命令执行结果",
        "sample_text": "命令执行完成",
        "variables": {"command": "status", "success": True},
    },
)


_COMPONENT_NOTIFICATION_TYPES = {
    "backup": "backup",
    "downloader_helper": "downloader_helper",
    "fusion_notify": "fusion_notify",
    "health_check": "health_check",
    "log_clean": "log_clean",
    "market_update": "market_update",
    "mp_update": "mp_update",
    "plugin_update": "plugin_update_reminder",
    "plugin_update_reminder": "plugin_update_reminder",
    "seed_clean": "seed_clean",
    "site_stat": "site_stat",
    "subscribe_reminder": "subscribe_reminder",
    "subfill": "subfill",
    "subfill_download": "subfill",
    "subfill_category": "subfill",
    "msgnotify": "msgnotify",
}

_TITLE_NOTIFICATION_TYPES = (
    ("健康巡查", "health_check"),
    ("站点数据", "site_stat"),
    ("站点统计", "site_stat"),
    ("站点异常", "site_stat"),
    ("日志清理", "log_clean"),
    ("备份", "backup"),
    ("MoviePilot更新", "mp_update"),
    ("主程序更新", "mp_update"),
    ("插件库同步", "market_update"),
    ("插件库更新", "market_update"),
    ("插件更新提醒", "plugin_update_reminder"),
    ("插件更新", "plugin_update_reminder"),
    ("插件自动安装", "plugin_update_reminder"),
    ("自动删种", "seed_clean"),
    ("下载器助手", "downloader_helper"),
    ("订阅规则自动填充", "subfill"),
    ("订阅追新", "subscribe_reminder"),
    ("媒体事件", "msgnotify"),
    ("融合卡", "fusion_notify"),
    ("命令执行结果", "command_result"),
)


def notification_type_for(component: Any = "", title: Any = "") -> str:
    """Resolve the declared notification type for a Signal notification."""
    key = str(component or "").strip()
    if key in _COMPONENT_NOTIFICATION_TYPES:
        return _COMPONENT_NOTIFICATION_TYPES[key]
    text = str(title or "")
    for marker, notice_type in _TITLE_NOTIFICATION_TYPES:
        if marker in text:
            return notice_type
    return ""


def sdk_available() -> bool:
    """MoviePilot v3.3.6+ 才有 app.sdk.notification；旧宿主下要能安全退场。"""
    try:
        import app.sdk.notification  # noqa: F401
    except Exception:
        return False
    return True


def notification_types() -> List[Any]:
    """Return the static PluginNotificationType declarations for get_notification_types()."""
    try:
        from app.sdk.notification import PluginNotificationSample, PluginNotificationType
    except Exception:
        return []

    return [
        PluginNotificationType(
            type=item["type"],
            name=item["name"],
            description=item["description"],
            sample=PluginNotificationSample(
                title=item["sample_title"],
                text=item["sample_text"],
                variables=dict(item["variables"]),
            ),
        )
        for item in NOTIFICATION_TYPES
    ]
