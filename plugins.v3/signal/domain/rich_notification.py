"""Apple-grade structured rich notification builders for MoviePilot v3.3.6+ SDK.

Pure domain module: no imports from application, infrastructure, presentation,
or adapters. Produces both:

1. Channel-agnostic MoviePilot ``NotificationContent`` payloads (rendered by
   MoviePilot v3.3.6+ into Telegram ``RICH_HTML`` tables / ``<blockquote expandable>``
   / ``<footer>``, Feishu native table cards, Slack Block Kit, Discord Embeds,
   and clean plain-text fallbacks for AppPush / WebPush / message history).
2. JSON-safe ``template_vars`` matching Signal's declared ``NOTIFICATION_TYPES``
   so user-authored ``pluginMessage:Signal`` templates always receive real data.
3. Telegram Bot API 10.1 explicit-block ``rich_message`` payloads for ordinary
   interactive notifications (``plugin_update``, ``mp_update``, ``market_update``,
   ``site_stat``) with automatic plain-text fallback.
"""

from __future__ import annotations

from dataclasses import dataclass, field, is_dataclass
from datetime import datetime
import ipaddress
import keyword
from math import isfinite
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlsplit

from . import telegram_secrets


# Matches MoviePilot's app/application/messaging/template/plugin.py reserved list.
RESERVED_TEMPLATE_VARS = frozenset({
    "notice",
    "message",
    "meta",
    "mediainfo",
    "torrentinfo",
    "transferinfo",
    "file_extension",
    "episodes_info",
    "include_raw_objects",
    "aggregate_music_album",
    "instance_name",
})

_VALID_VAR_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_MAX_TEMPLATE_DEPTH = 6
_COLLAPSE_ITEM_THRESHOLD = 3
_COLLAPSE_CHAR_THRESHOLD = 240

_MODULE_LABELS: Dict[str, str] = {
    "backup": "自动备份",
    "downloader_helper": "下载器助手",
    "health_check": "健康巡查",
    "log_clean": "日志清理",
    "market_update": "插件库同步",
    "mp_update": "系统更新",
    "plugin_update_reminder": "插件更新",
    "seed_clean": "自动删种",
    "site_stat": "站点统计",
    "subscribe_reminder": "订阅追新",
    "subfill": "订阅规则填充",
    "fusion_notify": "融合通知",
    "msgnotify": "媒体事件",
    "command_result": "命令执行",
}


@dataclass(frozen=True)
class FieldSpec:
    label: str
    value: str
    full_width: bool = False


@dataclass(frozen=True)
class BlockSpec:
    title: Optional[str] = None
    text: Optional[str] = None
    collapsed: bool = False


@dataclass(frozen=True)
class LinkSpec:
    label: str
    url: str


@dataclass(frozen=True)
class RichNotificationSpec:
    """Transport-neutral structured notification before SDK materialization."""

    title: str
    fields: Tuple[FieldSpec, ...] = ()
    blocks: Tuple[BlockSpec, ...] = ()
    links: Tuple[LinkSpec, ...] = ()
    footer: str = ""
    template_vars: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "title": self.title,
            "fields": [
                {"label": item.label, "value": item.value, "full_width": item.full_width}
                for item in self.fields
            ],
            "blocks": [
                {
                    "title": item.title,
                    "text": item.text,
                    **({"collapsed": True} if item.collapsed else {}),
                }
                for item in self.blocks
            ],
        }
        if self.links:
            payload["links"] = [{"label": item.label, "url": item.url} for item in self.links]
        if self.footer:
            payload["footer"] = self.footer
        return payload


def _mask(value: Any, limit: int = 1200) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    return telegram_secrets.telegram_safe_error(text, limit=limit)


def _is_safe_http_url(url: Any) -> bool:
    raw = str(url or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return False
    try:
        parsed = urlsplit(raw)
    except Exception:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and parsed.username is None
        and parsed.password is None
    )


def _format_footer(notice_type: str = "", *, timestamp: Optional[str] = None) -> str:
    module = _MODULE_LABELS.get(str(notice_type or "").strip(), "Signal 运维")
    stamp = timestamp if timestamp is not None else datetime.now().strftime("%H:%M")
    parts = ["Signal", module]
    if stamp:
        parts.append(stamp)
    return " · ".join(parts)


def _clean_fields(items: Iterable[FieldSpec]) -> Tuple[FieldSpec, ...]:
    cleaned: List[FieldSpec] = []
    for item in items:
        label = _mask(item.label, limit=80)
        value = _mask(item.value, limit=320)
        if not label and not value:
            continue
        cleaned.append(FieldSpec(label=label, value=value, full_width=bool(item.full_width)))
    return tuple(cleaned)


def _clean_blocks(items: Iterable[BlockSpec]) -> Tuple[BlockSpec, ...]:
    cleaned: List[BlockSpec] = []
    for item in items:
        title = _mask(item.title, limit=120) if item.title is not None else None
        text = _mask(item.text, limit=3200) if item.text is not None else None
        title = title or None
        text = text or None
        if not title and not text:
            continue
        collapsed = bool(item.collapsed and text)
        cleaned.append(BlockSpec(title=title, text=text, collapsed=collapsed))
    return tuple(cleaned)


def _clean_links(items: Iterable[LinkSpec]) -> Tuple[LinkSpec, ...]:
    cleaned: List[LinkSpec] = []
    seen = set()
    for item in items:
        url = str(item.url or "").strip()
        if not _is_safe_http_url(url) or url in seen:
            continue
        seen.add(url)
        label = _mask(item.label, limit=48) or "查看详情"
        cleaned.append(LinkSpec(label=label, url=url))
    return tuple(cleaned)


