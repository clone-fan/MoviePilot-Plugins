"""Signal 的插件通知类型声明（MoviePilot v3.3.6+ 通知 SDK）。

宿主会对所有已加载插件（含未启用）调用 ``get_notification_types()``，所以
本模块只放纯静态常量：不读配置、不发网络、不依赖实例状态。
"""

from typing import Any, Dict, List, Tuple

from . import rich_notification


# 每个 type 对应一个用户可在「通知模板」里选择的 Signal 通知类别。
# sample_title / sample_text / sample_fields / sample_blocks / variables 用于宿主通知模板设置页的富文本预览样本。
NOTIFICATION_TYPES: Tuple[Dict[str, Any], ...] = (
    {
        "type": "backup",
        "name": "自动备份",
        "description": "自动备份成功、部分成功或失败时发送",
        "sample_title": "自动备份",
        "sample_text": "状态：成功；本地：成功",
        "sample_fields": (
            ("执行状态", "✅ 备份完成", False),
            ("目标数量", "2 处", False),
            ("归档大小", "1.2 GB", False),
            ("异常数", "0 项", False),
        ),
        "sample_blocks": (
            ("投递目标", None, False),
            ("本地归档", "成功", False),
            ("WebDAV 远程", "成功", False),
        ),
        "variables": {"backup_status": "success", "target_count": 2, "backup_size_text": "1.2 GB", "error_count": 0, "success": True},
    },
    {
        "type": "downloader_helper",
        "name": "下载器助手",
        "description": "下载器助手执行完成或异常时发送",
        "sample_title": "下载器助手",
        "sample_text": "下载器助手完成：处理 10 个任务，标签 3，做种 2，清理 1",
        "sample_fields": (
            ("执行状态", "✅ 已完成", False),
            ("扫描任务", "10 个", False),
            ("自动标签", "3 个", False),
            ("恢复做种", "2 个", False),
            ("清理失效", "1 个", False),
            ("异常下载器", "0 个", False),
        ),
        "variables": {"total": 10, "tagged": 3, "seeded": 2, "cleaned": 1, "failed": 0, "success": True},
    },
    {
        "type": "health_check",
        "name": "健康巡查",
        "description": "健康巡查发现异常、完成或恢复时发送",
        "sample_title": "Signal - 健康巡查完成",
        "sample_text": "巡检完成，未发现异常",
        "sample_fields": (
            ("巡查结论", "⚠️ 发现 1 项异常", False),
            ("巡查项数", "7/8 通过", False),
        ),
        "sample_blocks": (
            ("异常项目", None, False),
            ("媒体库存储", "已用 92%（超过 90% 阈值）", False),
        ),
        "variables": {"health_total": 8, "health_passed": 7, "health_failed": 1, "incomplete": 0, "success": False},
    },
    {
        "type": "log_clean",
        "name": "日志清理",
        "description": "插件日志清理完成或异常时发送",
        "sample_title": "日志清理",
        "sample_text": "已清理 5 个日志文件",
        "sample_fields": (
            ("执行状态", "✅ 清理完成", False),
            ("扫描文件", "20 个", False),
            ("已清理", "5 个", False),
            ("涉及体积", "42.6 MB", False),
        ),
        "variables": {"file_count": 20, "cleaned_count": 5, "error_count": 0, "total_size_text": "42.6 MB", "success": True},
    },
    {
        "type": "market_update",
        "name": "插件库同步",
        "description": "插件库同步成功或异常时发送",
        "sample_title": "插件库同步",
        "sample_text": "已同步 2 处插件库配置",
        "sample_fields": (
            ("同步状态", "✅ 已同步", False),
            ("新发现源", "2 个", False),
            ("黑名单拦截", "0 个", False),
            ("无效地址", "0 个", False),
        ),
        "variables": {"new_market_count": 2, "blocked_market_count": 0, "invalid_market_count": 0, "success": True},
    },
    {
        "type": "mp_update",
        "name": "系统更新",
        "description": "MoviePilot 系统更新检查与升级时发送",
        "sample_title": "Signal - 系统更新",
        "sample_text": "发现新版本 3.3.9",
        "sample_fields": (
            ("更新状态", "🚀 发现新版本", False),
            ("当前版本", "v3.3.8", False),
            ("目标版本", "v3.3.9", False),
            ("处理模式", "自动升级", False),
        ),
        "variables": {"local_version": "3.3.8", "latest_version": "3.3.9", "has_update": True, "success": True},
    },
    {
        "type": "plugin_update_reminder",
        "name": "插件更新",
        "description": "插件更新检查、插件自动安装的通知",
        "sample_title": "插件更新检查",
        "sample_text": "发现 2 个可更新插件",
        "sample_fields": (
            ("执行状态", "✅ 完成", False),
            ("可更新插件", "2 个", False),
            ("已自动安装", "1 个", False),
            ("失败项", "0 个", False),
        ),
        "sample_blocks": (
            ("可更新清单", None, False),
            ("Signal", "3.4.3 → 3.5.0（富文本通知与小组件适配）", False),
        ),
        "variables": {"updatable_count": 2, "updated_count": 1, "failed_count": 0, "auto_install": False, "success": True},
    },
    {
        "type": "seed_clean",
        "name": "自动删种",
        "description": "自动删种执行结果的通知",
        "sample_title": "自动删种",
        "sample_text": "自动删种完成：已处理 3 个任务",
        "sample_fields": (
            ("执行状态", "✅ 已暂停", False),
            ("命中候选", "3 个", False),
            ("成功处理", "1 个", False),
            ("失败项", "0 个", False),
        ),
        "variables": {"attempted": 3, "removed": 1, "failed": 0, "verb": "暂停", "success": True},
    },
    {
        "type": "site_stat",
        "name": "站点统计",
        "description": "站点数据统计与站点异常的通知",
        "sample_title": "Signal - 站点统计",
        "sample_text": "站点统计完成",
        "sample_fields": (
            ("统计状态", "✅ 正常", False),
            ("可统计站点", "9/10 站", False),
            ("今日上传", "⬆ 326.4 GB", False),
            ("今日下载", "⬇ 48.2 GB", False),
        ),
        "sample_blocks": (
            ("站点增量明细（示例）", "AGSVPT：⬆ 214.0 GB · ⬇ 31.2 GB\n馒头：⬆ 112.4 GB · ⬇ 17.0 GB", True),
        ),
        "variables": {"site_total": 10, "site_counted": 9, "site_failed": 1, "has_increment": True, "upload_text": "326.4 GB", "download_text": "48.2 GB", "success": True},
    },
    {
        "type": "subscribe_reminder",
        "name": "订阅追新",
        "description": "订阅追新完成、部分失败或异常时发送",
        "sample_title": "Signal - 订阅追新",
        "sample_text": "今日订阅追新 3 项",
        "sample_fields": (
            ("追新状态", "✅ 已更新", False),
            ("今日播出", "3 项", False),
        ),
        "sample_blocks": (
            ("今日追新片单", None, False),
            ("沙丘：预言", "S01E05 今日播出", False),
        ),
        "variables": {"item_count": 3, "is_partial": False, "success": True},
    },
    {
        "type": "subfill",
        "name": "订阅规则填充",
        "description": "订阅规则填充（下载完成、二级分类）的通知",
        "sample_title": "Signal - 订阅规则填充（下载完成）",
        "sample_text": "下载完成填充完成",
        "sample_fields": (
            ("触发来源", "下载完成", False),
            ("执行状态", "✅ 填充完成", False),
            ("影响订阅", "1 个", False),
        ),
        "variables": {"source_label": "下载完成", "filled_count": 1, "success": True},
    },
    {
        "type": "fusion_notify",
        "name": "融合通知（融合卡）",
        "description": "融合通知每日总览卡、栏目动态与订阅日历异常通知",
        "sample_title": "🛰 融合通知 · 每日运维总览",
        "sample_text": "站点 7/8 正常 · 健康巡查 7/7 通过 · 存储空间 36% · 1 个异常 · 1 条更新",
        "sample_fields": (
            ("📡 站点状态", "7/8 正常", False),
            ("❤️ 健康巡查", "7/7 通过", False),
            ("📺 订阅追新", "今日 3 部", False),
            ("💾 存储空间", "36%（正常）", False),
            ("📥 下载入库", "今日 5 项", False),
            ("🔧 维护任务", "备份/巡检已完成", False),
            ("🎬 媒体动态", "Emby 播放中", False),
            ("⬆️ 更新管理", "发现 1 条更新", False),
        ),
        "sample_blocks": (
            ("⚠️ 需要注意（1 个异常 · 1 条更新）", None, False),
            ("馒头站点", "采集超时 · 最后成功 01:28", False),
            ("MoviePilot 更新", "v3.3.8 → v3.3.9 可下载", False),
            ("📡 内容页签 · 站点流量明细（示例）", "AGSVPT：⬆ 182.4 GB · ⬇ 21.0 GB\n馒头：⬆ 96.8 GB · ⬇ 18.5 GB\n观众：⬆ 44.2 GB · ⬇ 8.1 GB\n红豆饭：⬆ 26.6 GB · ⬇ 4.4 GB", True),
            ("⚙️ 系统页签 · 存储与维护明细（示例）", "媒体库：已用 36% ｜ 3.6T / 10.0T\n自动备份：成功（本地 + WebDAV）\n日志清理：已清理 5 个日志文件", True),
        ),
        "variables": {
            "card_date": "2026-12-24",
            "site_summary": "7/8 正常",
            "health_summary": "7/7 通过",
            "storage_summary": "36%",
            "anomaly_count": 1,
            "update_count": 1,
            "error_count": 1,
            "status": "active",
            "success": True,
        },
    },
    {
        "type": "msgnotify",
        "name": "媒体事件通知",
        "description": "外部 webhook 转发的媒体事件通知",
        "sample_title": "媒体事件通知",
        "sample_text": "收到媒体事件",
        "sample_fields": (
            ("媒体服务器", "Emby", False),
            ("用户", "Home", False),
            ("设备", "Apple TV", False),
            ("进度", "42%", False),
        ),
        "variables": {"event_type": "MediaServer", "server_name": "Emby", "user_name": "Home"},
    },
    {
        "type": "command_result",
        "name": "命令执行结果",
        "description": "Signal 命令执行的文字反馈",
        "sample_title": "Signal 命令执行结果",
        "sample_text": "命令执行完成",
        "sample_fields": (
            ("执行命令", "/signal_health", False),
            ("执行状态", "✅ 成功", False),
        ),
        "variables": {"command": "status", "success": True, "task_count": 1},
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
    ("系统更新", "mp_update"),
    ("插件库同步", "market_update"),
    ("插件库更新", "market_update"),
    ("插件更新提醒", "plugin_update_reminder"),
    ("插件更新", "plugin_update_reminder"),
    ("插件自动安装", "plugin_update_reminder"),
    ("自动删种", "seed_clean"),
    ("下载器助手", "downloader_helper"),
    ("订阅规则自动填充", "subfill"),
    ("订阅规则填充", "subfill"),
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


def sample_spec_for(item: Dict[str, Any]) -> rich_notification.RichNotificationSpec:
    """Build the static Apple-grade rich preview spec for one declared notification type."""
    fields = [
        rich_notification.FieldSpec(label=row[0], value=row[1], full_width=bool(row[2]))
        for row in (item.get("sample_fields") or ())
    ]
    blocks = [
        rich_notification.BlockSpec(title=row[0], text=row[1], collapsed=bool(row[2]))
        for row in (item.get("sample_blocks") or ())
    ]
    return rich_notification.build_spec(
        notice_type=item["type"],
        title=item["sample_title"],
        fields=fields,
        blocks=blocks,
        template_vars=item.get("variables") or {},
        timestamp="",
    )


def notification_types() -> List[Any]:
    """Return the static PluginNotificationType declarations for get_notification_types()."""
    from app.sdk.notification import PluginNotificationSample, PluginNotificationType

    results: List[Any] = []
    for item in NOTIFICATION_TYPES:
        sample_kwargs: Dict[str, Any] = {
            "title": item["sample_title"],
            "text": item["sample_text"],
            "variables": dict(item["variables"]),
        }
        rich_content = rich_notification.to_sdk_notification_content(sample_spec_for(item))
        if rich_content is not None:
            sample_kwargs["content"] = rich_content
        results.append(
            PluginNotificationType(
                type=item["type"],
                name=item["name"],
                description=item["description"],
                sample=PluginNotificationSample(**sample_kwargs),
            )
        )
    return results
