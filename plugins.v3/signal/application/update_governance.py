import os
import json
import re
import secrets
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlsplit

from app.sdk.config import settings
from app.sdk.logging import logger
from app.sdk.network import RequestUtils

from ..domain import telegram_secrets


# 自更新会先停掉正在运行的实例，结果必须由重启后的新实例回填；这条执行
# 记录是跨越那次重载的唯一凭据。
SELF_UPDATE_STATE_KEY = "self_update_v1"
SELF_UPDATE_TARGET_FIELDS = ("id", "name", "old", "new", "repo_url",
                             "source_type", "source_key", "source_revision", "package_generation")
SELF_UPDATE_IN_FLIGHT_SECONDS = 300
SELF_UPDATE_VERIFY_DELAY_SECONDS = 5
SELF_UPDATE_VERIFY_MAX_ATTEMPTS = 8
# Scheduler.list() 的 status 是展示文案（v3.3.5 execution.py:430/449/480）：只有
# 「正在运行」「等待交互结束」算活动任务，「等待」是空闲排期。
SCHEDULE_ACTIVE_STATUSES = {"正在运行", "等待交互结束"}


def _capture_fusion_update_action_if_possible(owner: Any, kind: str, payload: Dict[str, Any], *,
                                              title: str = "", text: str = "") -> None:
    """Best-effort capture that also supports unbound mixin test harnesses."""
    handler = getattr(owner, "_capture_fusion_update_action_if_possible", None)
    if callable(handler):
        handler(kind, payload, title=title, text=text)
        return
    capture = getattr(owner, "_tg_console_capture_fusion_update_action", None)
    if not callable(capture):
        return
    try:
        capture({"kind": kind, "payload": dict(payload or {})}, title=title, text=text)
    except Exception as err:
        logger.debug(f"Signal 更新候选写入卡片状态失败：{telegram_secrets.telegram_safe_error(err)}")


def _moviepilot_install_guard(owner: Any) -> bool:
    """安装重启窗口守卫；与候选捕获一样兼容未实现该方法的窄替身。"""
    guard = getattr(owner, "_moviepilot_install_in_progress", None)
    return bool(guard()) if callable(guard) else False


class _WikiRepositoryLinks(HTMLParser):
    """Read repository anchors without treating documentation URLs as markets."""
    def __init__(self):
        super().__init__()
        self.urls: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        try:
            url = urlsplit(dict(attrs).get("href") or "")
        except ValueError:
            return
        host = url.netloc.lower()
        if url.scheme not in {"http", "https"} or host not in {"github.com", "gitee.com", "gitlab.com"}:
            return
        parts = url.path.strip("/").split("/")
        if (url.query or url.fragment or len(parts) < 2
                or (host != "gitlab.com" and len(parts) != 2)
                or any(part in {".", "..", "-"} or not re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts)):
            return
        parts[-1] = parts[-1].removesuffix(".git")
        if parts[-1]:
            self.urls.append(f"{url.scheme}://{host}/{'/'.join(parts)}/")