def _json_safe(value: Any, depth: int = 0) -> Any:
    if depth >= _MAX_TEMPLATE_DEPTH:
        return _mask(value, limit=200)
    if value is None or type(value) is bool or type(value) is int:
        return value
    if type(value) is float:
        return value if isfinite(value) else None
    if isinstance(value, str):
        return _mask(value, limit=500)
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth + 1) for item in value[:50]]
    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for key, item in list(value.items())[:50]:
            result[str(key)] = _json_safe(item, depth + 1)
        return result
    return _mask(value, limit=300)


def is_public_safe_image_url(url: Any) -> bool:
    """Return True only for credential-free public http(s) URLs safe for Telegram server fetch."""
    raw = str(url or "").strip()
    if not _is_safe_http_url(raw):
        return False
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".lan", ".internal", ".home", ".arpa")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            return False
    except ValueError:
        if "." not in host:
            return False
    sensitive_keys = {"api_key", "apikey", "token", "access_token", "x-emby-token", "x-plex-token", "password", "passwd", "secret", "auth"}
    for key, _val in parse_qsl(parsed.query, keep_blank_values=True):
        if key.strip().lower() in sensitive_keys:
            return False
    return True


def sanitize_template_vars(values: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Return a clean JSON-only copy obeying MoviePilot's plugin template contract."""
    if not isinstance(values, Mapping):
        return {}
    cleaned: Dict[str, Any] = {}
    for key, value in values.items():
        if not isinstance(key, str):
            continue
        if key.startswith("_") or key in RESERVED_TEMPLATE_VARS or keyword.iskeyword(key):
            continue
        if not _VALID_VAR_NAME_RE.match(key):
            continue
        cleaned[key] = _json_safe(value, 0)
    return cleaned


def _real_sdk_class(module: Any, name: str) -> Any:
    cls = getattr(module, name, None)
    if not isinstance(cls, type):
        return None
    if cls.__module__.startswith("unittest.mock"):
        return None
    return cls


def sdk_notification_classes() -> Optional[Tuple[Any, Any, Any, Any]]:
    """Return real MoviePilot ``(NotificationContent, NotificationField, NotificationBlock, NotificationLink)``."""
    try:
        import importlib
        sdk_mod = importlib.import_module("app.sdk.notification")
    except Exception:
        return None
    content_cls = _real_sdk_class(sdk_mod, "NotificationContent")
    field_cls = _real_sdk_class(sdk_mod, "NotificationField")
    block_cls = _real_sdk_class(sdk_mod, "NotificationBlock")
    link_cls = _real_sdk_class(sdk_mod, "NotificationLink")
    if not all((content_cls, field_cls, block_cls, link_cls)):
        return None
    if not (is_dataclass(content_cls) or getattr(content_cls, "__signal_rich_content__", False)):
        return None
    return content_cls, field_cls, block_cls, link_cls


def to_sdk_notification_content(spec: Optional[RichNotificationSpec]) -> Any:
    """Materialize ``RichNotificationSpec`` into MoviePilot's ``NotificationContent``."""
    if spec is None:
        return None
    classes = sdk_notification_classes()
    if classes is None:
        return None
    content_cls, field_cls, block_cls, link_cls = classes
    fields = [
        field_cls(label=item.label, value=item.value, full_width=item.full_width)
        for item in spec.fields
    ]
    blocks = [
        block_cls(title=item.title, text=item.text, collapsed=item.collapsed)
        for item in spec.blocks
    ]
    links = []
    for item in spec.links:
        if not _is_safe_http_url(item.url):
            continue
        try:
            links.append(link_cls(label=item.label, url=item.url))
        except ValueError:
            continue
    return content_cls(
        title=spec.title or None,
        blocks=blocks,
        fields=fields,
        links=links,
        footer=spec.footer or None,
    )


def _detail_block(title: str, lines: Sequence[str], *, force_collapse: bool = False) -> Optional[BlockSpec]:
    cleaned = [line.strip() for line in lines if str(line or "").strip()]
    if not cleaned:
        return None
    body = "\n".join(cleaned)
    should_collapse = force_collapse or len(cleaned) > _COLLAPSE_ITEM_THRESHOLD or len(body) > _COLLAPSE_CHAR_THRESHOLD
    return BlockSpec(title=title, text=body, collapsed=should_collapse)


def _strip_bullet(line: str) -> str:
    return re.sub(r"^\s*[•⦁·\-\*]+\s*", "", str(line or "").strip())


def _parse_kv_line(line: str) -> Optional[Tuple[str, str]]:
    clean = _strip_bullet(line)
    if not clean:
        return None
    for sep in ("：", ":"):
        if sep in clean:
            left, right = clean.split(sep, 1)
            left = left.strip()
            right = right.strip()
            if left and right and len(left) <= 18 and "://" not in left:
                return left, right
    return None


def build_spec(
    *,
    notice_type: str,
    title: str,
    fields: Sequence[FieldSpec] = (),
    blocks: Sequence[BlockSpec] = (),
    links: Sequence[LinkSpec] = (),
    template_vars: Optional[Mapping[str, Any]] = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    return RichNotificationSpec(
        title=_mask(title, limit=120),
        fields=_clean_fields(fields),
        blocks=_clean_blocks(blocks),
        links=_clean_links(links),
        footer=_format_footer(notice_type, timestamp=timestamp),
        template_vars=sanitize_template_vars(template_vars),
    )


# ---------------------------------------------------------------------------
# 14 Dedicated Apple-Grade Notification Builders
# ---------------------------------------------------------------------------


def build_backup_rich(
    data: Optional[Mapping[str, Any]] = None,
    *,
    title: str = "自动备份",
    text: str = "",
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(data or {})
    targets = list(payload.get("targets") or [])
    errors = list(payload.get("errors") or [])
    warnings = list(payload.get("warnings") or [])
    if error:
        errors.append(str(error))
    status = str(payload.get("status") or ("failed" if error else ("success" if payload.get("success") else "failed")))
    status_label = {
        "success": "✅ 备份完成",
        "partial": "⚠️ 部分成功",
        "failed": "❌ 备份失败",
    }.get(status, status)
    size_text = str(payload.get("archive_size_text") or payload.get("backup_size_text") or payload.get("size_text") or "—")
    backup_id = str(payload.get("backup_id") or "")
    fields = [
        FieldSpec("执行状态", status_label),
        FieldSpec("目标数量", f"{len(targets)} 处" if targets else "—"),
        FieldSpec("归档大小", size_text),
        FieldSpec("异常数", f"{len(errors)} 项" if errors else "0 项"),
    ]
    if backup_id:
        fields.append(FieldSpec("备份标识", backup_id, full_width=True))

    blocks: List[BlockSpec] = []
    if targets:
        blocks.append(BlockSpec(title="投递目标"))
        for item in targets[:6]:
            if not isinstance(item, Mapping):
                continue
            raw_target = str(item.get("target") or "").strip().lower()
            default_label = {"local": "本地归档", "webdav": "WebDAV"}.get(raw_target, raw_target or "目标")
            target_name = str(item.get("label") or default_label)
            target_status = str(item.get("status") or "").strip().lower()
            ok = item.get("success") is True or target_status == "success"
            if ok:
                detail = "成功"
            elif target_status == "not_configured":
                detail = "未配置"
            else:
                detail = f"失败：{item.get('error') or item.get('message') or '未知错误'}"
            blocks.append(BlockSpec(title=target_name, text=detail))
    if errors:
        err_block = _detail_block("失败明细", [str(item) for item in errors], force_collapse=len(errors) > 2)
        if err_block:
            blocks.append(err_block)
    if warnings:
        warn_block = _detail_block("提示信息", [str(item) for item in warnings], force_collapse=True)
        if warn_block:
            blocks.append(warn_block)
    if not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'✅' if status == 'success' else '⚠️' if status == 'partial' else '❌'} {title}"
    return build_spec(
        notice_type="backup",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "backup_status": status,
            "target_count": len(targets),
            "backup_size_text": size_text,
            "backup_id": backup_id,
            "error_count": len(errors),
            "success": status == "success",
        },
        timestamp=timestamp,
    )


def build_downloader_helper_rich(
    counts: Optional[Mapping[str, Any]] = None,
    *,
    failed_downloaders: Sequence[str] = (),
    title: str = "下载器助手",
    text: str = "",
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    c = dict(counts or {})
    total = int(c.get("total") or 0)
    tagged = int(c.get("tagged") or 0)
    seeded = int(c.get("seeded") or 0)
    cleaned = int(c.get("cleaned") or 0)
    failed = int(c.get("failed") or (1 if error else 0))
    success = failed == 0 and not error

    fields = [
        FieldSpec("执行状态", "✅ 已完成" if success else "❌ 存在异常"),
        FieldSpec("扫描任务", f"{total} 个"),
        FieldSpec("自动标签", f"{tagged} 个"),
        FieldSpec("恢复做种", f"{seeded} 个"),
        FieldSpec("清理失效", f"{cleaned} 个"),
        FieldSpec("异常下载器", f"{failed} 个"),
    ]
    blocks: List[BlockSpec] = []
    if failed_downloaders:
        err_block = _detail_block("异常下载器明细", list(failed_downloaders), force_collapse=len(failed_downloaders) > 2)
        if err_block:
            blocks.append(err_block)
    elif error:
        blocks.append(BlockSpec(title="错误详情", text=str(error), collapsed=len(str(error)) > 160))
    elif text and total == 0:
        blocks.append(BlockSpec(text=text))

    heading = f"{'✅' if success else '⚠️'} {title}"
    return build_spec(
        notice_type="downloader_helper",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "total": total,
            "tagged": tagged,
            "seeded": seeded,
            "cleaned": cleaned,
            "failed": failed,
            "success": success,
        },
        timestamp=timestamp,
    )


def build_health_check_rich(
    data: Optional[Mapping[str, Any]] = None,
    *,
    alertable_checks: Sequence[Mapping[str, Any]] = (),
    failure_lines: Sequence[str] = (),
    title: str = "Signal - 健康巡查完成",
    text: str = "",
    success: bool = True,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(data or {})
    total = int(payload.get("total") or len(payload.get("checks") or []) or len(alertable_checks))
    if alertable_checks:
        failed = len(alertable_checks)
    elif "alertable_fail" in payload:
        failed = int(payload.get("alertable_fail") or 0)
    elif success:
        failed = 0
    else:
        failed = int(payload.get("fail") or 0)
    passed = int(payload.get("pass") if "pass" in payload else max(0, total - failed))
    incomplete = int(payload.get("incomplete") or 0)

    fields = [
        FieldSpec("巡查结论", "✅ 全部通过" if success and failed == 0 else f"⚠️ 发现 {failed} 项异常"),
        FieldSpec("巡查项数", f"{passed}/{total} 通过" if total else "—"),
    ]
    if incomplete:
        fields.append(FieldSpec("未完成项", f"{incomplete} 项", full_width=True))

    blocks: List[BlockSpec] = []
    if failure_lines:
        lines = [_strip_bullet(line) for line in failure_lines if str(line or "").strip()]
        if len(lines) <= _COLLAPSE_ITEM_THRESHOLD:
            blocks.append(BlockSpec(title="异常项目"))
            for line in lines:
                kv = _parse_kv_line(line)
                if kv:
                    blocks.append(BlockSpec(title=kv[0], text=kv[1]))
                else:
                    blocks.append(BlockSpec(title="异常项", text=line))
        else:
            block = _detail_block(f"异常项目（{len(lines)} 项）", lines, force_collapse=True)
            if block:
                blocks.append(block)
    elif text:
        lines = [_strip_bullet(line) for line in text.splitlines() if line.strip()]
        block = _detail_block("巡查详情", lines, force_collapse=len(lines) > 4)
        if block:
            blocks.append(block)

    heading = f"{'✅' if success and failed == 0 else '⚠️'} {title}"
    return build_spec(
        notice_type="health_check",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "health_total": total,
            "health_passed": passed,
            "health_failed": failed,
            "incomplete": incomplete,
            "success": bool(success and failed == 0),
        },
        timestamp=timestamp,
    )


def build_log_clean_rich(
    data: Optional[Mapping[str, Any]] = None,
    *,
    title: str = "日志清理",
    text: str = "",
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(data or {})
    file_count = int(payload.get("file_count") or 0)
    cleaned = list(payload.get("cleaned") or [])
    errors = list(payload.get("errors") or [])
    if error:
        errors.append(str(error))
    size_text = str(payload.get("total_size_text") or payload.get("candidate_size_text") or "—")
    success = not errors

    fields = [
        FieldSpec("执行状态", "✅ 清理完成" if success else "❌ 清理异常"),
        FieldSpec("扫描文件", f"{file_count} 个"),
        FieldSpec("已清理", f"{len(cleaned)} 个"),
        FieldSpec("涉及体积", size_text),
    ]
    blocks: List[BlockSpec] = []
    if cleaned:
        names = [
            f"{item.get('name') or item} ({item.get('size_text')})" if isinstance(item, Mapping) and item.get("size_text")
            else str(item.get("name") if isinstance(item, Mapping) else item)
            for item in cleaned[:20]
        ]
        block = _detail_block(f"已处理日志（{len(cleaned)} 个）", names, force_collapse=len(names) > 3)
        if block:
            blocks.append(block)
    if errors:
        err_block = _detail_block("异常明细", [str(item) for item in errors], force_collapse=len(errors) > 2)
        if err_block:
            blocks.append(err_block)
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'✅' if success else '⚠️'} {title}"
    return build_spec(
        notice_type="log_clean",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "file_count": file_count,
            "cleaned_count": len(cleaned),
            "error_count": len(errors),
            "total_size_text": size_text,
            "success": success,
        },
        timestamp=timestamp,
    )


