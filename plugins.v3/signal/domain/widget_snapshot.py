"""Pure MoviePilot v3.3.6+ native desktop widget snapshot builders (iOS/Android/HarmonyOS).

Conforms strictly to MoviePilot ``app/schemas/widget.py`` (``PluginWidgetSnapshot``):
- ``metrics`` <= 8 items, ``items`` <= 6 items, serialized payload < 32 KiB
- Read-only fast path using persisted/cached Signal state (zero network I/O)
- Semantic tones aligned with Apple HIG & MoviePilot DESIGN.md:
  ``default``, ``primary``, ``secondary``, ``muted``, ``accent``, ``success``, ``warning``, ``danger``.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .formatters import FormattersMixin
from . import telegram_secrets


format_bytes = FormattersMixin._format_bytes


WIDGET_DEFINITIONS: tuple[Dict[str, Any], ...] = (
    {
        "key": "overview",
        "name": "Signal 运维概览",
        "description": "健康巡查、今日站点流量、待处理更新与融合卡状态",
        "kind": "metrics",
        "refresh": 300,
    },
    {
        "key": "sites",
        "name": "Signal 站点流量",
        "description": "今日 PT 站点上传下载增量排行",
        "kind": "list",
        "refresh": 300,
    },
)


def _trim(value: Any, limit: int) -> str:
    text = str(value if value is not None else "").strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def _metric(
    metric_id: str,
    label: str,
    value: str,
    *,
    sub_value: Optional[str] = None,
    icon: Optional[str] = None,
    tone: Optional[str] = None,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "id": _trim(metric_id, 64),
        "label": _trim(label, 120),
        "value": _trim(value or "—", 96),
    }
    if sub_value:
        item["subValue"] = _trim(sub_value, 120)
    if icon:
        item["icon"] = _trim(icon, 48)
    if tone in {"default", "primary", "secondary", "muted", "accent", "success", "warning", "danger"}:
        item["tone"] = tone
    return item


def _list_item(
    item_id: str,
    title: str,
    *,
    subtitle: Optional[str] = None,
    trailing: Optional[str] = None,
    progress: Optional[float] = None,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "id": _trim(item_id, 64),
        "title": _trim(title or "—", 240),
    }
    if subtitle:
        entry["subtitle"] = _trim(subtitle, 320)
    if trailing:
        entry["trailing"] = _trim(trailing, 64)
    if progress is not None:
        try:
            bounded = max(0.0, min(1.0, float(progress)))
            entry["progress"] = round(bounded, 4)
        except (TypeError, ValueError):
            pass
    return entry


def build_overview_widget(
    *,
    plugin_id: str = "Signal",
    plugin_name: str = "Signal",
    health_record: Optional[Mapping[str, Any]] = None,
    site_snapshot: Optional[Mapping[str, Any]] = None,
    fusion_state: Optional[Mapping[str, Any]] = None,
    task_rows: Sequence[Mapping[str, Any]] = (),
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Build the ``overview`` metrics widget snapshot."""
    ts = float(now if now is not None else time.time())
    health = dict(health_record or {})
    sites = dict(site_snapshot or {})
    fusion = dict(fusion_state or {})

    h_total = int(health.get("total") or 0)
    h_pass = int(health.get("pass") or 0)
    h_fail = int(health.get("alertable_fail") if "alertable_fail" in health else (health.get("fail") or 0))
    if h_total:
        health_val = f"{h_pass}/{h_total}"
        health_sub = "全部正常" if h_fail == 0 else f"{h_fail} 项需关注"
        health_tone = "success" if h_fail == 0 else "danger"
    else:
        health_val = "待巡查"
        health_sub = "尚无巡查记录"
        health_tone = "muted"

    upload_total = int(sites.get("upload_total") or 0)
    download_total = int(sites.get("download_total") or 0)
    active_sites = int(sites.get("active_count") or len(sites.get("sites") or []))
    upload_val = format_bytes(upload_total) if (upload_total or active_sites) else "—"
    download_val = format_bytes(download_total) if (download_total or active_sites) else "—"

    failed_tasks = [row for row in task_rows if isinstance(row, Mapping) and row.get("status") == "failed"]
    active_tasks = [row for row in task_rows if isinstance(row, Mapping) and row.get("effective_enabled")]

    fusion_card = fusion.get("fusion_card") if isinstance(fusion.get("fusion_card"), Mapping) else {}
    fusion_lifecycle = str(fusion_card.get("lifecycle") or fusion.get("lifecycle") or "").strip().lower()
    fusion_msg_id = int(fusion_card.get("message_id") or fusion.get("message_id") or 0)
    if fusion_lifecycle == "active" and fusion_msg_id > 0:
        fusion_val = "运行中"
        fusion_sub = str(fusion_card.get("date") or fusion.get("date") or "当日卡片")
        fusion_tone = "success"
    elif fusion.get("last_error"):
        fusion_val = "异常"
        fusion_sub = _trim(telegram_secrets.telegram_safe_error(fusion.get("last_error"), limit=120), 48)
        fusion_tone = "warning"
    else:
        fusion_val = "未建卡"
        fusion_sub = "未启用或待创建"
        fusion_tone = "muted"

    metrics = [
        _metric("health", "健康巡查", health_val, sub_value=health_sub, icon="heart", tone=health_tone),
        _metric("upload", "今日上传", upload_val, sub_value=f"{active_sites} 站" if active_sites else None, icon="upload", tone="success" if upload_total else "default"),
        _metric("download", "今日下载", download_val, icon="download", tone="accent" if download_total else "default"),
        _metric(
            "tasks",
            "任务状态",
            f"{len(failed_tasks)} 异常" if failed_tasks else f"{len(active_tasks)} 项就绪",
            sub_value=f"共 {len(task_rows)} 项" if task_rows else None,
            icon="activity",
            tone="danger" if failed_tasks else "primary",
        ),
        _metric("fusion", "融合通知卡", fusion_val, sub_value=fusion_sub, icon="bell", tone=fusion_tone),
    ]

    items: List[Dict[str, Any]] = []
    for row in failed_tasks[:3]:
        latest = row.get("latest") if isinstance(row.get("latest"), Mapping) else {}
        err_text = telegram_secrets.telegram_safe_error(
            latest.get("error") or latest.get("message") or "最近执行失败", limit=240
        )
        items.append(
            _list_item(
                f"fail-{row.get('key') or len(items)}",
                str(row.get("name") or "任务异常"),
                subtitle=err_text,
                trailing="异常",
            )
        )
    if len(items) < 4:
        for row in active_tasks:
            if row in failed_tasks:
                continue
            latest = row.get("latest") if isinstance(row.get("latest"), Mapping) else {}
            if not latest:
                continue
            items.append(
                _list_item(
                    f"task-{row.get('key') or len(items)}",
                    str(row.get("name") or "运维任务"),
                    subtitle=str(latest.get("time") or ""),
                    trailing=str(row.get("state") or "正常"),
                )
            )
            if len(items) >= 4:
                break

    subtitle = (
        f"发现 {len(failed_tasks)} 项异常"
        if failed_tasks
        else (f"{len(active_tasks)} 项自动化运行中" if active_tasks else "Signal 运维待命")
    )
    return {
        "plugin_id": plugin_id,
        "plugin_name": plugin_name,
        "widget_key": "overview",
        "kind": "metrics",
        "title": "Signal 运维概览",
        "subtitle": subtitle,
        "updatedAt": ts,
        "metrics": metrics[:8],
        "items": items[:6],
    }


