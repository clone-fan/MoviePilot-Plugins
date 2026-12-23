"""Small contextual keyboards and Apple-grade RichMessage cards for ordinary notices."""
from ..domain.notice_actions import PAGE_SIZE, callback_data, split_text
from ..domain.rich_notification import build_interactive_notice_rich_message


class NoticeRenderMixin:
    def _notice_render(self, record, **kwargs):
        # 自动安装模式下，旧通知也不再渲染逐个插件的手动更新按钮；
        # 执行端同样会拒绝这类点击，两层保持一致。
        if (str(record.get("kind") or "") == "plugin_update"
                and bool(getattr(self, "_plugin_auto_install_enabled", False))):
            kwargs["manual_plugin_actions"] = False
        kwargs.setdefault("plugin_id", self.__class__.__name__ if self.__class__.__name__ != "NoticeHarness" else "Signal")
        return render_notice(record, **kwargs)

    def _notice_render_rich(self, record, *, rendered_text: str):
        status = str(record.get("status") or "ready")
        page_info = ""
        body_text = str(rendered_text or "")
        if record.get("view") == "details" and status not in {"running", "pending", "uncertain", "handed_off"}:
            pages = split_text(record.get("detail") or str(record.get("text") or ""))
            page = min(max(int(record.get("page", 0)), 0), len(pages) - 1)
            page_info = f"第 {page + 1}/{len(pages)} 页"
            suffix = f"\n\n{page_info}"
            if body_text.endswith(suffix):
                body_text = body_text[: -len(suffix)]
        return build_interactive_notice_rich_message(
            record,
            rendered_text=body_text,
            page_info=page_info,
        )


def render_notice(record, *, native_update=False, host_url="", manual_plugin_actions=True, plugin_id="Signal"):
    nonce = record["nonce"]
    def button(text, action, index=None):
        return {"text": text, "callback_data": callback_data(nonce, action, index, plugin_id=plugin_id)}
    text = str(record.get("text") or "")
    status = record.get("status", "ready")
    if status in {"running", "pending", "uncertain", "handed_off"}:
        return split_text(text)[0], []
    if record.get("view") == "details":
        pages = split_text(record.get("detail") or text)
        page = min(max(int(record.get("page", 0)), 0), len(pages) - 1)
        rows = []
        navigation = []
        if page:
            navigation.append(button("上一页", "page", page - 1))
        if page + 1 < len(pages):
            navigation.append(button("下一页", "page", page + 1))
        if navigation:
            rows.append(navigation)
        rows.append([button("返回通知", "back")])
        return f"{pages[page]}\n\n第 {page + 1}/{len(pages)} 页", rows
    kind = record["kind"]
    rows = []
    if kind == "plugin_update" and status == "ready":
        items = record.get("payload", {}).get("plugins", []) if manual_plugin_actions else []
        page = min(max(int(record.get("page", 0)), 0), max(0, (len(items) - 1) // PAGE_SIZE))
        for index in range(page * PAGE_SIZE, min(len(items), (page + 1) * PAGE_SIZE)):
            item = items[index]
            if item.get("completed") or item.get("blocked"):
                continue
            label = str(item.get("name") or item.get("id") or "插件")[:32]
            rows.append([button(f"更新 {label}", "install", index)])
        nav = []
        if page:
            nav.append(button("上一页插件", "page", page - 1))
        if (page + 1) * PAGE_SIZE < len(items):
            nav.append(button("下一页插件", "page", page + 1))
        if nav:
            rows.append(nav)
        if any(not item.get("completed") and not item.get("blocked") for item in items):
            rows.append([button("1 小时后提醒", "remind"), button("忽略这些版本", "ignore")])
    elif kind == "mp_update":
        if native_update and status == "ready":
            rows.append([button("查看并处理更新", "mp")])
        elif host_url:
            rows.append([{"text": "打开 MoviePilot 更新设置", "url": host_url}])
        else:
            text += "\n当前宿主不支持通知内更新，请从 MoviePilot 页面处理。"
    elif kind == "site_stat":
        rows.append([button("刷新数据", "refresh")])
    elif kind == "market_update" and status == "ready":
        rows.append([button("立即同步插件库", "sync")])
    rows.append([button("查看更新说明" if kind == "plugin_update" else "查看明细", "details")])
    parts = split_text(text)
    if len(parts) > 1:
        text = parts[0] + "\n…完整内容请点查看明细。"
    return text or "暂无数据", rows