def build_market_update_rich(
    data: Optional[Mapping[str, Any]] = None,
    *,
    title: str = "插件库同步",
    text: str = "",
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(data or {})
    new_markets = list(payload.get("new_markets") or [])
    blocked = list(payload.get("blocked_markets") or [])
    invalid = list(payload.get("invalid_markets") or [])
    success = bool(payload.get("success", not error)) and not error
    written_parts = []
    if payload.get("settings_written"):
        written_parts.append("系统配置")
    if payload.get("env_written"):
        written_parts.append("app.env")

    fields = [
        FieldSpec("同步状态", "✅ 已同步" if success else "❌ 同步异常"),
        FieldSpec("新发现源", f"{len(new_markets)} 个"),
        FieldSpec("黑名单拦截", f"{len(blocked)} 个"),
        FieldSpec("无效地址", f"{len(invalid)} 个"),
    ]
    if written_parts:
        fields.append(FieldSpec("持久化写入", " + ".join(written_parts), full_width=True))

    blocks: List[BlockSpec] = []
    if new_markets:
        block = _detail_block(f"新增插件库（{len(new_markets)} 个）", [str(x) for x in new_markets], force_collapse=len(new_markets) > 3)
        if block:
            blocks.append(block)
    if invalid:
        inv_block = _detail_block(f"已跳过无效源（{len(invalid)} 个）", [str(x) for x in invalid], force_collapse=True)
        if inv_block:
            blocks.append(inv_block)
    if error:
        blocks.append(BlockSpec(title="错误详情", text=str(error), collapsed=len(str(error)) > 160))
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'🧩' if success else '⚠️'} {title}"
    return build_spec(
        notice_type="market_update",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "new_market_count": len(new_markets),
            "blocked_market_count": len(blocked),
            "invalid_market_count": len(invalid),
            "settings_written": bool(payload.get("settings_written")),
            "env_written": bool(payload.get("env_written")),
            "success": success,
        },
        timestamp=timestamp,
    )


