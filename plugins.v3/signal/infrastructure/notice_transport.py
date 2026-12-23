"""MoviePilot and Telegram ports for ordinary, source-bound notifications."""
import inspect
import threading
from urllib.parse import urljoin, urlsplit, urlunsplit


_RELEASE_ACTION_LOCK = threading.RLock()


def field(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def enabled(value):
    return str(value).strip().lower() not in {"false", "0", "no", "off", "none", ""}


def notification_channel_chats(conf):
    """返回通知渠道的会话地址 (chat_id, thread_id) 列表。

    MoviePilot v3.3.5 起把 Telegram 会话地址从 ``config.TELEGRAM_CHAT_ID``
    迁移到 ``notification_rules``（kind 为 conversation/user 的规则）；旧宿主
    仍把 TELEGRAM_CHAT_ID 放在 config 里。这里先读规则，读不到再回退旧字段。
    """
    config = field(conf, "config", {}) or {}
    rules = field(conf, "notification_rules", None) or ()
    targets = []
    for rule in rules:
        kind = str(field(rule, "kind", "") or "").strip().lower()
        target = str(field(rule, "target", "") or "").strip()
        if kind not in {"conversation", "user"} or not target:
            continue
        thread_id = str(field(rule, "thread_id", "") or "").strip()
        if (target, thread_id) not in targets:
            targets.append((target, thread_id))
    if targets:
        return targets
    chat = str(field(config, "TELEGRAM_CHAT_ID", "") or "").strip()
    return [(chat, str(field(config, "TELEGRAM_TOPIC_ID", "") or "").strip())] if chat else []


def notification_enabled(conf):
    """通知开关：v3.3.5+ 有独立 notification_enabled 字段，旧宿主回退 enabled。"""
    value = field(conf, "notification_enabled", None)
    if value is not None:
        return enabled(value)
    return enabled(field(conf, "enabled", False))


def channel_admin_service_available():
    try:
        from app.application.messaging.channel.admin import matches_channel_admin
        return callable(matches_channel_admin)
    except (ImportError, AttributeError):
        return False


def channel_interaction_enabled(source):
    """v3.3.5+ 渠道交互开关预检；旧宿主没有该函数时返回 None。"""
    try:
        from app.application.notification import channel_interaction_is_enabled
        from app.schemas.types import NotificationChannel
        return bool(channel_interaction_is_enabled(NotificationChannel.Telegram, str(source or "")))
    except Exception:
        return None


def channel_admin_allowed(target, userid, *, source=None):
    """通道管理员判定：v3.3.5+ 走宿主统一授权，旧宿主回退配置名单。"""
    try:
        from app.application.messaging.channel.admin import matches_channel_admin
    except (ImportError, AttributeError):
        matches_channel_admin = None
    if matches_channel_admin is not None:
        admins = sorted(str(item) for item in (target.get("admins") or ()) if str(item).strip())
        config = {"TELEGRAM_ADMINS": ",".join(admins), "TELEGRAM_CHAT_ID": str(target.get("chat_id") or "")}
        try:
            return bool(matches_channel_admin(
                "telegram", config, str(userid),
                source=str(source or target.get("source") or "") or None))
        except TypeError:
            pass
        except Exception:
            pass
    return str(userid) in {str(item) for item in (target.get("admins") or ())}


def notification_configs():
    """Read host notification configs across supported MoviePilot SDK layouts."""
    try:
        from app.runtime.extensions.service import ServiceConfigHelper
        return ServiceConfigHelper.get_notification_configs() or []
    except (ImportError, AttributeError):
        pass
    try:
        from app.sdk.services import ServiceConfigHelper
        return ServiceConfigHelper.get_notification_configs() or []
    except (ImportError, AttributeError):
        pass
    from app.db.oper.systemconfig import SystemConfigOper
    from app.schemas.types import SystemConfigKey
    return SystemConfigOper().get(SystemConfigKey.Notifications) or []


def notification_targets(mtype):
    configs = notification_configs()
    kind = str(field(mtype, "value", mtype))
    targets = []
    for conf in configs:
        name = str(field(conf, "name", "") or "").strip()
        if not name or not enabled(field(conf, "enabled", False)) or not notification_enabled(conf):
            continue
        switches = field(conf, "switchs", []) or []
        if isinstance(switches, str):
            switches = [part.strip() for part in switches.split(",")]
        if kind not in {str(field(item, "value", item)) for item in switches}:
            continue
        config = field(conf, "config", {}) or {}
        channel = str(field(conf, "type", "") or "").lower()
        if channel == "telegram":
            chats = notification_channel_chats(conf) or [("", "")]
        else:
            chats = [(str(field(config, "TELEGRAM_CHAT_ID", "") or "").strip(), "")]
        for chat, thread_id in chats:
            admins = {part.strip() for part in str(field(config, "TELEGRAM_ADMINS", "") or "").split(",") if part.strip().isdigit()}
            if chat.isdigit() and int(chat) > 0:
                admins.add(chat)
            targets.append({"source": name, "type": channel, "chat_id": chat, "thread_id": thread_id,
                            "admins": admins,
                            "token": str(field(config, "TELEGRAM_TOKEN", "") or "").strip(),
                            "api_url": str(field(config, "API_URL", "") or "").strip()})
    return targets


def can_interact(target):
    return (target.get("type") == "telegram" and bool(target.get("token"))
            and bool(target.get("chat_id"))
            and (bool(target.get("admins")) or channel_admin_service_available()))


def enqueue_notice(owner, nonce):
    """Use the host's notification time windows before first delivery/reminders."""
    try:
        from app.application.messaging.message import MessageQueueManager
        queue = MessageQueueManager()
        bind = getattr(queue, "bind", None)
        if not callable(bind):
            return False
        bind(owner._notice_publish).send_message(nonce)
        return True
    except (ImportError, AttributeError):
        return False


def _telegram_post_method(owner, target, method, payload):
    response, session = None, None
    try:
        api_url = target.get("api_url")
        if api_url:
            if urlsplit(api_url).scheme not in {"http", "https"} or not urlsplit(api_url).netloc:
                raise RuntimeError("Telegram API 地址无效")
            import requests
            session = requests.Session()
            session.trust_env = False
            response = session.post(urljoin(api_url, f"/bot{target['token']}/{method}"), json=payload,
                                    timeout=15, proxies=None)
        else:
            response = owner._telegram_http_post_json(f"https://api.telegram.org/bot{target['token']}/{method}", payload, timeout=15)
        return response.json() if response is not None else {}
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()
        if session is not None:
            session.close()


def telegram_message(owner, target, text, buttons, message_id=None, *, rich_message=None):
    use_rich = isinstance(rich_message, dict) and bool(rich_message.get("blocks"))
    if use_rich:
        method = "editMessageText" if message_id else "sendRichMessage"
        payload = {"chat_id": target["chat_id"], "rich_message": rich_message,
                   "reply_markup": {"inline_keyboard": buttons}}
        if message_id:
            payload["message_id"] = int(message_id)
        if target.get("thread_id") and not message_id:
            try:
                payload["message_thread_id"] = int(target["thread_id"])
            except (TypeError, ValueError):
                pass
    else:
        method = "editMessageText" if message_id else "sendMessage"
        payload = {"chat_id": target["chat_id"], "text": text,
                   "reply_markup": {"inline_keyboard": buttons}, "link_preview_options": {"is_disabled": True}}
        if message_id:
            payload["message_id"] = int(message_id)
        if target.get("thread_id") and not message_id:
            try:
                payload["message_thread_id"] = int(target["thread_id"])
            except (TypeError, ValueError):
                pass
    try:
        data = _telegram_post_method(owner, target, method, payload)
        if data.get("ok"):
            result = data.get("result") or {}
            return int(result.get("message_id") or message_id or 0)
        description = str(data.get("description") or "").lower()
        if message_id and "message is not modified" in description:
            return int(message_id)
        # A missing old message can safely receive one replacement result.
        if message_id and ("message to edit not found" in description or "message can't be edited" in description):
            return telegram_message(owner, target, text, buttons, rich_message=rich_message)
        # Only fall back to plain text on explicit Bot API client/method rejection (400/404),
        # never on 429 rate-limit, 401/403 auth errors, or 5xx transient server errors (which risk duplicates).
        try:
            error_code = int(data.get("error_code") or 0)
        except (TypeError, ValueError):
            error_code = 0
        if use_rich and error_code in {400, 404}:
            return telegram_message(owner, target, text, buttons, message_id, rich_message=None)
        raise RuntimeError("Telegram 未接受通知，请检查通知通道")
    except Exception:
        # requests exceptions contain the Bot URL; never propagate it to users/logs.
        raise RuntimeError("Telegram 通知发送或更新失败") from None


telegram_message.__signal_supports_rich__ = True


def plugin_manager_class():
    """Resolve the host PluginManager across supported MoviePilot SDK layouts."""
    try:
        from app.sdk.plugin.manager import PluginManager
        return PluginManager
    except ImportError:
        from app.runtime.extensions.plugin.manager import PluginManager
        return PluginManager


def installed_plugin_versions():
    return {str(item.id): str(item.plugin_version) for item in plugin_manager_class()().get_local_plugins() or []}


def moviepilot_update_status():
    """Read the same release snapshot shown by the host; never start an update."""
    try:
        from app.adapters.system.update import system_update_manager
        return system_update_manager.get_status().model_dump()
    except (ImportError, AttributeError):
        return {}


def moviepilot_release_ports():
    """当前 V3 宿主移除了通知会话，但保留正式更新状态机与受管重启。"""
    try:
        from app.adapters.system.update import system_update_manager
        from app.sdk.services import SystemHelper
        if all(callable(getattr(system_update_manager, name, None)) for name in
               ("get_status", "check", "start_download", "request_install", "cancel_install")) and all(
                   callable(getattr(SystemHelper, name, None)) for name in ("can_restart", "restart")):
            return system_update_manager, SystemHelper
    except (ImportError, AttributeError):
        pass
    return None


def moviepilot_actor_allowed(context, *, target_source=None):
    """校验目标通道的管理员；融合卡允许同一 Bot 的另一通道转发回调。"""
    if str(context.get("channel") or "").lower() != "telegram":
        return False
    source = str(context.get("source") or "")
    if not source or target_source == "":
        return False
    if channel_interaction_enabled(source) is False:
        return False
    configs = [conf for conf in notification_configs()
               if str(field(conf, "type", "")).lower() == "telegram"
               and enabled(field(conf, "enabled", False))
               and field(conf, "interaction_enabled", None) is not False]
    incoming = next((conf for conf in configs if str(field(conf, "name", "")) == source), None)
    target = next((conf for conf in configs if str(field(conf, "name", "")) == (target_source or source)), None)
    if incoming is None or target is None:
        return False
    config = field(target, "config", {}) or {}
    if source != (target_source or source):
        # 宿主可由群组通道的轮询器收到同 Bot 私聊回调。通道名称可以不同，
        # Bot 必须相同；权限仍只取卡片目标通道，不能借用来源通道管理员。
        token = str(field(config, "TELEGRAM_TOKEN", "") or "").strip()
        incoming_token = str(field(field(incoming, "config", {}) or {}, "TELEGRAM_TOKEN", "") or "").strip()
        if not token or incoming_token != token:
            return False
    chats = [chat for chat, _ in notification_channel_chats(target) if chat]
    original_chat = str(context.get("original_chat_id") or "")
    if not chats or original_chat not in chats:
        return False
    admins = {v.strip() for v in str(field(config, "TELEGRAM_ADMINS", "") or "").split(",") if v.strip()}
    for chat in chats:
        if chat.isdigit() and int(chat) > 0:
            admins.add(chat)
    target_info = {"source": str(field(target, "name", "") or "") or source,
                   "chat_id": original_chat, "admins": admins}
    return channel_admin_allowed(target_info, context.get("userid"), source=target_info["source"])


def moviepilot_release_action(step="open", version=""):
    """调用宿主正式状态机；首次打开只检查，安装必须匹配已确认版本。

    沿用宿主 SystemService 的环境校验、包校验和重启失败撤销流程。
    返回状态供卡内交互使用，不发送或替换另一条通知。
    """
    ports = moviepilot_release_ports()
    if not ports:
        raise RuntimeError("当前宿主更新接口不可用")
    manager, control = ports
    with _RELEASE_ACTION_LOCK:
        status = manager.get_status().model_dump()
        if step in {"open", "check"}:
            if status.get("state") not in {"downloading", "ready", "installing"}:
                status = manager.check().model_dump()
        elif step == "status":
            pass
        elif step in {"download", "install"}:
            if not version or status.get("version") != version:
                return False, "目标版本已变化，请重新查看更新后确认。", status
            if not control.can_restart():
                return False, "当前运行环境不支持宿主受管更新。", status
            if step == "download":
                if status.get("state") not in {"available", "failed"} or not status.get("can_update"):
                    return False, "更新状态已变化，请重新检查后确认下载。", status
                status = manager.start_download().model_dump()
            else:
                if status.get("state") != "ready" or not status.get("can_install"):
                    return False, "更新包尚未就绪，请刷新下载状态。", status
                prepared, message = manager.request_install()
                if not prepared:
                    return False, message, manager.get_status().model_dump()
                try:
                    ok, message = control.restart()
                except Exception:
                    manager.cancel_install("重启请求失败，已撤销安装")
                    raise
                if not ok:
                    manager.cancel_install(message or "重启请求失败")
                return bool(ok), message or "已确认重启安装 MoviePilot。", manager.get_status().model_dump()
        else:
            raise ValueError("未知更新操作")
    phase = status.get("state")
    messages = {"available": "发现 MoviePilot 更新，请确认是否下载。",
                "downloading": "更新包下载中，可刷新进度。",
                "ready": "更新包已校验，确认重启后安装。",
                "installing": "正在重启安装 MoviePilot。",
                "idle": "MoviePilot 已是最新版。"}
    if status.get("error") or phase == "failed":
        return False, str(status.get("error") or "更新操作失败，请重试检查。"), status
    return True, messages.get(phase, "已读取 MoviePilot 更新状态。"), status


def moviepilot_update_available():
    try:
        from app.application.messaging.update import update_interaction_manager
        from app.chain.system import SystemChain
        return callable(getattr(update_interaction_manager, "create_or_replace", None)) and callable(getattr(SystemChain, "handle_update_callback_interaction", None))
    except (ImportError, AttributeError):
        return False


def _accepts_keyword(func, name):
    """宿主方法是否接受某关键字参数（v3.3.5 新增 original_chat_id）。"""
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values())