def build_sites_widget(
    *,
    plugin_id: str = "Signal",
    plugin_name: str = "Signal",
    site_snapshot: Optional[Mapping[str, Any]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Build the ``sites`` list widget snapshot."""
    ts = float(now if now is not None else time.time())
    snapshot = dict(site_snapshot or {})
    raw_sites = [item for item in (snapshot.get("sites") or []) if isinstance(item, Mapping)]
    sorted_sites = sorted(
        raw_sites,
        key=lambda item: int(item.get("upload") or 0) + int(item.get("download") or 0),
        reverse=True,
    )
    upload_total = int(snapshot.get("upload_total") or 0)
    download_total = int(snapshot.get("download_total") or 0)
    grand_total = upload_total + download_total

    items: List[Dict[str, Any]] = []
    for index, site in enumerate(sorted_sites[:6]):
        up = int(site.get("upload") or 0)
        down = int(site.get("download") or 0)
        share = ((up + down) / grand_total) if grand_total > 0 else None
        items.append(
            _list_item(
                f"site-{index}-{site.get('name') or 'unknown'}",
                str(site.get("name") or "未知站点"),
                subtitle=f"上传 {format_bytes(up)} · 下载 {format_bytes(down)}",
                trailing=format_bytes(up + down),
                progress=share,
            )
        )

    date_str = str(snapshot.get("date") or "").strip()
    subtitle = (
        f"⬆ {format_bytes(upload_total)} · ⬇ {format_bytes(download_total)}"
        + (f" ({date_str})" if date_str else "")
        if raw_sites
        else "今日暂无站点流量增量"
    )
    return {
        "plugin_id": plugin_id,
        "plugin_name": plugin_name,
        "widget_key": "sites",
        "kind": "list",
        "title": "Signal 站点流量",
        "subtitle": subtitle,
        "updatedAt": ts,
        "metrics": [
            _metric("upload_total", "今日上传", format_bytes(upload_total), tone="success" if upload_total else "default"),
            _metric("download_total", "今日下载", format_bytes(download_total), tone="accent" if download_total else "default"),
        ],
        "items": items[:6],
    }