def build_mp_update_rich(
    data: Optional[Mapping[str, Any]] = None,
    *,
    title: str = "系统更新",
    text: str = "",
    success: bool = True,
    error: Any = None,
    host_url: str = "",
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(data or {})
    mp = dict(payload.get("moviepilot") or payload)
    checks = list(mp.get("checks") or [])
    first_check = checks[0] if checks and isinstance(checks[0], Mapping) else {}
    local_version = str(
        mp.get("local_version")
        or mp.get("backend_version")
        or first_check.get("local_version")
        or ""
    ).strip()
    latest_version = str(
        mp.get("latest_version")
        or mp.get("upgrade_target_version")
        or mp.get("target_version")
        or first_check.get("latest_version")
        or local_version
    ).strip()
    upgrade_dispatched = bool(mp.get("upgrade_dispatched"))
    has_update = bool(
        mp.get("has_update")
        or upgrade_dispatched
        or mp.get("upgrade_auto_install")
        or any(isinstance(c, Mapping) and c.get("has_update") for c in checks)
    )

    if not success or error:
        status_text = "❌ 检查或升级异常"
    elif upgrade_dispatched:
        status_text = "🚀 正在自动升级"
    elif has_update:
        status_text = "🚀 发现新版本"
    else:
        status_text = "✅ 已是最新版本"
    fields = [
        FieldSpec("更新状态", status_text),
        FieldSpec("处理模式", "自动升级" if (mp.get("upgrade_auto_install") or upgrade_dispatched) else "人工确认"),
    ]
    if local_version:
        fields.append(FieldSpec("当前版本", local_version))
    if latest_version:
        fields.append(FieldSpec("目标版本", latest_version))
    blocks: List[BlockSpec] = []
    if checks:
        blocks.append(BlockSpec(title="版本核对明细"))
        for item in checks[:6]:
            if not isinstance(item, Mapping):
                continue
            kind_label = {"backend": "后端主程序", "frontend": "前端界面"}.get(str(item.get("type") or "").lower(), str(item.get("type") or "组件"))
            if item.get("error"):
                detail = f"检查失败：{item.get('error')}"
            elif item.get("has_update"):
                detail = f"{item.get('local_version') or '?'} → {item.get('latest_version') or '?'}（有更新）"
            else:
                detail = f"{item.get('local_version') or '?'}（已是最新）"
            blocks.append(BlockSpec(title=kind_label, text=detail))
    if error:
        blocks.append(BlockSpec(title="异常详情", text=str(error), collapsed=len(str(error)) > 160))
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    links = [LinkSpec("打开 MoviePilot 更新设置", host_url)] if host_url else []
    heading = f"{'🚀' if (success and has_update) else '✅' if success else '⚠️'} {title}"
    return build_spec(
        notice_type="mp_update",
        title=heading,
        fields=fields,
        blocks=blocks,
        links=links,
        template_vars={
            "local_version": local_version,
            "latest_version": latest_version,
            "has_update": has_update,
            "upgrade_dispatched": bool(mp.get("upgrade_dispatched")),
            "success": bool(success and not error),
        },
        timestamp=timestamp,
    )


def build_plugin_update_rich(
    data: Optional[Mapping[str, Any]] = None,
    *,
    title: str = "插件更新检查",
    text: str = "",
    auto_install: bool = False,
    success: bool = True,
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(data or {})
    updatable = list(payload.get("updatable") or [])
    updated = list(payload.get("updated") or [])
    failed = list(payload.get("failed") or [])
    skipped = list(payload.get("skipped") or [])
    err_text = str(error or payload.get("error") or "").strip()
    is_ok = bool(success) and not err_text and not failed

    fields = [
        FieldSpec("执行状态", "✅ 完成" if is_ok else "⚠️ 存在异常"),
        FieldSpec("可更新插件", f"{len(updatable)} 个"),
        FieldSpec("已自动安装", f"{len(updated)} 个"),
        FieldSpec("失败项", f"{len(failed)} 个"),
    ]
    blocks: List[BlockSpec] = []
    if updatable:
        lines = [
            f"{item.get('name') or item.get('id')}：{item.get('old') or '?'} → {item.get('new') or '?'}"
            + (f"（{item.get('history')}）" if item.get("history") else "")
            for item in updatable
            if isinstance(item, Mapping)
        ]
        if len(lines) <= _COLLAPSE_ITEM_THRESHOLD and sum(len(line) for line in lines) <= _COLLAPSE_CHAR_THRESHOLD:
            blocks.append(BlockSpec(title="可更新清单"))
            for item in updatable:
                if not isinstance(item, Mapping):
                    continue
                name = str(item.get("name") or item.get("id") or "插件")
                ver = f"{item.get('old') or '?'} → {item.get('new') or '?'}"
                note = str(item.get("history") or "").strip()
                blocks.append(BlockSpec(title=name, text=f"{ver}\n{note}" if note else ver))
        else:
            block = _detail_block(f"可更新清单（{len(lines)} 个）", lines, force_collapse=True)
            if block:
                blocks.append(block)
    if updated:
        done_lines = [
            f"{item.get('name') or item.get('id')} → {item.get('new') or item.get('version') or '已更新'}"
            if isinstance(item, Mapping) else str(item)
            for item in updated
        ]
        block = _detail_block(f"已安装完成（{len(done_lines)} 个）", done_lines, force_collapse=len(done_lines) > 3)
        if block:
            blocks.append(block)
    if failed:
        fail_lines = [
            f"{item.get('name') or item.get('id')}：{item.get('error') or item.get('msg') or item.get('reason') or '安装失败'}"
            if isinstance(item, Mapping) else str(item)
            for item in failed
        ]
        block = _detail_block(f"安装失败明细（{len(fail_lines)} 个）", fail_lines, force_collapse=len(fail_lines) > 2)
        if block:
            blocks.append(block)
    if err_text:
        blocks.append(BlockSpec(title="错误说明", text=err_text, collapsed=len(err_text) > 160))
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'📦' if auto_install else '🔔'} {title}"
    return build_spec(
        notice_type="plugin_update_reminder",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "updatable_count": len(updatable),
            "updated_count": len(updated),
            "failed_count": len(failed),
            "skipped_count": len(skipped),
            "auto_install": bool(auto_install),
            "success": is_ok,
        },
        timestamp=timestamp,
    )