def _update_request_registered(manager, request_id, user_id, channel, source, original_chat_id):
    """按宿主版本支持的参数核对更新会话确实登记成功；没有 get_by_id 时不做判断。"""
    lookup = getattr(manager, "get_by_id", None)
    if not callable(lookup):
        return True
    try:
        parameters = inspect.signature(lookup).parameters
    except (TypeError, ValueError):
        parameters = {}
    try:
        if "chat_id" in parameters:
            return lookup(request_id, user_id, channel, source, original_chat_id) is not None
        return lookup(request_id, user_id) is not None
    except TypeError:
        return lookup(request_id, user_id) is not None


def start_moviepilot_update(context):
    from app.application.messaging.update import update_interaction_manager
    from app.chain.system import SystemChain
    from app.schemas.types import NotificationChannel
    channel = NotificationChannel.Telegram
    user_id = context["userid"]
    source = context["source"]
    original_chat_id = context["original_chat_id"]
    kwargs = {"user_id": user_id, "command": "/update", "channel": channel,
              "source": source, "username": None}
    # v3.3.5 起交互会话按完整会话地址（含 original_chat_id）建索引；旧宿主
    # 的 create_or_replace 不接受该参数，必须探测后再传，避免旧宿主直接报错。
    if _accepts_keyword(update_interaction_manager.create_or_replace, "original_chat_id"):
        kwargs["original_chat_id"] = original_chat_id
    request = update_interaction_manager.create_or_replace(**kwargs)
    # 宿主回调在找不到会话时也会回「升级交互已失效」并返回 True，不能只看返回值：
    # 先确认会话真的登记成功，未登记就不进入回调（避免谎报已进入更新流程）。
    if not _update_request_registered(update_interaction_manager, request.request_id,
                                      user_id, channel, source, original_chat_id):
        return False
    return SystemChain().handle_update_callback_interaction(
        callback_data=f"update:{request.request_id}:refresh", channel=channel,
        source=source, userid=user_id, username=None,
        original_message_id=context["original_message_id"], original_chat_id=original_chat_id)


def moviepilot_url():
    try:
        from app.sdk.config import settings
        value = str(settings.MP_DOMAIN("#/settings"))
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.netloc and not parsed.username and not parsed.password:
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "/settings"))
        return ""
    except Exception:
        return ""