class UpdateGovernanceMixin:
    """MoviePilot version checks, plugin market updates, and auto-update logic."""

    # 正式包名（插件 ID）与运行类名都会参与自更新识别。
    SELF_UPDATE_PLUGIN_IDS = {"signal"}

    def _update_center_configured_markets(self) -> List[str]:
        try:
            return self._valid_markets_list(getattr(settings, "PLUGIN_MARKET", ""))
        except Exception:
            return []

    def _set_update_center_job(self, kind: str, patch: Dict[str, Any], *, state: Optional[Dict[str, Any]] = None,
                               persist: bool = True, render: bool = True) -> Dict[str, Any]:
        """Write one normalized update job without importing presentation code."""
        from ..domain.update_jobs import set_update_job

        getter = getattr(self, "get_data", None)
        target = state if isinstance(state, dict) else (getter("tg_console_state") if callable(getter) else {})
        if not isinstance(target, dict):
            target = {}
        jobs = set_update_job(target.get("update_jobs"), kind, patch)
        target["update_jobs"] = jobs
        job = dict(jobs.get(kind) or {})
        if persist and state is None:
            saver = getattr(self, "_save_tg_console_state", None)
            if callable(saver):
                saver(target)
            else:
                save = getattr(self, "save_data", None)
                if callable(save):
                    save("tg_console_state", target)
        hook = getattr(self, "_update_center_job_changed", None)
        if render and callable(hook) and job:
            try:
                hook(kind, job, target)
            except Exception as err:
                logger.debug(f"Signal 更新中心卡片同步失败：{telegram_secrets.telegram_safe_error(err)}")
        return job

    def _build_update_status(self) -> Dict[str, Any]:
        result = {"safe_mode": True, "note": "遵循宿主更新通道：正式版检查后由 MoviePilot 确认安装；开发版只触发一次整体升级。", "moviepilot": {}}
        local = self._get_local_versions()
        result["moviepilot"].update(local)
        checks = []
        if "后端" in self._mp_update_types:
            checks.append(self._check_one_release("后端", "https://api.github.com/repos/jxxghp/MoviePilot/releases", local.get("backend_version")))
        if "前端" in self._mp_update_types:
            checks.append(self._check_one_release("前端", "https://api.github.com/repos/jxxghp/MoviePilot-Frontend/releases", local.get("frontend_version")))
        result["moviepilot"]["checks"] = checks
        # MoviePilot 的更新是整体镜像升级，以后端为主版本、前端版本号跟着后端发布。
        # 前端仓库可能先行发布 vX.Y.0 而后端尚未跟上，那种情况不是可执行的更新。
        backend_checks = [x for x in checks if x.get("type") == "后端"]
        if backend_checks:
            has_update = any(x.get("has_update") for x in backend_checks)
        else:
            has_update = any(x.get("has_update") for x in checks)
        result["moviepilot"]["has_update"] = has_update
        return result

    @staticmethod
    def _dispatch_moviepilot_restart(data: Dict[str, Any]) -> None:
        mp = data.setdefault("moviepilot", {})
        try:
            from app.sdk.services import SystemHelper
            SystemHelper.restart()
            mp["restart_dispatched"] = True
        except Exception as err:
            mp["restart_error"] = str(err)

    def _dispatch_moviepilot_upgrade(self, data: Dict[str, Any]) -> None:
        """按用户选择的执行方式处理 MoviePilot 更新。

        Dev 宿主维持原有的直接触发。Release 宿主分流：
        「全自动更新」直接用宿主受管更新状态机开始下载，下载就绪后由推进器
        自动安装并重启；任何一步不可用或失败都退回「通知后手动更新」，让更新
        停在用户看得见、能接手的位置。upgrade_dev() 会让 Release 宿主切到 Dev，
        任何情况下都不能调用。
        """
        from ..infrastructure import notice_transport
        mp = data.setdefault("moviepilot", {})
        if str(getattr(settings, "MOVIEPILOT_AUTO_UPDATE", "") or "").strip().lower() != "dev":
            mp["upgrade_channel"] = "release"
            mp["upgrade_manual_required"] = True
            # Release 更新走宿主状态机：旧宿主 `/update` 交互会另开一条消息并带过期
            # 会话，因此保持不用。手动模式等卡片确认；全自动模式立刻开始下载同一套
            # 宿主受管更新，随后由推进器接管安装与重启。
            if self._mp_update_mode() == "auto":
                self._start_moviepilot_auto_update(mp)
            return
        try:
            from app.sdk.services import SystemHelper

            upgrade_dev = getattr(SystemHelper, "upgrade_dev", None)
            if not callable(upgrade_dev):
                mp["upgrade_error"] = "当前 MoviePilot 未提供插件可用的升级入口"
                return
            ok, message = upgrade_dev()
            mp["upgrade_dispatched"] = bool(ok)
            mp["upgrade_channel"] = "dev"
            if message:
                mp["upgrade_message"] = str(message)
            if not ok:
                mp["upgrade_error"] = str(message or "MoviePilot 升级请求失败")
        except Exception as err:
            mp["upgrade_error"] = str(err)

    # 全自动更新的推进节奏：宿主下完包就接力按下安装重启，最多等 30 分钟。
    _AUTO_INSTALL_POLL_SECONDS = 20
    _AUTO_INSTALL_MAX_POLLS = 90

    def _mp_update_mode(self) -> str:
        """系统更新的执行方式；缺省与旧配置一律按手动处理。"""
        mode = str(getattr(self, "_mp_update_execution_mode", "manual") or "manual").strip().lower()
        return "auto" if mode == "auto" else "manual"

    _INSTALL_GUARD_SECONDS = 1800

    def _moviepilot_install_in_progress(self) -> bool:
        """安装重启窗口内不让新一轮检查覆盖状态，否则重启后的版本核对永不执行。

        窗口有上限：状态超过运行时限仍停在 installing 时不再拦检查，避免一次
        没有真正重启的失败安装让系统更新检查永久失效。
        """
        try:
            state = self.get_data("tg_console_state") or {}
        except Exception:
            return False
        if not isinstance(state, dict):
            return False
        jobs = state.get("update_jobs") if isinstance(state.get("update_jobs"), dict) else {}
        job = jobs.get("mp_update") if isinstance(jobs.get("mp_update"), dict) else {}
        if not str(job.get("phase") or ""):
            job = state.get("moviepilot_update_panel") if isinstance(state.get("moviepilot_update_panel"), dict) else {}
        if str(job.get("phase") or "") != "installing":
            return False
        updated_at = float(job.get("updated_at") or 0)
        if updated_at and datetime.now().timestamp() - updated_at > UpdateGovernanceMixin._INSTALL_GUARD_SECONDS:
            return False
        return True

    @staticmethod
    def _moviepilot_upgrade_target(mp: Dict[str, Any]) -> str:
        checks = mp.get("checks") if isinstance(mp.get("checks"), list) else []
        for item in checks:
            if isinstance(item, dict) and item.get("has_update"):
                return str(item.get("latest_version") or item.get("latest") or "").strip()
        return ""

    def _start_moviepilot_auto_update(self, mp: Dict[str, Any]) -> None:
        """全自动模式：立刻让宿主状态机开始下载，下载完成后再自动安装重启。"""
        from ..infrastructure import notice_transport
        target = UpdateGovernanceMixin._moviepilot_upgrade_target(mp)
        if not target:
            mp["upgrade_auto_error"] = "未取得目标版本，已改为通知后手动更新"
            return
        already = ""
        try:
            probe_ok, _probe_message, probe = notice_transport.moviepilot_release_action("status", target)
            if probe_ok:
                already = str((probe or {}).get("state") or "")
        except Exception:
            already = ""
        if already in {"downloading", "ready", "installing"}:
            # 宿主侧已经在推进（上一次检查起过，或用户手动点过）：接力，不重开下载，
            # 也不把「已经在下载」误报成自动更新失败。
            UpdateGovernanceMixin._adopt_moviepilot_auto_update(mp, target, already)
            return
        try:
            ok, message, status = notice_transport.moviepilot_release_action("download", target)
        except Exception as err:
            mp["upgrade_auto_error"] = f"自动下载启动失败：{self._update_error_detail(err)}"
            return
        if not ok:
            mp["upgrade_auto_error"] = str(message or "自动下载未能启动")
            return
        UpdateGovernanceMixin._adopt_moviepilot_auto_update(mp, target, str((status or {}).get("state") or ""))

    @staticmethod
    def _adopt_moviepilot_auto_update(mp: Dict[str, Any], target: str, host_state: str) -> None:
        """把「自动更新已经在跑」写回检查结果，供卡片与通知共用同一口径。"""
        mp["upgrade_manual_required"] = False
        mp["upgrade_download_started"] = host_state in {"downloading", "ready"}
        mp["upgrade_auto_install"] = True
        mp["upgrade_target_version"] = target
        mp["upgrade_host_state"] = host_state

    def _schedule_moviepilot_auto_install(self, version: str, attempt: int = 0) -> None:
        """下载就绪即自动安装：无人确认模式下由这里接力按下安装与重启。"""
        from ..infrastructure import notice_transport
        target = str(version or "")
        if not target or self._should_cancel():
            return
        if not notice_transport.moviepilot_release_ports():
            UpdateGovernanceMixin._finish_moviepilot_auto_update(
                self, False, "宿主更新接口不可用，已改为通知后手动更新")
            return
        try:
            timer = self._track_runtime_timer(threading.Timer(
                UpdateGovernanceMixin._AUTO_INSTALL_POLL_SECONDS,
                self._poll_moviepilot_auto_install, args=(target, attempt)))
            timer.daemon = True
            timer.name = "Signal-mp-auto-install"
            timer.start()
        except Exception as err:
            logger.warning(f"Signal 全自动更新推进器未能启动：{telegram_secrets.telegram_safe_error(err)}")

    def _poll_moviepilot_auto_install(self, version: str, attempt: int) -> None:
        """轮询宿主下载状态；就绪就安装，失败或超时退回人工能接手的状态。"""
        from ..infrastructure import notice_transport
        if self._should_cancel():
            return
        try:
            ok, message, status = notice_transport.moviepilot_release_action("status", version)
        except Exception as err:
            UpdateGovernanceMixin._finish_moviepilot_auto_update(
                self, False, f"自动安装中止：{self._update_error_detail(err)}")
            return
        phase = str(status.get("state") or "")
        if phase == "ready" and status.get("can_install"):
            self._install_moviepilot_auto_update(version)
            return
        if phase == "installing":
            return
        if phase == "downloading" or (ok and phase in {"available", "ready"}):
            if attempt >= UpdateGovernanceMixin._AUTO_INSTALL_MAX_POLLS:
                UpdateGovernanceMixin._finish_moviepilot_auto_update(
                    self, False, "自动安装等待超时，已改为通知后手动更新", phase)
                return
            self._schedule_moviepilot_auto_install(version, attempt + 1)
            return
        UpdateGovernanceMixin._finish_moviepilot_auto_update(
            self, False, str(message or "更新包未能就绪，已改为通知后手动更新"), phase)

    def _install_moviepilot_auto_update(self, version: str) -> None:
        """先落地「正在安装」状态与通知，再请求宿主安装重启。"""
        from ..infrastructure import notice_transport
        UpdateGovernanceMixin._set_update_center_job(self, "mp_update", {
            "phase": "installing", "message": "更新包已就绪，正在自动安装并重启 MoviePilot…",
            "error": "", "progress": 100, "target_version": version, "steps": ["status", "check"],
        }, persist=True)
        self._notify_moviepilot_auto_update(
            True, "系统更新", "更新包已就绪，正在自动安装并重启 MoviePilot。服务恢复后 Signal 会核对版本。")
        try:
            ok, message, status = notice_transport.moviepilot_release_action("install", version)
        except Exception as err:
            ok, message, status = False, self._update_error_detail(err), {}
        if not ok:
            # 宿主可能已经把包下好（ready）只是重启被拒：那就把「确认重启安装」留给用户，
            # 而不是给一个只会原地打转的重新检查。
            UpdateGovernanceMixin._finish_moviepilot_auto_update(
                self, False, str(message or "安装重启请求失败"),
                str((status or {}).get("state") or ""))

    def _finish_moviepilot_auto_update(self, ok: bool, message: str, host_state: str = "") -> None:
        """自动流程失败时退回可人工接手的状态，绝不让更新卡在中间态。

        宿主已经把包下好（ready）时不能落到 failed：那一步需要的是「确认重启安装」
        按钮，而不是重新检查，否则用户会看到按不动或者原地打转的入口。
        """
        detail = str(message or "").strip() or "自动更新未完成"
        if not ok and str(host_state or "") == "ready":
            UpdateGovernanceMixin._set_update_center_job(self, "mp_update", {
                "phase": "ready", "message": detail, "error": detail,
                "steps": ["install", "status", "check"],
            }, persist=True)
        else:
            UpdateGovernanceMixin._set_update_center_job(self, "mp_update", {
                "phase": "success" if ok else "failed", "message": detail,
                "error": "" if ok else detail, "steps": ["check", "status"],
            }, persist=True)
        self._notify_moviepilot_auto_update(bool(ok), "系统更新" if ok else "系统更新异常", detail)

    def _notify_moviepilot_auto_update(self, ok: bool, title: str, text: str) -> None:
        """全自动流程没有用户点击，结果必须自己说清楚。"""
        if not self._task_outcome_notification_enabled(self._mp_update_scheduled_notify):
            return
        try:
            from ..domain.rich_notification import build_mp_update_rich
            from ..infrastructure import notice_transport
            self._notify_fusion_task_outcome(
                mtype=self._notification_type(getattr(self, "_mp_update_notify_type", "Plugin")),
                title=title, text=text, outcome=text, success=bool(ok),
                component="mp_update", task_key="mp_update", task_group="更新管理",
                affected_owner="moviepilot",
                notification_status="changed" if ok else "error",
                notification_target="moviepilot",
                rich_spec=build_mp_update_rich(
                    {"upgrade_dispatched": bool(ok), "upgrade_auto_install": True},
                    title=title,
                    text=text,
                    success=bool(ok),
                    error=None if ok else text,
                    host_url=notice_transport.moviepilot_url(),
                ),
            )
        except Exception as err:
            logger.warning(f"Signal 系统更新通知发送失败：{telegram_secrets.telegram_safe_error(err)}")

    @staticmethod
    def _read_frontend_package_version() -> str:
        """读取实际运行前端包的版本；缺失时回退到宿主 version.py。"""
        candidates = []
        for key in ("MOVIEPILOT_FRONTEND_PACKAGE", "SIGNAL_FRONTEND_PACKAGE"):
            value = str(os.environ.get(key) or "").strip()
            if value:
                candidates.append(Path(value))
        candidates.extend((
            Path.cwd().parent / "MoviePilot-Frontend" / "package.json",
            Path.cwd() / "MoviePilot-Frontend" / "package.json",
        ))
        for path in candidates:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            version = str(payload.get("version") or "").strip()
            if version:
                return version if version.startswith("v") else f"v{version}"
        return ""

    @staticmethod
    def _get_local_versions() -> Dict[str, Any]:
        data = {}
        try:
            from version import APP_VERSION, FRONTEND_VERSION
            data.update({"backend_version": str(APP_VERSION), "frontend_version": str(FRONTEND_VERSION)})
        except Exception as err:
            data["version_error"] = str(err)
        actual_frontend = UpdateGovernanceMixin._read_frontend_package_version()
        if actual_frontend:
            data["frontend_version"] = actual_frontend
        return data

    @staticmethod
    def _version_nums(value: Any) -> List[int]:
        return [int(x) for x in re.findall(r"\d+", str(value or ""))]

    @staticmethod
    def _host_major_version() -> int:
        """读取宿主主版本，用于选择同代 release 通道。

        Signal 3.0.0 只对 MoviePilot V3 负责，因此默认代际为 3；只有宿主明确自报
        其它主版本时才跟随，避免把 V2 的最新版拿来和 V3 本地版本比较。
        """
        try:
            from version import APP_VERSION

            nums = re.findall(r"\d+", str(APP_VERSION or ""))
            if nums:
                return int(nums[0])
        except Exception:
            pass
        return 3

    @staticmethod
    def _update_error_detail(error: Any) -> str:
        """Keep the failure detail while removing configured request credentials."""
        detail = str(error or "")
        headers = settings.GITHUB_HEADERS
        proxies = settings.PROXY
        secrets = []
        if isinstance(headers, dict):
            for key, value in headers.items():
                if str(key).lower() in {"authorization", "cookie", "x-api-key"} and value:
                    secrets.extend([str(value), str(value).split(" ", 1)[-1]])
        if isinstance(proxies, dict):
            for value in proxies.values():
                try:
                    endpoint = urlsplit(str(value or ""))
                    secrets.extend(part for part in (endpoint.username, endpoint.password) if part)
                except ValueError:
                    continue
        for secret in sorted(set(secrets), key=len, reverse=True):
            detail = detail.replace(secret, "[已隐藏]").replace(unquote(secret), "[已隐藏]")
        detail = re.sub(r"(https?://)[^\s/@]+@", r"\1[已隐藏]@", detail)
        detail = re.sub(r"(?i)([?&](?:access_token|api_key|token|password|secret)=)[^&\s'\")]+", r"\1[已隐藏]", detail)
        return detail

    @staticmethod
    @contextmanager
    def _update_response(url: str, *, headers: Optional[Dict[str, Any]] = None):
        # Current V3 RequestUtils retries an idempotent GET once on a broken
        # connection only when it owns a session. Keep the configured egress;
        # use the host release check's 60-second timeout and retain exceptions.
        request = RequestUtils(proxies=settings.PROXY, headers=headers, timeout=60, use_session=True)
        response = None
        try:
            try:
                response = request.get_res(url=url, raise_exception=True)
            except Exception as err:
                detail = UpdateGovernanceMixin._update_error_detail(err)
                raise RuntimeError(f"请求失败：{type(err).__name__}：{detail}") from err
            if response is None:
                raise RuntimeError("未获取到响应（宿主未提供底层原因）")
            if response.status_code != 200:
                status = response.status_code
                reason = {
                    401: "认证失败", 403: "访问被拒绝", 404: "资源不存在或无权访问",
                    429: "请求过于频繁", 500: "服务端错误", 502: "网关错误",
                    503: "服务暂不可用", 504: "网关超时",
                }.get(status, "请求未成功")
                if status == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
                    reason = "GitHub API 请求额度已用尽"
                raise RuntimeError(f"HTTP {status}：{reason}")
            yield response
        finally:
            try:
                if response is not None:
                    response.close()
            finally:
                request.close()

    def _check_one_release(self, label: str, url: str, local_version: Any) -> Dict[str, Any]:
        item = {"type": label, "local_version": str(local_version or "未知"), "latest_version": "", "has_update": False, "error": ""}
        major = self._host_major_version()
        try:
            with self._update_response(url, headers=settings.GITHUB_HEADERS) as response:
                try:
                    releases = response.json()
                except ValueError:
                    item["error"] = "release 响应不是有效的 JSON"
                    return item
            if not isinstance(releases, list) or any(not isinstance(release, dict) for release in releases):
                item["error"] = "release 响应结构错误：应为版本列表"
                return item
            same_generation = [
                r for r in releases
                if not r.get("draft") and not r.get("prerelease")
                and re.fullmatch(rf"v{major}\.\d+\.\d+", str(r.get("tag_name", "")))
            ]
            if not same_generation:
                item["error"] = f"未找到 v{major} 稳定 release"
                return item
            latest = sorted(same_generation, key=lambda r: self._version_nums(r.get("tag_name")))[-1]
            latest_version = str(latest.get("tag_name") or "")
            item.update({"latest_version": latest_version, "published_at": latest.get("published_at"), "body": str(latest.get("body") or "")[:1000]})
            if self._version_nums(latest_version) > self._version_nums(local_version):
                item["has_update"] = True
        except Exception as err:
            item["error"] = str(err)
        return item

    @staticmethod
    def _format_update_status_text(data: Dict[str, Any]) -> str:
        mp = data.get("moviepilot") or {}
        lines = ["🔄 系统更新检查", f"⦁ 后端本地：{mp.get('backend_version', '未知')}", f"⦁ 前端本地：{mp.get('frontend_version', '未知')}"]
        if mp.get("version_error"):
            lines.append(f"⦁ 本地版本读取失败：{mp['version_error']}")
        for item in mp.get("checks") or []:
            status = "有更新" if item.get("has_update") else "无更新"
            if item.get("error"):
                status = f"异常：{item.get('error')}"
            lines.append(f"⦁ {item.get('type')}：{status}｜最新 {item.get('latest_version') or '未知'}")
        if mp.get("check_warning"):
            lines.append(f"⦁ 更新检查：{mp['check_warning']}")
        if mp.get("upgrade_dispatched"):
            lines.append(f"⦁ 更新执行：已触发 MoviePilot 升级重启{('｜' + str(mp.get('upgrade_message'))) if mp.get('upgrade_message') else ''}")
        elif mp.get("upgrade_auto_error"):
            lines.append(f"⦁ 自动更新未启动：{mp.get('upgrade_auto_error')}（已改为通知后手动更新）")
        elif mp.get("upgrade_auto_install"):
            lines.append("⦁ 自动更新：已开始下载，下载完成后会自动重启安装")
        elif mp.get("upgrade_manual_required"):
            lines.append("⦁ 正式版更新：请在 MoviePilot 系统更新页面确认安装")
        elif mp.get("upgrade_error"):
            lines.append(f"⦁ 更新执行：失败｜{mp.get('upgrade_error')}")
        elif mp.get("restart_dispatched"):
            lines.append("⦁ 更新执行：已触发 MoviePilot 重启")
        elif mp.get("restart_error"):
            lines.append(f"⦁ 更新执行：失败｜{mp.get('restart_error')}")
        return "\n".join(lines)

    def _build_market_status(self) -> Dict[str, Any]:
        settings_markets = self._valid_markets_list(settings.PLUGIN_MARKET)
        last = self.get_data("last_market_update") or {}
        return {"status": "已直接接替", "note": "本插件直接同步插件库记录，不依赖原插件库更新推送插件。", "enabled": self._market_update_enabled, "cron": self._market_update_cron, "settings_count": len(settings_markets), "last_update": last.get("time"), "last_wiki_count": len(last.get("wiki_markets") or [])}

    def _build_market_update_status(self, apply: bool = False) -> Dict[str, Any]:
        blacklist = self._market_update_blacklist_list()
        blocked_addresses, blocked_hosts = self._market_blacklist_matchers(blacklist)
        discovered_markets = self._fetch_wiki_markets()
        settings_markets = self._valid_markets_list(settings.PLUGIN_MARKET)
        wiki_markets = [x for x in discovered_markets if not self._market_address_blocked(x, blocked_addresses, blocked_hosts)]
        kept_settings_markets = [x for x in settings_markets if not self._market_address_blocked(x, blocked_addresses, blocked_hosts)]
        blocked_from_settings = [x for x in settings_markets if self._market_address_blocked(x, blocked_addresses, blocked_hosts)]
        blocked_markets = self._dedupe([x for x in discovered_markets if self._market_address_blocked(x, blocked_addresses, blocked_hosts)] + blocked_from_settings)
        invalid_from_settings = [x for x in kept_settings_markets if not self._is_valid_market_address(x)]
        kept_settings_markets = [x for x in kept_settings_markets if self._is_valid_market_address(x)]
        other_markets = [x for x in kept_settings_markets if x not in wiki_markets]
        last = self.get_data("last_market_update") or {}
        last_wiki = self._valid_markets_list(last.get("wiki_markets") or [])
        baseline_ready = bool(last_wiki)
        new_markets = [x for x in wiki_markets if x not in last_wiki and x not in settings_markets]
        # 增量补充：保留用户维护的现有清单，只追加 Wiki 新出现的仓库；
        # 首次运行只建立 Wiki 基线快照；配置为空时按 Wiki 全量做一次性
        # 引导，保证控制台的“尚未配置插件市场”恢复入口有效。
        if not settings_markets:
            write_markets = self._dedupe(wiki_markets)
            new_markets = list(write_markets)
        elif not baseline_ready:
            write_markets = list(kept_settings_markets)
            new_markets = []
        else:
            write_markets = self._dedupe(kept_settings_markets + new_markets)
        has_update = bool(new_markets)
        empty_write_blocked = not write_markets and bool(settings_markets)
        result = {"success": not empty_write_blocked, "dry_run": not apply, "has_update": has_update, "strategy": "sync", "legacy_strategy": self._market_update_strategy, "wiki_markets": wiki_markets, "settings_markets": settings_markets, "other_markets": other_markets, "write_markets": write_markets, "new_markets": new_markets, "blacklist": blacklist, "blocked_markets": blocked_markets, "blocked_from_settings": blocked_from_settings, "invalid_markets": invalid_from_settings, "baseline_recorded": bool(apply and not baseline_ready), "settings_written": False, "env_written": False}
        if empty_write_blocked:
            result["error"] = "过滤后插件库目标为空，未写入：为避免清空 MoviePilot 插件市场已中止本次同步"
            logger.error(f"插件库同步中止：过滤后目标为空，当前配置 {len(settings_markets)} 个库、拦截 {len(blocked_markets)} 个、无效 {len(invalid_from_settings)} 个")
            return result
        if apply:
            if write_markets != settings_markets:
                settings.PLUGIN_MARKET = ",".join(write_markets)
                result["settings_written"] = True
            result["env_written"] = self._write_app_env_key("PLUGIN_MARKET", ",".join(write_markets))
            self.save_data("last_market_update", {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "wiki_markets": wiki_markets, "settings_markets": settings_markets, "new_markets": new_markets, "has_update": has_update, "blacklist": blacklist, "blocked_markets": blocked_markets, "invalid_markets": invalid_from_settings})
        return result

    def _market_update_blacklist_list(self) -> List[str]:
        return [str(item).strip() for item in (self._market_update_blacklist or []) if str(item).strip()]

    @staticmethod
    def _normalize_market_address(value: Any) -> str:
        text = str(value or "").strip().lower()
        if not text:
            return ""
        text = text.rstrip("/")
        if text.endswith(".git"):
            text = text[: -len(".git")].rstrip("/")
        return text

    @staticmethod
    def _market_blacklist_matchers(blacklist: Any) -> Tuple[Set[str], Set[str]]:
        addresses: Set[str] = set()
        hosts: Set[str] = set()
        for item in (blacklist or []):
            normalized = UpdateGovernanceMixin._normalize_market_address(item)
            if not normalized:
                continue
            addresses.add(normalized)
            bare = normalized.split("://", 1)[-1]
            if "/" not in bare:
                hosts.add(bare)
        return addresses, hosts

    @staticmethod
    def _market_address_blocked(address: Any, addresses: Set[str], hosts: Set[str]) -> bool:
        normalized = UpdateGovernanceMixin._normalize_market_address(address)
        if not normalized:
            return False
        if normalized in addresses:
            return True
        host = normalized.split("://", 1)[-1].split("/", 1)[0]
        return bool(host) and host in hosts

    def _fetch_wiki_markets(self) -> List[str]:
        url = "https://wiki.movie-pilot.org/zh/plugin"
        try:
            with self._update_response(url) as response:
                text = response.text or ""
        except RuntimeError as err:
            raise RuntimeError(f"插件库记录页面获取失败：{err}") from err
        links = _WikiRepositoryLinks()
        links.feed(text)
        markets = self._dedupe(links.urls)
        if not markets:
            raise RuntimeError("插件库记录页面未包含有效的仓库地址，未修改现有插件库")
        return markets

    @staticmethod
    def _is_valid_market_address(address: Any) -> bool:
        """插件库地址有效性：拒绝文档/文件链接与明显不完整的地址。"""
        text = str(address or "").strip()
        if not text:
            return False
        try:
            url = urlsplit(text)
        except ValueError:
            return False
        if url.scheme not in {"http", "https"} or not url.netloc:
            return False
        if url.query or url.fragment:
            return False
        parts = [part for part in url.path.strip("/").split("/") if part]
        if len(parts) < 2:
            return False
        host = url.netloc.lower()
        if host in {"github.com", "gitee.com"} and len(parts) != 2:
            return False
        if host == "gitlab.com" and "-" in parts:
            return False
        last = parts[-1].removesuffix(".git")
        if not last or not re.fullmatch(r"[A-Za-z0-9_.-]+", last):
            return False
        if "." in last and re.search(r"\.(md|html?|txt|json|ya?ml|py|js|ts|css|png|jpe?g|gif|svg|pdf|zip)$", last, re.I):
            return False
        return True

    @staticmethod
    def _valid_markets_list(value: Any) -> List[str]:
        raw = []
        if not value:
            return []
        if isinstance(value, str):
            raw = [x.strip() for x in value.split(",")]
        elif isinstance(value, dict):
            raw = [str(v).strip() for v in value.values()]
        elif isinstance(value, list):
            for item in value:
                raw.extend(UpdateGovernanceMixin._valid_markets_list(item))
        else:
            raw = [str(value).strip()]
        result = []
        for item in raw:
            if not item:
                continue
            result.append(item if item.endswith("/") else item + "/")
        return UpdateGovernanceMixin._dedupe(result)

    @staticmethod
    def _dedupe(items: List[str]) -> List[str]:
        seen = set()
        result = []
        for item in items or []:
            if item and item not in seen:
                seen.add(item)
                result.append(item)
        return result

    @staticmethod
    def _write_app_env_key(key: str, value: str) -> bool:
        env_path = Path(settings.CONFIG_PATH) / "app.env"
        lines = []
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        prefix = key + "="
        replaced = False
        out = []
        for line in lines:
            if line.startswith(prefix):
                out.append(f"{key}={value}")
                replaced = True
            else:
                out.append(line)
        if not replaced:
            out.append(f"{key}={value}")
        rendered = "\n".join(out) + "\n"
        current = env_path.read_text(encoding="utf-8", errors="ignore") if env_path.exists() else ""
        if rendered == current:
            return False
        env_path.write_text(rendered, encoding="utf-8")
        return True

    @staticmethod
    def _format_market_update_text(data: Dict[str, Any]) -> str:
        lines = [
            "🧩 插件库同步",
            f"⦁ Wiki记录：{len(data.get('wiki_markets') or [])} 个",
            f"⦁ 当前配置：{len(data.get('settings_markets') or [])} 个",
            f"⦁ 第三方保留：{len(data.get('other_markets') or [])} 个",
            f"⦁ 新发现：{len(data.get('new_markets') or [])} 个",
            f"⦁ 黑名单拦截：{len(data.get('blocked_markets') or [])} 个",
            f"⦁ 无效剔除：{len(data.get('invalid_markets') or [])} 个",
            f"⦁ 写入当前配置：{'已执行' if data.get('settings_written') else '未执行'}",
            f"⦁ 写入 app.env：{'已执行' if data.get('env_written') else '未执行'}",
        ]
        for url in (data.get('new_markets') or [])[:5]:
            lines.append(f"⦁ 新库：{url}")
        for url in (data.get('blocked_markets') or [])[:5]:
            lines.append(f"⦁ 拦截库：{url}")
        for url in (data.get('invalid_markets') or [])[:5]:
            lines.append(f"⦁ 无效地址：{url}")
        if not data.get("success"):
            lines.append(f"⦁ 同步失败：{data.get('error') or '插件库同步未完成'}")
        return "\n".join(lines)

    @staticmethod
    def _market_update_outcome(data: Dict[str, Any]) -> str:
        writes = int(bool(data.get("settings_written"))) + int(bool(data.get("env_written")))
        blocked = len(data.get("blocked_markets") or [])
        invalid = len(data.get("invalid_markets") or [])
        if data.get("success"):
            parts = []
            if writes:
                parts.append(f"同步 {writes} 处插件库配置")
            if blocked:
                parts.append(f"拦截 {blocked} 个插件库")
            if invalid:
                parts.append(f"剔除 {invalid} 个无效地址")
            return "已" + "，".join(parts) if parts else "插件库检查完成，未执行变更"
        detail = str(data.get("error") or "").strip() or "插件库同步未完成"
        return f"插件库同步失败：{detail}"

    @staticmethod
    def _moviepilot_update_outcome(data: Dict[str, Any], success: bool) -> str:
        mp = data.get("moviepilot") or {}
        if success:
            if mp.get("upgrade_dispatched"):
                return "已触发 MoviePilot 升级并重启"
            if mp.get("upgrade_auto_install"):
                return "已自动开始下载更新包，下载完成后会自动重启安装"
            if mp.get("upgrade_download_started"):
                return "已自动开始下载更新包，下载完成后请在通知里确认重启"
            if mp.get("upgrade_manual_required"):
                return "发现正式版更新，请在 MoviePilot 中确认安装"
            if mp.get("has_update"):
                return "检测到更新，但未触发 MoviePilot 整体升级"
            return "检查完成，MoviePilot 已是最新版本"
        detail = str(mp.get("upgrade_error") or mp.get("restart_error") or "更新请求未被接受")[:120]
        return f"MoviePilot 更新触发失败：{detail}"

    def _auto_update_installed_plugins(self, apply: bool = True, manual_targets: Optional[List[Dict[str, Any]]] = None,
                                       progress: Optional[Any] = None) -> Dict[str, Any]:
        """检查、手动与自动更新共享宿主绑定来源，绝不跨库寻找更高版本。

        自动模式与手动点击走同一条自更新通道：Signal 自身的新版本由本插件
        发起宿主安装，重启后的新实例核实版本与来源后回填结果。
        """
        from ..infrastructure import plugin_updates

        manual = manual_targets is not None
        auto_install = bool(self._plugin_auto_install_enabled) or manual
        out: Dict[str, Any] = {"auto_install": auto_install,
                               "updatable": [], "updated": [], "failed": [], "skipped": []}
        requested = {str(item.get("id") or ""): {**item, "name": item.get("name") or item.get("id")}
                     for item in (manual_targets or []) if isinstance(item, dict)}
        if manual and (not requested or len(requested) != len(manual_targets) or any(
                not all(str(item.get(key) or "") for key in ("id", "old", "new", "repo_url")) for item in requested.values())):
            return {**out, "error": "手动更新目标不完整，请重新检查更新"}
        handled = set()
        if not self._update_center_configured_markets():
            return {**out, "error": "尚未配置插件市场", "error_code": "market_unconfigured"}
        try:
            from ..infrastructure.notice_transport import plugin_manager_class
            PluginManager = plugin_manager_class()
            from app.db.oper.systemconfig import SystemConfigOper
            from app.schemas.types import SystemConfigKey
        except Exception as err:
            out["error"] = f"加载插件管理器失败：{self._update_error_detail(err)}"
            return out
        try:
            installed_ids = list(dict.fromkeys(str(pid) for pid in (
                SystemConfigOper().get(SystemConfigKey.UserInstalledPlugins) or [])))
            local_ver = {str(p.id): str(p.plugin_version or "")
                         for p in (PluginManager().get_local_plugins() or [])}
            # 正在运行的插件服务（可选跳过）
            running = set()
            try:
                from app.scheduler import Scheduler
                for s in (Scheduler().list() or []):
                    if str(getattr(s, "status", "") or "").strip() in SCHEDULE_ACTIVE_STATUSES:
                        running.add(s.id)
            except Exception:
                pass
            scope_mode = str(getattr(self, "_plugin_auto_install_scope_mode", "all") or "all").strip().lower()
            if scope_mode not in {"all", "include", "exclude"}:
                scope_mode = "all"
            exclude = set(self._plugin_auto_install_exclude_ids or []) if scope_mode == "exclude" else set()
            include = set(self._plugin_auto_install_install_ids or []) if scope_mode == "include" else set()
            # MoviePilot 以类名作为插件 ID；正式包名同时保留，避免类名变化后失效。
            self_ids = {str(item).strip().lower() for item in getattr(self, "SELF_UPDATE_PLUGIN_IDS", ())
                        if str(item).strip()}
            self_ids.add(str(type(self).__name__ or "").strip().lower())
            for pid in installed_ids:
                if manual and pid not in requested:
                    continue
                expected = requested.get(pid) or {}
                oldv = local_ver.get(pid, "")
                try:
                    info = plugin_updates.inspect_bound_candidate(pid, oldv)
                    newer = bool(info and plugin_updates.version_is_newer(info["new"], oldv))
                except Exception as err:
                    message = self._update_error_detail(err)
                    logger.warning(f"Signal 核实插件 {pid} 绑定更新失败：{message}")
                    out["failed"].append({**expected, "id": pid, "name": expected.get("name") or pid,
                                          "msg": message, "check_only": True})
                    out["check_failed"] = True
                    handled.add(pid)
                    continue
                if not newer:
                    if manual:
                        out["skipped"].append({**expected, "reason": "当前无可更新项", "stale": True,
                                               "already_current": bool(info and oldv == expected.get("new"))})
                        handled.add(pid)
                    continue
                self_target = bool(pid) and pid.strip().lower() in self_ids
                if pid.lower() in {"moviepilot", "agentopsassistant"}:
                    info["blocked"] = "请在 MoviePilot 插件管理中更新本体"
                elif not self_target and any(pid == job or str(job).startswith(pid + ".") for job in running):
                    # 自更新必然停掉本插件：调用它的定时任务与同刻启动的兄弟
                    # 任务都会命中「正在运行」。自更新不看自己的运行中任务，
                    # 其它插件仍保留这道保护。
                    info["blocked"] = "插件任务正在运行"
                out["updatable"].append(info)
                if manual:
                    handled.add(pid)
                    if not plugin_updates.same_target(expected, info):
                        out["skipped"].append({**expected, "reason": "更新列表已刷新", "stale": True})
                        continue
                if not (apply and auto_install):
                    continue
                # 尊重排除/仅选名单；运行中不动；不可执行项不触发安装。
                if info.get("blocked") or (not manual and pid in exclude):
                    out["skipped"].append({**info, "reason": "排除/本体"})
                    continue
                if not manual and scope_mode == "include" and pid not in include:
                    out["skipped"].append({**info, "reason": "不在自动更新列表"})
                    continue
                busy = getattr(self, "_notice_busy_plugin_ids", None)
                if not manual and callable(busy) and pid in busy():
                    out["skipped"].append({**info, "reason": "通知更新正在执行或等待核实"})
                    continue
                self_record = None
                if self_target:
                    try:
                        self_record = self._self_update_reserve(info, source="manual" if manual else "auto")
                    except Exception as err:
                        out["failed"].append({**info, "msg": self._update_error_detail(err)})
                        continue
                    if self_record is None:
                        # 上一次自更新可能仍在执行：不重复安装，也不谎报失败。
                        out["updatable"].remove(info)
                        out["skipped"].append({**info, "reason": "该更新正在执行", "stale": True})
                        continue
                try:
                    if callable(progress):
                        progress({"phase": "updating", "message": f"正在更新插件 {info['name']}…", "items": out["updatable"]})
                    result = plugin_updates.install_bound_update(info)
                except Exception as err:
                    result = {"status": "failed", "message": self._update_error_detail(err)}
                if self_record is not None:
                    # 一旦宿主停掉本实例，结果只能由重启后的新实例回填。
                    self._self_update_settle(self_record, result)
                # Every attempt consumes the old snapshot. Only a freshly
                # verified bound candidate may become another update button.
                out["updatable"].remove(info)
                if result.get("candidate"):
                    out["updatable"].append(result["candidate"])
                if result["status"] == "stale":
                    out["skipped"].append({**info, "reason": "更新列表已刷新", "stale": True,
                                           "already_current": bool(result.get("already_current"))})
                    continue
                if result["status"] != "updated":
                    message = self._update_error_detail(result.get("message"))
                    logger.warning(f"Signal 更新插件 {pid} 未完成：{message}")
                    out["failed"].append({**info, "msg": message})
                    continue
                out["updated"].append(info)
                if callable(progress):
                    progress({"phase": "updating", "message": f"已更新插件 {info['name']}", "items": out["updatable"]})
            if manual:
                for pid in requested.keys() - handled:
                    out["skipped"].append({**requested[pid], "reason": "当前无可更新项", "stale": True})
            return out
        except Exception as err:
            out["error"] = f"插件自动更新异常：{self._update_error_detail(err)}"
            out["error_code"] = "plugin_update_exception"
            return out

    def _self_update_record(self) -> Dict[str, Any]:
        loader = getattr(self, "get_data", None)
        try:
            stored = loader(SELF_UPDATE_STATE_KEY) if callable(loader) else None
        except Exception:
            stored = None
        return dict(stored) if isinstance(stored, dict) else {}

    def _store_self_update_record(self, record: Dict[str, Any]) -> bool:
        saver = getattr(self, "save_data", None)
        if not callable(saver):
            return False
        try:
            return saver(SELF_UPDATE_STATE_KEY, dict(record or {})) is not False
        except Exception:
            return False

    def _self_update_reserve(self, target: Dict[str, Any], *, source: str = "manual") -> Optional[Dict[str, Any]]:
        """自更新先落盘一次执行记录：宿主停掉本实例后，只有它能证明这次安装。"""
        now = time.time()
        previous = self._self_update_record()
        if (str(previous.get("status") or "") == "installing"
                and now - float(previous.get("started_at") or 0) < SELF_UPDATE_IN_FLIGHT_SECONDS):
            # 同一次自更新还在执行：复用执行记录，不重复安装。
            return None
        record = {
            "schema": 1, "status": "installing", "attempt": secrets.token_hex(6),
            "plugin_id": str(target.get("id") or ""),
            "target": {key: target.get(key) for key in SELF_UPDATE_TARGET_FIELDS},
            "source": "auto" if str(source or "").strip().lower() == "auto" else "manual",
            "started_at": now, "updated_at": now, "verify_attempts": 0,
        }
        if not self._store_self_update_record(record):
            raise RuntimeError("自更新执行记录保存失败")
        return record

    def _self_update_settle(self, record: Dict[str, Any], result: Dict[str, Any]) -> None:
        """安装返回后本实例仍在运行，说明没有发生重载，由本实例收尾该记录。"""
        canceller = getattr(self, "_should_cancel", None)
        if callable(canceller) and canceller():
            # 已经被宿主停掉：结果只能交给重启后的新实例回填。
            return
        current = self._self_update_record()
        if str(current.get("attempt") or "") != str(record.get("attempt") or ""):
            return
        success = str(result.get("status") or "") == "updated"
        record.update(status="done" if success else "failed",
                      message="" if success else self._update_error_detail(result.get("message")),
                      updated_at=time.time())
        self._store_self_update_record(record)

    def _schedule_self_update_recovery(self) -> None:
        """新实例启动后核实上一次自更新并回填原消息。"""
        record = self._self_update_record()
        if str(record.get("status") or "") != "installing":
            return
        generation = getattr(self, "_runtime_generation", 0)
        try:
            timer = self._track_runtime_timer(threading.Timer(
                SELF_UPDATE_VERIFY_DELAY_SECONDS, self._verify_self_update, args=(generation,)))
            timer.daemon = True
            timer.name = "Signal-self-update-recovery"
            timer.start()
        except Exception as err:
            logger.warning(f"Signal 自更新结果恢复定时器未能启动：{err}")

    def _verify_self_update(self, generation: int) -> None:
        """只在版本、绑定来源与载荷来源三者都成立时才认为自更新成功。"""
        from ..infrastructure import plugin_updates

        record = self._self_update_record()
        if str(record.get("status") or "") != "installing":
            return
        canceller = getattr(self, "_should_cancel", None)
        if callable(canceller) and canceller(generation):
            return
        target = dict(record.get("target") or {})
        plugin_id = str(record.get("plugin_id") or type(self).__name__)
        expected = (str(target.get("source_type") or ""), str(target.get("source_key") or ""))
        attempts = int(record.get("verify_attempts") or 0) + 1
        version, bound = "", False
        try:
            loaded = plugin_updates.inspect_loaded_source(plugin_id)
            version = str(loaded.get("version") or "")
            binding = tuple(loaded.get("binding") or ())
            payload = tuple(loaded.get("payload") or ())
            bound = bool(expected[0] and expected[1]) and binding[:2] == expected and payload == expected
        except Exception as err:
            logger.warning(f"Signal 自更新结果核实暂未完成：{self._update_error_detail(err)}")
        if version and bound and self._self_update_version_reached(version, target.get("new")):
            self._finish_self_update(record, success=True, version=version)
            return
        if attempts < SELF_UPDATE_VERIFY_MAX_ATTEMPTS:
            record.update(verify_attempts=attempts, updated_at=time.time())
            self._store_self_update_record(record)
            self._schedule_self_update_recovery()
            return
        self._finish_self_update(record, success=False, version=version)

    @staticmethod
    def _self_update_version_reached(version: Any, target: Any) -> bool:
        from ..infrastructure.plugin_updates import version_is_newer

        version, target = str(version or ""), str(target or "")
        if not version or not target:
            return False
        return version == target or version_is_newer(version, target)

    def _finish_self_update(self, record: Dict[str, Any], *, success: bool, version: str) -> None:
        """把自更新结果写回原消息；旧按钮只在重新核实出真实候选后才会回来。"""
        from ..infrastructure import plugin_updates

        target = dict(record.get("target") or {})
        plugin_id = str(record.get("plugin_id") or type(self).__name__)
        target_version = str(target.get("new") or "")
        candidate = None
        if not success:
            try:
                candidate = plugin_updates.inspect_bound_candidate(plugin_id, version)
            except Exception as err:
                logger.warning(f"Signal 自更新失败后未取得可用候选：{self._update_error_detail(err)}")
        message = (f"{target.get('name') or plugin_id} 已更新至 {version or target_version}，版本已核实。" if success
                   else f"{target.get('name') or plugin_id} 更新未完成。")
        for reporter in (self._self_update_report_fusion, self._self_update_report_notice):
            try:
                reporter(record, success=success, version=version, message=message, candidate=candidate)
            except Exception as err:
                logger.warning(f"Signal 自更新结果回填失败：{self._update_error_detail(err)}")
        try:
            self._self_update_notify_auto_install(record, success=success, version=version)
        except Exception as err:
            logger.warning(f"Signal 自更新结果通知失败：{self._update_error_detail(err)}")
        record.update(status="done" if success else "failed", message=message, version=version,
                      finished_at=time.time(), updated_at=time.time())
        self._store_self_update_record(record)

    def _self_update_notify_auto_install(self, record: Dict[str, Any], *, success: bool, version: str) -> bool:
        """自动模式的自更新在重启后补发安装结果；手动点击由原消息回填承接。

        融合通知模式下结果由卡片事件承接，这里只补普通通知渠道。
        """
        if str(record.get("source") or "") != "auto" or getattr(self, "_fusion_notify_enabled", False):
            return False
        if not self._task_outcome_notification_enabled(self._plugin_auto_install_scheduled_notify):
            return False
        target = dict(record.get("target") or {})
        item = {**target, "name": str(target.get("name") or record.get("plugin_id") or "Signal")}
        if success:
            item["new"] = str(version or target.get("new") or "")
            data = {"auto_install": True, "updatable": [], "updated": [item], "failed": [], "skipped": []}
        else:
            item["msg"] = "更新未完成"
            data = {"auto_install": True, "updatable": [], "updated": [], "failed": [item], "skipped": []}
        # 纯失败与普通自动安装走同一冷却键：同一目标、同一原因 24 小时只提醒一次。
        failure_fingerprint = "" if success else self._plugin_install_failure_fingerprint(data)
        self._notify_fusion_task_outcome(
            mtype=self._notification_type(self._plugin_auto_install_notify_type),
            title="插件自动安装" if success else "插件自动安装异常",
            text=self._format_plugin_update_text(data, title="📦 插件自动安装"),
            outcome=self._plugin_update_outcome(data),
            success=success,
            component="plugin_update_reminder",
            task_key="plugin_auto_install",
            task_group="更新管理",
            notification_status="changed" if success else "error",
            notification_target="plugin_auto_install",
            notification_cooldown=not success,
            notification_fingerprint=failure_fingerprint,
        )
        return True

    def _self_update_report_fusion(self, record: Dict[str, Any], *, success: bool, version: str,
                                   message: str, candidate: Optional[Dict[str, Any]]) -> bool:
        from ..domain.update_jobs import set_update_job

        state_getter = getattr(self, "_tg_console_state", None)
        saver = getattr(self, "_save_tg_console_state", None)
        if not callable(state_getter) or not callable(saver) or not getattr(self, "_fusion_notify_enabled", False):
            return False
        plugin_id = str(record.get("plugin_id") or "")
        with self._tg_console_card_lock:
            state = state_getter()
            if not isinstance(state, dict) or not state.get("message_id"):
                return False
            entry = (state.get("fusion_update_actions") or {}).get("plugin_update") or {}
            plugins = [item for item in (entry.get("payload") or {}).get("plugins") or []
                       if isinstance(item, dict) and str(item.get("id") or "") != plugin_id]
            if candidate:
                plugins.append(candidate)
            capture = getattr(self, "_tg_console_capture_fusion_update_action", None)
            if callable(capture):
                capture({"kind": "plugin_update", "payload": {"plugins": plugins}}, text=message, state=state)
            for action in (state.get("pending_actions") or {}).values():
                if (action.get("kind") == "plugin_update"
                        and str((action.get("payload") or {}).get("id") or "") == plugin_id):
                    action["done"] = True
            state["update_jobs"] = set_update_job(state.get("update_jobs"), "plugin_update", {
                "phase": "success" if success else "available" if candidate else "failed",
                "message": message, "error": "", "updated_at": time.time(),
                "items": [candidate] if candidate else [],
            })
            updated_job = dict((state.get("update_jobs") or {}).get("plugin_update") or {})
            feed_set = getattr(self, "_fusion_action_feed_set", None)
            if callable(feed_set):
                feed_set(state, f"self-update:{plugin_id}", "plugin_update",
                         f"更新 {record.get('target', {}).get('name') or plugin_id}",
                         "success" if success else "error", message)
            saver(state)
        resolution = getattr(self, "_resolve_fusion_telegram_config", None)
        token = chat_id = ""
        if callable(resolution):
            try:
                token, chat_id, _source = resolution()
            except Exception:
                token = chat_id = ""
        upsert = getattr(self, "_tg_console_upsert_card", None)
        if token and chat_id:
            # 走统一更新中心 hook，让结果行与普通更新共用同一套同步/到期重绘。
            hook = getattr(self, "_update_center_job_changed", None)
            if callable(hook):
                hook("plugin_update", updated_job, state)
            elif callable(upsert):
                upsert(token, chat_id, state, generation=getattr(self, "_runtime_generation", 0))
                center_schedule = getattr(self, "_schedule_update_center_expiry", None)
                expires_at = float(updated_job.get("expires_at") or 0)
                if expires_at > 0 and callable(center_schedule):
                    center_schedule("plugin_update", expires_at, token, chat_id)
            status_schedule = getattr(self, "_schedule_fusion_status_expiry", None)
            if callable(status_schedule):
                status_schedule(
                    f"self-update:{plugin_id}", token, chat_id,
                    getattr(self, "_runtime_generation", 0),
                    delay_seconds=None if success else getattr(self, "FUSION_ERROR_STATUS_EXPIRY_DELAY", 600),
                )
        return True

    def _self_update_report_notice(self, record: Dict[str, Any], *, success: bool, version: str,
                                   message: str, candidate: Optional[Dict[str, Any]]) -> bool:
        loader = getattr(self, "_notice_load", None)
        saver = getattr(self, "_notice_save", None)
        if not callable(loader) or not callable(saver):
            return False
        plugin_id = str(record.get("plugin_id") or "")
        changed = []
        with self._notice_lock:
            state = loader()
            for nonce, item in state["records"].items():
                selected = ((item.get("selected") or {}).get("id") if isinstance(item.get("selected"), dict) else "")
                if str(selected or "") != plugin_id or str(item.get("status") or "") not in {"running", "uncertain"}:
                    continue
                plugins = []
                for entry in item.get("payload", {}).get("plugins", []):
                    plugins.append({**entry, "completed": True} if entry.get("id") == plugin_id else entry)
                if candidate:
                    plugins.append(candidate)
                remaining = any(not entry.get("completed") and not entry.get("blocked") for entry in plugins)
                item["payload"]["plugins"] = plugins
                item.update(status="done" if success else ("ready" if remaining else "failed"),
                            text=message, detail=message)
                item.pop("selected", None)
                changed.append(nonce)
            if changed:
                saver(state)
        publisher = getattr(self, "_notice_publish", None)
        for nonce in changed:
            if callable(publisher):
                publisher(nonce)
        return bool(changed)

    def _build_fusion_update_status(self) -> Dict[str, Any]:
        """A confirmed host release remains actionable if a later check fails.

        The button opens the host confirmation flow, which checks again. Never
        infer a frontend release from the host's backend version.
        """
        from ..infrastructure import notice_transport

        try:
            snapshot = notice_transport.moviepilot_update_status()
        except Exception:
            snapshot = {}
        local = self._get_local_versions()
        checks = []
        for label, current_key, target_key in (("后端", "backend_version", "version"),
                                                ("前端", "frontend_version", "frontend_version")):
            current = str(local.get(current_key) or "")
            target = str(snapshot.get(target_key) or "")
            if (label in self._mp_update_types and re.fullmatch(r"v3\.\d+\.\d+", current)
                    and re.fullmatch(r"v3\.\d+\.\d+", target)
                    and self._version_nums(target) > self._version_nums(current)):
                checks.append({"type": label, "local_version": current, "latest_version": target,
                               "has_update": True, "error": "", "source": "moviepilot"})
        # 同上：宿主整体升级以后端为准；只有前端超前发布时不构成可执行更新。
        backend_checks = [item for item in checks if item.get("type") == "后端"]
        if backend_checks:
            checks = backend_checks
        elif "后端" in self._mp_update_types:
            checks = []
        if not checks:
            return self._build_update_status()
        warning = "本次检查失败；保留宿主上次发现的新版，点击更新后重新确认" if snapshot.get("error") else ""
        return {"moviepilot": {**local, "checks": checks, "has_update": True, "check_warning": warning}}

    def _refresh_fusion_moviepilot_update(self, state: Dict[str, Any]) -> None:
        """Full card refresh checks availability only; it never dispatches an upgrade."""
        if not getattr(self, "_mp_update_enabled", False):
            state.setdefault("fusion_update_actions", {}).pop("mp_update", None)
            return
        if _moviepilot_install_guard(self):
            # 安装重启期间只读刷新会把 installing 覆盖成 available，毁掉重启后的版本核对。
            return
        checks = []
        success = False
        try:
            data = self._build_fusion_update_status()
            text = self._format_update_status_text(data)
            mp = data.get("moviepilot") or {}
            raw = mp.get("checks") or []
            success = bool(raw) and not mp.get("version_error") and not mp.get("check_warning") and not any(item.get("error") for item in raw)
            checks = [dict(item) for item in raw if item.get("has_update") and not item.get("error")]
            UpdateGovernanceMixin._publish_mp_update_job(self, data, state=state, persist=False)
        except Exception as err:
            text = f"系统更新检查失败：{self._update_error_detail(err)}"
            UpdateGovernanceMixin._set_update_center_job(self, "mp_update",
                {"phase": "failed", "message": text, "error": text}, state=state, persist=False)
        self._save_task_result("更新状态预览", success, 0 if success else 1, text)
        # Mutate the card being refreshed. A separate persisted snapshot would be
        # overwritten when the caller saves its completed card after collection.
        self._tg_console_capture_fusion_update_action(
            {"kind": "mp_update", "payload": {"checks": checks}}, title="系统更新", text=text, state=state)

    def run_update_preview(self) -> bool:
        ok, _ = self._guard_task("系统更新检查", "mp_update")
        if not ok:
            return False
        if _moviepilot_install_guard(self):
            logger.info("Signal 系统更新正在安装，本次预览跳过，避免覆盖重启后的版本核对。")
            return True
        data = self._build_update_status()
        text = self._format_update_status_text(data)
        mp = data.get("moviepilot") or {}
        checks = mp.get("checks") or []
        success = bool(checks) and not mp.get("version_error") and not any(item.get("error") for item in checks)
        manual_checks = [dict(item) for item in checks
                         if isinstance(item, dict) and item.get("has_update") and not item.get("error")]
        _capture_fusion_update_action_if_possible(self, "mp_update", {"checks": manual_checks},
                                                       title="系统更新", text=text)
        UpdateGovernanceMixin._publish_mp_update_job(self, data, persist=True)
        self._save_task_result("更新状态预览", success, 0 if success else 1, text)
        return success

    def run_mp_update_scheduled(self) -> bool:
        return self.run_mp_update_check(scheduled=True)

    def run_mp_update_check(self, scheduled: bool = False, result_name: str = "系统更新检查", notify: bool = False) -> bool:
        ok, _ = self._guard_task("系统更新检查", "mp_update")
        if not ok:
            return False
        if _moviepilot_install_guard(self):
            logger.info("Signal 系统更新正在安装，本次检查跳过，避免覆盖重启后的版本核对。")
            return True
        UpdateGovernanceMixin._set_update_center_job(self, "mp_update", {
            "phase": "checking", "message": "正在检查 MoviePilot 更新…", "error": "",
        }, persist=True)
        try:
            data = self._build_update_status()
        except Exception as err:
            if not (notify or (scheduled and not getattr(self, "_fusion_notify_enabled", False))):
                raise
            text = f"系统更新检查失败：{err}"
            UpdateGovernanceMixin._set_update_center_job(self, "mp_update",
                {"phase": "failed", "message": text, "error": text}, persist=True)
            if self._task_outcome_notification_enabled(self._mp_update_scheduled_notify):
                from ..domain.rich_notification import build_mp_update_rich
                self._notify_fusion_task_outcome(
                    mtype=self._notification_type(self._mp_update_notify_type),
                    title="系统更新异常",
                    text=text,
                    outcome=f"系统更新检查失败：{str(err)[:120]}",
                    success=False,
                    component="mp_update",
                    task_key="mp_update",
                    task_group="更新管理",
                    affected_owner="moviepilot",
                    notification_status="error",
                    notification_target="moviepilot",
                    notification_fingerprint=self._notification_error_fingerprint(err),
                    notification_cooldown=True,
                    notification_manual=notify,
                    rich_spec=build_mp_update_rich(title="系统更新异常", text=text, success=False, error=err),
                )
            self._save_task_result(result_name, False, -1, text)
            logger.error(f"Signal 系统更新检查失败：{telegram_secrets.telegram_safe_error(err)}")
            return False
        text = self._format_update_status_text(data)
        mp = data.get("moviepilot") or {}
        checks = mp.get("checks") or []
        errors = [f"{item.get('type') or '未知'}：{item.get('error')}" for item in checks if item.get("error")]
        if mp.get("version_error"):
            errors.append(f"本地版本：{mp.get('version_error')}")
        if not errors and mp.get("has_update"):
            self._dispatch_moviepilot_upgrade(data)
            if mp.get("upgrade_auto_install"):
                UpdateGovernanceMixin._schedule_moviepilot_auto_install(
                    self, str(mp.get("upgrade_target_version") or ""))
            text = self._format_update_status_text(data)
        UpdateGovernanceMixin._publish_mp_update_job(
            self, data, persist=True, explicit_error=errors[0] if errors else "")
        execution_failed = bool(mp.get("has_update") and not mp.get("upgrade_dispatched")
                                and not mp.get("upgrade_manual_required") and not mp.get("upgrade_auto_install"))
        success = bool(checks) and not errors and not execution_failed
        # 自动更新没启动时不能报成功：用户以为全自动在跑，实际还在等他点。
        auto_error = str(mp.get("upgrade_auto_error") or "").strip()
        notify_success = bool(success) and not auto_error
        title = "系统更新" if notify_success else "系统更新异常"
        if (scheduled or notify) and self._task_outcome_notification_enabled(self._mp_update_scheduled_notify):
            outcome = (errors[0][:120] if errors else
                       (f"自动更新未启动：{auto_error}" if auto_error else
                        self._moviepilot_update_outcome(data, success)))
            notification_status = "error" if not notify_success else ("changed" if mp.get("has_update") else "noop")
            error_payload = {
                "checks": sorted([
                    {
                        "type": str(item.get("type") or ""),
                        "latest_version": str(item.get("latest_version") or ""),
                        "error": self._normalize_notification_error_summary(item.get("error")),
                    }
                    for item in checks if item.get("error")
                ], key=lambda item: (item["type"], item["latest_version"], item["error"])),
                "version_error": self._normalize_notification_error_summary(mp.get("version_error")),
                "upgrade_error": self._normalize_notification_error_summary(mp.get("upgrade_error") or mp.get("restart_error")),
                "auto_error": self._normalize_notification_error_summary(mp.get("upgrade_auto_error")),
            }
            from ..domain.rich_notification import build_mp_update_rich
            from ..infrastructure import notice_transport
            self._notify_fusion_task_outcome(
                mtype=self._notification_type(self._mp_update_notify_type),
                title=title,
                text=text,
                outcome=outcome,
                success=notify_success,
                component="mp_update",
                task_key="mp_update",
                task_group="更新管理",
                affected_owner="moviepilot",
                notification_status=notification_status,
                notification_target="moviepilot",
                notification_fingerprint=(
                    self._notification_outcome_fingerprint(error_payload)
                    if notification_status == "error" else ""
                ),
                notification_cooldown=notification_status == "error",
                notification_manual=notify,
                notice_action=({"kind": "mp_update", "payload": {"checks": checks}}
                               if success and mp.get("upgrade_manual_required") else None),
                rich_spec=build_mp_update_rich(
                    data,
                    title=title,
                    text=text,
                    success=notify_success,
                    error=errors[0] if errors else (auto_error or None),
                    host_url=notice_transport.moviepilot_url(),
                ),
            )
        manual_checks = [dict(item) for item in checks
                         if isinstance(item, dict) and item.get("has_update") and not item.get("error")]
        _capture_fusion_update_action_if_possible(self, "mp_update", {"checks": manual_checks},
                                                       title=title, text=text)
        self._save_task_result(result_name, notify_success, 0 if notify_success else 1, text)
        return success

    def run_mp_update_apply(self, notify: bool = False) -> bool:
        return self.run_mp_update_check(scheduled=False, result_name="主程序更新执行", notify=notify)

    def run_market_update_scheduled(self) -> bool:
        return self.run_market_update(scheduled=True)

    def run_market_update(self, scheduled: bool = False, notify: bool = False) -> bool:
        ok, _ = self._guard_task("插件库同步", "market_update")
        if not ok:
            return False
        UpdateGovernanceMixin._set_update_center_job(self, "market_update", {
            "phase": "syncing", "message": "正在同步插件库…", "error": "",
        }, persist=True)
        try:
            market_mode = str(getattr(self, "_market_update_execution_mode", "manual") or "manual").lower()
            manual_notice = bool(scheduled) and market_mode != "auto"
            data = self._build_market_update_status(apply=not manual_notice)
            self._last_market_update_result = dict(data)
            text = self._format_market_update_text(data)
            success = bool(data.get("success"))
            if (scheduled or notify) and self._task_outcome_notification_enabled(self._market_update_scheduled_notify):
                from ..domain.rich_notification import build_market_update_rich
                changed = bool(data.get("new_markets") or data.get("settings_written") or data.get("env_written"))
                notification_status = "error" if not success else ("changed" if changed else "noop")
                market_title = "插件库同步" if success else "插件库同步异常"
                self._notify_fusion_task_outcome(
                    mtype=self._notification_type(self._market_update_notify_type),
                    title=market_title,
                    text=text,
                    outcome=self._market_update_outcome(data),
                    success=success,
                    component="market_update",
                    task_key="market_sync",
                    task_group="更新管理",
                    notification_status=notification_status,
                    notification_target="market_sync",
                    notification_cooldown=notification_status == "error",
                    notification_manual=notify,
                    notice_action=(dict(kind="market_update",
                                        payload={"markets": [str(item) for item in (data.get("new_markets") or [])]},
                                        detail=text) if manual_notice and success else None),
                    rich_spec=build_market_update_rich(data, title=market_title, text=text),
                )
            markets = [str(item) for item in (data.get("new_markets") or [])] if success else []
            _capture_fusion_update_action_if_possible(self, "market_update", {"markets": markets},
                                                           title="插件库同步", text=text)
            UpdateGovernanceMixin._publish_market_update_job(self, data, persist=True)
            self._save_task_result("插件库同步", bool(data.get("success")), 0 if data.get("success") else 1, text)
            return bool(data.get("success"))
        except Exception as err:
            self._last_market_update_result = {
                "success": False,
                "error": str(err),
                "settings_written": False,
                "env_written": False,
            }
            UpdateGovernanceMixin._set_update_center_job(self, "market_update", {
                "phase": "failed", "message": f"插件库同步失败：{str(err)[:160]}", "error": str(err),
            }, persist=True)
            self._save_task_result("插件库同步", False, -1, str(err))
            if (scheduled or notify) and self._task_outcome_notification_enabled(self._market_update_scheduled_notify):
                from ..domain.rich_notification import build_market_update_rich
                self._notify_fusion_task_outcome(
                    mtype=self._notification_type(self._market_update_notify_type),
                    title="插件库同步异常",
                    text=str(err),
                    outcome=f"插件库同步失败：{str(err)[:120]}",
                    success=False,
                    component="market_update",
                    task_key="market_sync",
                    task_group="更新管理",
                    notification_status="error",
                    notification_target="market_sync",
                    notification_fingerprint=self._notification_error_fingerprint(err),
                    notification_cooldown=True,
                    notification_manual=notify,
                    rich_spec=build_market_update_rich(title="插件库同步异常", text=str(err), error=err),
                )
            logger.error(f"Signal 插件库同步失败：{telegram_secrets.telegram_safe_error(err)}")
            return False

    @staticmethod
    def _format_plugin_update_text(data: Dict[str, Any], title: str = "🔔 插件更新") -> str:
        lines = [title]
        if data.get("error"):
            if data.get("error_code") == "market_unconfigured":
                return "\n".join(lines + ["⦁ 尚未配置插件市场", "⦁ 请先执行插件库同步或配置 PLUGIN_MARKET"])
            return "\n".join(lines + [f"⦁ 检查失败：{data['error']}"])
        if data.get("check_failed") and not data.get("updatable") and not data.get("updated"):
            return "\n".join(lines + ["⦁ 插件更新检查暂未完成"])
        updatable = data.get("updatable") or []
        updated = data.get("updated") or []
        failed = data.get("failed") or []
        skipped = data.get("skipped") or []
        if data.get("auto_install"):
            lines.append(f"⦁ 自动安装：成功 {len(updated)} 个｜失败 {len(failed)} 个｜跳过 {len(skipped)} 个")
            for item in updated[:8]:
                extra = f"｜{item['history']}" if item.get("history") else ""
                lines.append(f"  ✓ {item['name']}：v{item['old']} → v{item['new']}{extra}")
            for item in failed:
                lines.append(f"  ✗ {item['name']}：{item.get('msg')}")
            for item in skipped[:5]:
                lines.append(f"  – {item['name']}：跳过（{item.get('reason')}）")
        else:
            lines.append(f"⦁ 发现可更新插件：{len(updatable)} 个")
            for item in updatable[:10]:
                lines.append(f"  - {item['name']}：v{item['old']} → v{item['new']}")
            if not updatable:
                lines.append("⦁ 当前没有可更新插件")
        return "\n".join(lines)

    @staticmethod
    def _plugin_update_outcome(data: Dict[str, Any]) -> str:
        if data.get("error"):
            if data.get("error_code") == "market_unconfigured":
                return "插件市场尚未配置"
            return f"插件更新检查失败：{str(data['error'])[:120]}"
        if data.get("auto_install"):
            return f"自动安装完成：成功 {len(data.get('updated') or [])} 个，失败 {len(data.get('failed') or [])} 个"
        return f"发现 {len(data.get('updatable') or [])} 个可更新插件"

    def _plugin_install_failure_fingerprint(self, data: Dict[str, Any]) -> str:
        """同一插件、目标版本与失败原因的自动安装失败共用一个冷却指纹。

        宿主拒绝安装（例如要求更高的 MoviePilot 版本）每轮都会重试；只有
        失败集合变化、出现真实安装结果或超过冷却窗口时才再次提醒。
        """
        failed = [item for item in (data.get("failed") or []) if isinstance(item, dict)]
        if not failed:
            return self._notification_error_fingerprint(data.get("error") or "插件自动安装未完成")
        entries = sorted(
            ({
                "id": str(item.get("id") or item.get("name") or ""),
                "target_version": str(item.get("new") or item.get("version") or ""),
                "message": self._normalize_notification_error_summary(item.get("msg")),
            } for item in failed),
            key=lambda item: (item["id"], item["target_version"], item["message"]),
        )
        return self._notification_outcome_fingerprint({"failed": entries})

    def _publish_plugin_update_job(self, data: Dict[str, Any], *, state: Optional[Dict[str, Any]] = None,
                                   persist: bool = True) -> Dict[str, Any]:
        """自动模式下只发布执行结果，绝不留出可手动点击的插件候选。"""
        auto = bool(data.get("auto_install"))
        error_code = str(data.get("error_code") or "")
        updated = list(data.get("updated") or [])
        failed = list(data.get("failed") or [])
        updatable = list(data.get("updatable") or [])
        # 候选里混着排除、名单外、运行中跳过与失败后重核的条目；自动模式下
        # 它们都不是给用户点的手动入口，卡片只呈现本轮自动执行的结果。
        items = [] if auto else updatable
        if error_code == "market_unconfigured":
            phase, message = "unconfigured", "尚未配置插件市场"
        elif data.get("error"):
            phase, message = "failed", ("插件更新未完成，稍后自动重试" if auto else str(data.get("error") or "插件更新检查失败"))
        elif data.get("check_failed"):
            if auto:
                phase, message = ("partial" if updated else "failed"), "插件更新未完成，稍后自动重试"
            else:
                phase, message = ("partial" if updatable else "failed"), "插件更新检查暂未完成"
        elif failed:
            phase, message = ("partial" if updated else "failed"), (
                "插件更新未完成，稍后自动重试" if auto else f"{len(failed)} 个插件更新失败")
        elif updatable:
            if auto:
                # 全部是排除/名单外/运行中跳过的候选：本轮没有需要用户处理的事。
                phase, message = "up_to_date", "插件更新检查完成"
            else:
                phase, message = "available", f"发现 {len(updatable)} 个可更新插件"
        elif updated:
            phase, message = "success", f"已更新 {len(updated)} 个插件"
        else:
            phase, message = "up_to_date", "当前无可更新项"
        return UpdateGovernanceMixin._set_update_center_job(self, "plugin_update", {
            "phase": phase, "message": message,
            "error": "" if auto else str(data.get("error") or ""),
            "items": items, "updated_at": datetime.now().timestamp(),
        }, state=state, persist=persist)

    def _publish_market_update_job(self, data: Dict[str, Any], *, state: Optional[Dict[str, Any]] = None,
                                   persist: bool = True) -> Dict[str, Any]:
        if data.get("error"):
            phase, message = "failed", str(data.get("error") or "插件库同步失败")
        elif data.get("new_markets") or data.get("has_update"):
            phase, message = ("syncing" if not data.get("dry_run", True) else "available"), "发现插件库更新"
        else:
            phase, message = "up_to_date", "插件库已是最新"
        return UpdateGovernanceMixin._set_update_center_job(self, "market_update", {
            "phase": phase, "message": message, "error": str(data.get("error") or ""),
            "items": list(data.get("new_markets") or []), "updated_at": datetime.now().timestamp(),
        }, state=state, persist=persist)

    def _publish_mp_update_job(self, data: Dict[str, Any], *, state: Optional[Dict[str, Any]] = None,
                               persist: bool = True, explicit_error: str = "") -> Dict[str, Any]:
        mp = data.get("moviepilot") if isinstance(data, dict) else {}
        mp = mp if isinstance(mp, dict) else {}
        checks = [item for item in (mp.get("checks") or []) if isinstance(item, dict)]
        errors = [str(item.get("error") or "") for item in checks if item.get("error")]
        if mp.get("version_error"):
            errors.append(str(mp.get("version_error")))
        if mp.get("upgrade_error") or mp.get("restart_error"):
            errors.append(str(mp.get("upgrade_error") or mp.get("restart_error")))
        if explicit_error:
            errors.append(str(explicit_error))
        # 宿主整体升级以后端为准：_build_* 已经算好 has_update，不能再用 any(checks)
        # 把「前端先行发布」重新算成一次可执行更新。
        if "has_update" in mp:
            has_update = bool(mp.get("has_update"))
        else:
            backend_checks = [item for item in checks if item.get("type") == "后端"]
            has_update = any(item.get("has_update") for item in (backend_checks or checks))
        # 后端与前端各自发版，版本号可能不同步；把「哪个组件有更新」一起记下来，
        # 卡片上必须写清楚，否则用户看到前端版本会以为在说自己。
        changed_check = next((item for item in checks if item.get("has_update")), {})
        target = str(changed_check.get("latest_version") or changed_check.get("latest") or "")
        target_component = str(changed_check.get("type") or "")
        backend = str(mp.get("backend_version") or "")
        frontend = str(mp.get("frontend_version") or "")
        version_mismatch = bool(backend and frontend and self._version_nums(backend) != self._version_nums(frontend))
        mismatch_message = f"MoviePilot 前后端版本不一致：后端 {backend}，前端 {frontend}"
        auto_error = str(mp.get("upgrade_auto_error") or "").strip()
        auto_suffix = f"；自动更新未启动：{auto_error}" if auto_error else ""
        auto_download = bool(mp.get("upgrade_auto_install")) and not auto_error
        if errors:
            phase, message, error = "failed", errors[0], errors[0]
        elif auto_download and str(mp.get("upgrade_host_state") or "") == "installing":
            # 宿主已经在安装（例如用户在宿主侧点了安装）：必须保住 installing，
            # 否则重启后的版本核对不会执行，一次成功的更新会被超时器误判成失败。
            phase, message, error = "installing", "正在安装 MoviePilot…", ""
        elif auto_download:
            phase, message, error = "downloading", "已自动开始下载更新包", ""
        elif version_mismatch and has_update:
            phase, message, error = "available", f"发现 MoviePilot 更新{auto_suffix}；{mismatch_message}", ""
        elif has_update:
            phase, message, error = "available", f"发现 MoviePilot 更新{auto_suffix}", ""
        elif version_mismatch:
            phase, message, error = "partial", mismatch_message, mismatch_message
        else:
            phase, message, error = "up_to_date", "MoviePilot 已是最新版", ""
        return UpdateGovernanceMixin._set_update_center_job(self, "mp_update", {
            "phase": phase, "message": message, "error": error,
            "target_version": str(mp.get("upgrade_target_version") or target),
            "target_component": target_component,
            # 发布本次检查的动作能力，不能继承上次只读/下载中状态的 steps。
            "steps": ["download", "status", "check"] if phase == "available" else ["status", "check"],
            "backend_version": backend,
            "frontend_version": frontend,
            "items": checks, "updated_at": datetime.now().timestamp(),
        }, state=state, persist=persist)

    def _schedule_update_center_recovery(self) -> None:
        """Verify an interrupted MoviePilot install after startup."""
        state = self.get_data("tg_console_state") or {}
        job = ((state.get("update_jobs") or {}).get("mp_update") or {}) if isinstance(state, dict) else {}
        if str(job.get("phase") or "") != "installing":
            return
        generation = getattr(self, "_runtime_generation", 0)
        target = str(job.get("target_version") or "")

        def verify() -> None:
            if self._should_cancel(generation):
                return
            local = self._get_local_versions()
            backend = str(local.get("backend_version") or "")
            frontend = str(local.get("frontend_version") or "")
            target_nums = self._version_nums(target)
            backend_ok = bool(target_nums and self._version_nums(backend) == target_nums)
            frontend_ok = bool(target_nums and self._version_nums(frontend) == target_nums)
            if backend_ok and frontend_ok:
                phase, message = "success", "MoviePilot 更新完成"
            elif backend_ok or frontend_ok:
                phase = "partial"
                message = f"MoviePilot 部分更新完成：后端 {backend or '未知'}，前端 {frontend or '未知'}"
            else:
                phase, message = "failed", f"MoviePilot 更新未生效：后端 {backend or '未知'}，前端 {frontend or '未知'}"
            UpdateGovernanceMixin._set_update_center_job(self, "mp_update", {
                "phase": phase, "message": message, "error": "" if phase == "success" else message,
                "backend_version": backend, "frontend_version": frontend, "target_version": target,
            }, persist=True)

        try:
            timer = self._track_runtime_timer(threading.Timer(5.0, verify))
            timer.daemon = True
            timer.name = "Signal-update-center-recovery"
            timer.start()
        except Exception as err:
            logger.warning(f"Signal 更新恢复校验定时器未能启动：{err}")

    def run_plugin_update_reminder_scheduled(self) -> bool:
        return self.run_plugin_update_reminder(scheduled=True)

    def run_plugin_update_reminder(self, scheduled: bool = False, notify: bool = False) -> bool:
        ok, _ = self._guard_task("插件更新", "plugin_update_reminder")
        if not ok:
            return False
        UpdateGovernanceMixin._set_update_center_job(self, "plugin_update", {
            "phase": "checking", "message": "正在检查插件更新…", "error": "",
        }, persist=True)
        auto_install_enabled = bool(getattr(self, "_plugin_auto_install_enabled", False))
        try:
            data = self._auto_update_installed_plugins(
                apply=auto_install_enabled,
                progress=lambda patch: UpdateGovernanceMixin._set_update_center_job(
                    self, "plugin_update", patch, persist=True),
            )
        except Exception as err:
            if not (notify or (scheduled and not getattr(self, "_fusion_notify_enabled", False))):
                raise
            data = {
                "auto_install": auto_install_enabled,
                "updatable": [],
                "updated": [],
                "failed": [],
                "skipped": [],
                "error": str(err),
            }
            logger.error(f"Signal 插件更新检查失败：{telegram_secrets.telegram_safe_error(err)}")
        data["auto_install"] = auto_install_enabled
        text = self._format_plugin_update_text(data)
        unconfigured = data.get("error_code") == "market_unconfigured"
        success = not bool(data.get("error") or data.get("failed")) or unconfigured
        check_success = not bool(data.get("error") or data.get("check_failed")) or unconfigured
        updatable = list(data.get("updatable") or [])
        install_attempted = bool(data.get("updated") or data.get("failed"))
        notify_check = self._task_outcome_notification_enabled(self._plugin_update_reminder_scheduled_notify)
        notify_install = bool(
            data.get("auto_install")
            and install_attempted
            and self._task_outcome_notification_enabled(self._plugin_auto_install_scheduled_notify)
        )
        if (scheduled or notify) and notify_check:
            check_data = {**data, "auto_install": False}
            check_status = "error" if not check_success else ("changed" if updatable else "noop")
            check_fingerprint = ""
            if check_status == "error":
                check_fingerprint = self._notification_error_fingerprint(check_data.get("error"))
            elif check_status == "changed":
                check_fingerprint = self._notification_outcome_fingerprint({
                    "plugins": sorted([
                        {
                            "id": str(item.get("id") or item.get("name") or ""),
                            "target_version": str(item.get("new") or item.get("version") or ""),
                        }
                        for item in updatable
                    ], key=lambda item: (item["id"], item["target_version"])),
                })
            from ..domain.rich_notification import build_plugin_update_rich
            check_title = "插件更新检查" if check_success else "插件更新检查异常"
            check_text = self._format_plugin_update_text(check_data, title="🔔 插件更新检查")
            self._notify_fusion_task_outcome(
                mtype=self._notification_type(self._plugin_update_reminder_notify_type),
                title=check_title,
                text=check_text,
                outcome=self._plugin_update_outcome(check_data),
                success=check_success,
                component="plugin_update_reminder",
                task_key="plugin_update_reminder",
                task_group="更新管理",
                notification_status=check_status,
                notification_target="available_updates",
                notification_fingerprint=check_fingerprint,
                notification_cooldown=check_status in {"changed", "error"},
                notification_manual=notify,
                notice_action=(
                    {"kind": "plugin_update", "payload": {"plugins": updatable},
                     "detail": self._format_plugin_update_text(check_data) + "\n\n" + "\n\n".join(
                         f"{item.get('name') or item.get('id')}：{item.get('history') or '未提供更新说明'}"
                         + (f"\n{item['blocked']}" if item.get('blocked') else "") for item in updatable)}
                    if check_success and updatable and not auto_install_enabled else None
                ),
                rich_spec=build_plugin_update_rich(
                    check_data,
                    title=check_title,
                    text=check_text,
                    auto_install=False,
                    success=check_success,
                ),
            )
        if (scheduled or notify) and notify_install:
            from ..domain.rich_notification import build_plugin_update_rich
            install_success = not bool(data.get("error") or data.get("failed"))
            # 本轮没有任何成功安装时，同一失败（同插件、同目标版本、同原因）
            # 按 24 小时冷却只提醒一次；有成功结果或失败内容变化时照常通知。
            install_failed_only = not install_success and not data.get("updated")
            install_title = "插件自动安装" if install_success else "插件自动安装异常"
            install_text = self._format_plugin_update_text(data, title="📦 插件自动安装")
            self._notify_fusion_task_outcome(
                mtype=self._notification_type(self._plugin_auto_install_notify_type),
                title=install_title,
                text=install_text,
                outcome=self._plugin_update_outcome(data),
                success=install_success,
                component="plugin_update_reminder",
                task_key="plugin_auto_install",
                task_group="更新管理",
                notification_status="changed" if install_success else "error",
                notification_target="plugin_auto_install",
                notification_cooldown=install_failed_only,
                notification_fingerprint=(
                    self._plugin_install_failure_fingerprint(data) if install_failed_only else ""),
                notification_manual=notify,
                rich_spec=build_plugin_update_rich(
                    data,
                    title=install_title,
                    text=install_text,
                    auto_install=True,
                    success=install_success,
                ),
            )
        plugins = updatable if (check_success and updatable and not auto_install_enabled) else []
        _capture_fusion_update_action_if_possible(self, "plugin_update", {"plugins": plugins},
                                                       title="插件更新检查", text=text)
        UpdateGovernanceMixin._publish_plugin_update_job(self, data, persist=True)
        self._save_task_result("插件更新", success, 0 if success else 1, text)
        return success

    def run_plugin_auto_install_scheduled(self) -> bool:
        return self.run_plugin_auto_install(scheduled=True)

    def run_plugin_auto_install(self, scheduled: bool = False, notify: bool = False) -> bool:
        # Compatibility command/API: installation is now part of one plugin
        # update check and must not create a second execution path.
        return self.run_plugin_update_reminder(scheduled=scheduled, notify=notify)

    def _api_run_task(self, name: str, runner, component: Optional[str] = None, **runner_kwargs: Any) -> Dict[str, Any]:
        ok, msg = self._can_run_task(name, component)
        if not ok:
            self._save_task_result(name, False, 2, msg)
            return {"code": 1, "msg": msg, "data": self._skipped_data(msg)}
        try:
            success = bool(runner(**runner_kwargs))
            return {"code": 0 if success else 1, "msg": f"{name}执行{'成功' if success else '失败'}，详情请查看插件日志。"}
        except Exception as err:
            try:
                self._save_task_result(name, False, -1, str(err))
            except Exception:
                pass
            logger.error(f"Signal {name}执行异常：{telegram_secrets.telegram_safe_error(err)}")
            return {"code": 1, "msg": f"{name}执行失败：{err}"}

    def _run_named_task(self, name: str, cmd: List[str], expect: str = "") -> bool:
        result = self._run_command_capture(cmd, timeout=600)
        output = result["output"]
        ok = result["returncode"] == 0 and (not expect or expect in output)
        self._save_task_result(name, ok, result["returncode"], output)
        return ok

    @staticmethod
    def _run_command_capture(cmd: List[str], timeout: int = 600) -> Dict[str, Any]:
        try:
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            result = subprocess.run(cmd, cwd="/config", env=env, capture_output=True, text=True, timeout=timeout, check=False)
            output = "\n".join([result.stdout or "", result.stderr or ""]).strip()
            return {"returncode": result.returncode, "output": output[-4000:]}
        except Exception as err:
            return {"returncode": -1, "output": str(err)}

    def _capture_fusion_update_action_if_possible(self, kind: str, payload: Dict[str, Any], *,
                                                  title: str = "", text: str = "") -> None:
        """Best-effort: persist inline update candidates even when no notice is sent.

        The fusion card and the persisted task output must stay consistent: a
        successful update check that produced a real candidate should offer the
        button immediately, while an empty payload removes the stale candidate.
        """
        capture = getattr(self, "_tg_console_capture_fusion_update_action", None)
        if not callable(capture):
            return
        try:
            capture({"kind": kind, "payload": dict(payload or {})}, title=title, text=text)
        except Exception as err:
            logger.debug(f"Signal 更新候选写入卡片状态失败：{telegram_secrets.telegram_safe_error(err)}")

    def _save_task_result(self, name: str, success: bool, returncode: int, output: str):
        slug = self._slug(name)
        key = f"last_{slug}"
        result = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "returncode": returncode,
            "success": bool(success),
            "output": telegram_secrets.telegram_safe_error(output or "", limit=2000)[-2000:],
        }
        if slug == "market_update":
            snapshot = self.get_data(key) or {}
            if isinstance(snapshot, dict):
                result = {**snapshot, **result}
        self.save_data(key, result)