def build_seed_clean_rich(
    result: Optional[Mapping[str, Any]] = None,
    *,
    title: str = "自动删种",
    text: str = "",
    success: bool = True,
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    payload = dict(result or {})
    attempted = int(payload.get("attempted") or 0)
    completed = int(payload.get("completed") or 0)
    failed = int(payload.get("failed") or (1 if error else 0))
    verb = str(payload.get("verb") or "处理")
    is_ok = bool(success) and failed == 0 and not error

    fields = [
        FieldSpec("执行状态", f"✅ 已{verb}" if is_ok else "❌ 执行异常"),
        FieldSpec("命中候选", f"{attempted} 个"),
        FieldSpec("成功处理", f"{completed} 个"),
        FieldSpec("失败项", f"{failed} 个"),
    ]
    blocks: List[BlockSpec] = []
    raw_lines = list(payload.get("lines") or [])
    if raw_lines:
        block = _detail_block(f"处理明细（{len(raw_lines)} 条）", [str(x) for x in raw_lines], force_collapse=len(raw_lines) > 3)
        if block:
            blocks.append(block)
    elif error:
        blocks.append(BlockSpec(title="错误详情", text=str(error), collapsed=len(str(error)) > 160))
    elif text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'🧹' if is_ok else '⚠️'} {title}"
    return build_spec(
        notice_type="seed_clean",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "attempted": attempted,
            "removed": completed,
            "failed": failed,
            "verb": verb,
            "success": is_ok,
        },
        timestamp=timestamp,
    )


def build_site_stat_rich(
    payload: Optional[Mapping[str, Any]] = None,
    *,
    states: Sequence[Mapping[str, Any]] = (),
    faults: Sequence[Mapping[str, Any]] = (),
    upload_text: str = "",
    download_text: str = "",
    title: str = "Signal - 站点统计",
    text: str = "",
    success: bool = True,
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    data = dict(payload or {})
    sites = list(data.get("sites") or [])
    active_count = int(data.get("active_count") or len(states) or len(sites))
    fault_list = list(faults or [s for s in states if isinstance(s, Mapping) and s.get("status") not in {"counted", "ok"}])
    counted_count = len([s for s in states if isinstance(s, Mapping) and s.get("status") in {"counted", "ok"}]) if states else len(sites)
    has_increment = bool(data.get("upload_total") or data.get("download_total"))
    stat_date = str(data.get("date") or "")

    fields: List[FieldSpec] = [
        FieldSpec("统计状态", "✅ 正常" if success and not fault_list else f"⚠️ {len(fault_list)} 站异常"),
        FieldSpec("可统计站点", f"{counted_count}/{active_count} 站" if active_count else "0 站"),
    ]
    if upload_text or download_text:
        fields.append(FieldSpec("今日上传", f"⬆ {upload_text or '0 B'}"))
        fields.append(FieldSpec("今日下载", f"⬇ {download_text or '0 B'}"))
    if stat_date:
        fields.append(FieldSpec("统计日期", stat_date, full_width=True))

    blocks: List[BlockSpec] = []
    if sites:
        site_lines = [
            f"{item.get('name') or '未知站点'}：⬆ {item.get('upload_text') or item.get('upload', 0)} · ⬇ {item.get('download_text') or item.get('download', 0)}"
            for item in sites
            if isinstance(item, Mapping)
        ]
        if len(site_lines) <= _COLLAPSE_ITEM_THRESHOLD:
            blocks.append(BlockSpec(title="站点增量明细"))
            for item in sites:
                if not isinstance(item, Mapping):
                    continue
                blocks.append(BlockSpec(
                    title=str(item.get("name") or "未知站点"),
                    text=f"⬆ {item.get('upload_text') or item.get('upload', 0)}  ·  ⬇ {item.get('download_text') or item.get('download', 0)}",
                ))
        else:
            block = _detail_block(f"站点增量明细（{len(site_lines)} 站）", site_lines, force_collapse=True)
            if block:
                blocks.append(block)
    if fault_list:
        fault_lines = [
            f"{item.get('name') or '未知站点'}：{item.get('reason') or item.get('status') or '异常'}"
            for item in fault_list
            if isinstance(item, Mapping)
        ]
        f_block = _detail_block(f"异常与未计入站点（{len(fault_lines)} 站）", fault_lines, force_collapse=len(fault_lines) > 3)
        if f_block:
            blocks.append(f_block)
    if error:
        blocks.append(BlockSpec(title="错误详情", text=str(error), collapsed=len(str(error)) > 160))
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'📡' if success else '⚠️'} {title}"
    return build_spec(
        notice_type="site_stat",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "site_total": active_count,
            "site_counted": counted_count,
            "site_failed": len(fault_list),
            "has_increment": has_increment,
            "upload_text": upload_text,
            "download_text": download_text,
            "date": stat_date,
            "success": bool(success and not error),
        },
        timestamp=timestamp,
    )


def build_subscribe_reminder_rich(
    items: Sequence[str] = (),
    *,
    is_partial: bool = False,
    partial_message: str = "",
    business_date: str = "",
    title: str = "Signal - 订阅追新",
    text: str = "",
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    clean_items = [str(item).strip() for item in items if str(item or "").strip()]
    is_ok = not is_partial and not error
    fields = [
        FieldSpec("追新状态", "✅ 已更新" if is_ok else ("⚠️ 部分失败" if is_partial else "❌ 异常")),
        FieldSpec("今日播出", f"{len(clean_items)} 项"),
    ]
    if business_date:
        fields.append(FieldSpec("日历日期", business_date, full_width=True))

    blocks: List[BlockSpec] = []
    if clean_items:
        if len(clean_items) <= 5:
            blocks.append(BlockSpec(title="今日追新片单"))
            for entry in clean_items:
                parts = re.split(r"\s+[·|｜-]\s+", entry, maxsplit=1)
                if len(parts) == 2:
                    blocks.append(BlockSpec(title=parts[0], text=parts[1]))
                else:
                    blocks.append(BlockSpec(title=entry, text="今日更新"))
        else:
            block = _detail_block(f"今日追新片单（{len(clean_items)} 项）", clean_items, force_collapse=True)
            if block:
                blocks.append(block)
    if partial_message:
        blocks.append(BlockSpec(title="部分失败说明", text=partial_message, collapsed=len(partial_message) > 160))
    if error:
        blocks.append(BlockSpec(title="异常详情", text=str(error), collapsed=len(str(error)) > 160))
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'📺' if is_ok else '⚠️'} {title}"
    return build_spec(
        notice_type="subscribe_reminder",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "item_count": len(clean_items),
            "is_partial": bool(is_partial),
            "date": business_date,
            "success": is_ok,
        },
        timestamp=timestamp,
    )


def build_subfill_rich(
    *,
    source_label: str = "",
    filled: Sequence[Mapping[str, Any]] = (),
    success: bool = True,
    title: str = "Signal - 订阅规则填充",
    text: str = "",
    error: Any = None,
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    filled_list = [item for item in filled if isinstance(item, Mapping)]
    fields = [
        FieldSpec("触发来源", source_label or "订阅规则"),
        FieldSpec("执行状态", "✅ 填充完成" if success else "❌ 填充失败"),
        FieldSpec("影响订阅", f"{len(filled_list)} 个" if filled_list else ("0 个" if not success else "已更新")),
    ]
    blocks: List[BlockSpec] = []
    if filled_list:
        blocks.append(BlockSpec(title="已回填规则"))
        for item in filled_list[:8]:
            name = str(item.get("name") or "订阅")
            upd = item.get("update") if isinstance(item.get("update"), Mapping) else {}
            pairs = " · ".join(f"{k}={v}" for k, v in upd.items()) or "已更新"
            blocks.append(BlockSpec(title=name, text=pairs))
    if error:
        blocks.append(BlockSpec(title="错误详情", text=str(error), collapsed=len(str(error)) > 160))
    elif not blocks and text:
        blocks.append(BlockSpec(text=text))

    heading = f"{'🧷' if success else '⚠️'} {title}"
    return build_spec(
        notice_type="subfill",
        title=heading,
        fields=fields,
        blocks=blocks,
        template_vars={
            "source_label": source_label,
            "filled_count": len(filled_list),
            "success": bool(success),
        },
        timestamp=timestamp,
    )


def build_fusion_notify_rich(
    *,
    status: str = "error",
    errors: Sequence[str] = (),
    title: str = "Signal - 融合卡异常",
    text: str = "",
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    err_list = [str(item).strip() for item in errors if str(item or "").strip()]
    fields = [
        FieldSpec("日历状态", status),
        FieldSpec("错误数", f"{len(err_list)} 项"),
    ]
    blocks: List[BlockSpec] = []
    if err_list:
        block = _detail_block("异常明细", err_list, force_collapse=len(err_list) > 2)
        if block:
            blocks.append(block)
    elif text:
        blocks.append(BlockSpec(text=text))

    return build_spec(
        notice_type="fusion_notify",
        title=f"⚠️ {title}",
        fields=fields,
        blocks=blocks,
        template_vars={
            "error_count": len(err_list) or (1 if status != "ok" else 0),
            "status": status,
            "success": status == "ok",
        },
        timestamp=timestamp,
    )


def build_msgnotify_rich(
    *,
    group: str = "",
    info: Any = None,
    title: str = "媒体事件通知",
    text: str = "",
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    def _raw_attr(name: str) -> Any:
        if isinstance(info, Mapping):
            return info.get(name)
        return getattr(info, name, None)

    def _attr(name: str) -> str:
        val = _raw_attr(name)
        return str(val if val is not None else "").strip()

    server_name = _attr("server_name") or _attr("channel")
    item_name = _attr("item_name")
    user_name = _attr("user_name")
    device_name = _attr("device_name") or _attr("client")
    ip = _attr("ip")
    raw_pct = _raw_attr("percentage")
    if raw_pct is None or raw_pct == "":
        percentage = ""
    elif isinstance(raw_pct, (int, float)) and isfinite(float(raw_pct)):
        percentage = f"{round(float(raw_pct), 1):g}"
    else:
        percentage = str(raw_pct).strip()
    playback_url = _attr("playback_url") or _attr("item_path")
    event_name = _attr("event") or group or "MediaServer"

    fields: List[FieldSpec] = []
    if server_name:
        fields.append(FieldSpec("媒体服务器", server_name))
    if user_name:
        fields.append(FieldSpec("用户", user_name))
    if device_name:
        fields.append(FieldSpec("设备", device_name))
    if percentage:
        pct = f"{percentage}%" if not str(percentage).endswith("%") else str(percentage)
        fields.append(FieldSpec("进度", pct))
    if ip:
        fields.append(FieldSpec("来源 IP", ip))
    if item_name:
        fields.append(FieldSpec("媒体条目", item_name, full_width=True))

    links = [LinkSpec("前往媒体服务器", playback_url)] if _is_safe_http_url(playback_url) else []
    blocks: List[BlockSpec] = []
    if text and not fields:
        blocks.append(BlockSpec(text=text))
    elif text and len(text) > 180:
        blocks.append(BlockSpec(title="事件详情", text=text, collapsed=True))

    heading = title if any(title.startswith(ch) for ch in ("🎬", "▶️", "⏸️", "⏹️", "📥", "🔔")) else f"🎬 {title}"
    return build_spec(
        notice_type="msgnotify",
        title=heading,
        fields=fields,
        blocks=blocks,
        links=links,
        template_vars={
            "event_type": event_name,
            "server_name": server_name,
            "item_name": item_name,
            "user_name": user_name,
            "device_name": device_name,
            "percentage": percentage,
            "ip": ip,
        },
        timestamp=timestamp,
    )


def build_command_result_rich(
    *,
    command: str = "",
    results: Sequence[str] = (),
    success: bool = True,
    title: str = "Signal 命令执行结果",
    text: str = "",
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    lines = [str(item).strip() for item in results if str(item or "").strip()]
    if not lines and text:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
    fields = [
        FieldSpec("执行命令", command or "Signal 指令"),
        FieldSpec("执行状态", "✅ 成功" if success else "❌ 存在失败"),
    ]
    blocks: List[BlockSpec] = []
    if lines:
        blocks.append(BlockSpec(title="执行结果"))
        for line in lines[:10]:
            kv = _parse_kv_line(line)
            if kv:
                blocks.append(BlockSpec(title=kv[0], text=kv[1]))
            else:
                blocks.append(BlockSpec(title="输出", text=line))

    return build_spec(
        notice_type="command_result",
        title=f"{'✅' if success else '⚠️'} {title}",
        fields=fields,
        blocks=blocks,
        template_vars={
            "command": command or "unknown",
            "success": bool(success),
            "task_count": len(lines),
        },
        timestamp=timestamp,
    )


def build_generic_rich(
    *,
    notice_type: str = "",
    title: str = "",
    text: str = "",
    template_vars: Optional[Mapping[str, Any]] = None,
    links: Sequence[LinkSpec] = (),
    timestamp: Optional[str] = None,
) -> RichNotificationSpec:
    """Synthesize a clean Apple-grade ``RichNotificationSpec`` from any plain title/text."""
    raw_lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    fields: List[FieldSpec] = []
    remainder: List[str] = []
    for line in raw_lines:
        kv = _parse_kv_line(line)
        if kv and len(fields) < 6 and len(kv[1]) <= 64:
            fields.append(FieldSpec(kv[0], kv[1], full_width=len(kv[1]) > 24))
        else:
            remainder.append(_strip_bullet(line))

    blocks: List[BlockSpec] = []
    if remainder:
        if len(remainder) <= _COLLAPSE_ITEM_THRESHOLD and sum(len(x) for x in remainder) <= _COLLAPSE_CHAR_THRESHOLD:
            blocks.append(BlockSpec(text="\n".join(remainder)))
        else:
            block = _detail_block("详细内容", remainder, force_collapse=True)
            if block:
                blocks.append(block)

    return build_spec(
        notice_type=notice_type,
        title=title or _MODULE_LABELS.get(notice_type, "Signal 通知"),
        fields=fields,
        blocks=blocks,
        links=links,
        template_vars=template_vars,
        timestamp=timestamp,
    )


# ---------------------------------------------------------------------------
# Telegram Bot API 10.1 Interactive Notice RichMessage Renderer
# ---------------------------------------------------------------------------


_INTERACTIVE_META: Dict[str, Tuple[str, str]] = {
    "plugin_update": ("📦", "插件更新"),
    "mp_update": ("🚀", "系统更新"),
    "market_update": ("🧩", "插件库同步"),
    "site_stat": ("📡", "站点统计"),
}

_STATUS_BADGE: Dict[str, str] = {
    "ready": "待操作",
    "running": "⏳ 处理中",
    "pending": "⏳ 采集中",
    "done": "✅ 已完成",
    "failed": "⚠️ 失败",
    "snoozed": "⏰ 已延后提醒",
    "dismissed": "已忽略",
    "uncertain": "⚠️ 待核实",
    "handed_off": "已移交宿主",
}


def build_interactive_notice_rich_message(
    record: Mapping[str, Any],
    *,
    rendered_text: str,
    page_info: str = "",
) -> Dict[str, Any]:
    """Render an ordinary interactive Telegram notice into Bot API 10.1 explicit blocks.

    Keeps full Apple HIG hierarchy: compact centered banner header, divider,
    clean borderless striped rows, optional collapsible changelog/detail drawer,
    and quiet footer. Inline buttons remain in ``reply_markup`` for native
    Telegram interactive keyboard behavior.
    """
    kind = str(record.get("kind") or "")
    status = str(record.get("status") or "ready")
    view = str(record.get("view") or "summary")
    icon, label = _INTERACTIVE_META.get(kind, ("🔔", "Signal 通知"))
    badge = _STATUS_BADGE.get(status, status)
    stamp = datetime.now().strftime("%H:%M")

    header_cells = [[
        {"text": [{"type": "bold", "text": f"{icon} {label}"}], "align": "left", "valign": "middle"},
        {"text": [{"type": "subscript", "text": f"{badge} · {stamp}"}], "align": "right", "valign": "middle"},
    ]]
    blocks: List[Dict[str, Any]] = [
        {
            "type": "table",
            "cells": header_cells,
            "is_compact": True,
            "is_bordered": False,
            "is_striped": False,
        },
        {"type": "divider"},
    ]

    safe_text = _mask(rendered_text, limit=3400)
    lines = [line.strip() for line in safe_text.splitlines() if line.strip()]
    # Skip duplicated heading line if it matches the card label.
    if lines and (label in lines[0] and len(lines[0]) <= 24):
        lines = lines[1:]

    if view == "details" and status not in {"running", "pending", "uncertain", "handed_off"}:
        detail_body = "\n".join(lines) or "暂无明细"
        blocks.append({"type": "paragraph", "text": detail_body})
        if page_info:
            blocks.append({
                "type": "table",
                "cells": [[{"text": [{"type": "subscript", "text": page_info}], "align": "center", "valign": "middle"}]],
                "is_compact": True,
                "is_bordered": False,
                "is_striped": False,
            })
    else:
        rows: List[List[Dict[str, Any]]] = []
        extra_lines: List[str] = []
        for line in lines:
            kv = _parse_kv_line(line)
            if kv and len(rows) < 12:
                rows.append([
                    {"text": kv[0], "align": "left", "valign": "middle"},
                    {"text": [{"type": "subscript", "text": kv[1]}], "align": "right", "valign": "middle"},
                ])
            else:
                extra_lines.append(_strip_bullet(line))
        if rows:
            blocks.append({
                "type": "table",
                "cells": rows,
                "is_compact": True,
                "is_bordered": False,
                "is_striped": True,
            })
        if extra_lines:
            joined = "\n".join(extra_lines)
            if len(extra_lines) > 4 or len(joined) > 260:
                blocks.append({
                    "type": "details",
                    "summary": [{"type": "bold", "text": f"展开明细（{len(extra_lines)} 条）"}],
                    "blocks": [{"type": "paragraph", "text": joined}],
                    "is_open": False,
                })
            else:
                blocks.append({"type": "paragraph", "text": joined})

    blocks.append({"type": "divider"})
    blocks.append({
        "type": "table",
        "cells": [[{"text": [{"type": "subscript", "text": f"Signal 插件 · {label}交互卡"}], "align": "center", "valign": "middle"}]],
        "is_compact": True,
        "is_bordered": False,
        "is_striped": False,
    })
    return {"blocks": blocks}
