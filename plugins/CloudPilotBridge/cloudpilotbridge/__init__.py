from __future__ import annotations

from datetime import datetime, timedelta
from time import perf_counter
from typing import Any, Dict, Optional

import httpx

from app.core.event import Event, eventmanager
from app.log import logger
from app.plugins import _PluginBase
from app.schemas.types import ChainEventType, EventType, NotificationType


class CloudPilotBridge(_PluginBase):
    plugin_name = "CloudPilot Bridge"
    plugin_desc = "让 MoviePilot 在下载前按 CP 优先、并行双轨或 MP 优先模式协同 CloudPilot。"
    plugin_icon = "https://raw.githubusercontent.com/denghuohhh/CloudPilot/main/icon.png"
    plugin_version = "1.4.2"
    plugin_author = "CloudPilot"
    plugin_order = 15
    auth_level = 1

    _DATA_KEY = "records"
    _active_plugin: Optional["CloudPilotBridge"] = None
    _message_hook_installed = False
    _original_chain_post_message = None

    def init_plugin(self, config: dict = None):
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        self._work_mode = str(config.get("work_mode") or "cp_first")
        if self._work_mode not in ("cp_first", "hybrid", "mp_first"):
            self._work_mode = "cp_first"
        modes = config.get("decision_modes")
        if not isinstance(modes, list):
            modes = ["download"]
            if bool(config.get("notify", True)):
                modes.append("notify")
            modes.append("rewrite_notice")
        self._decision_modes = set(str(item) for item in modes)
        self._cloudpilot_url = str(config.get("cloudpilot_url") or "").rstrip("/")
        self._api_key = str(config.get("api_key") or "")
        self._timeout = int(config.get("timeout") or 30)
        safety_options = config.get("safety_options")
        if not isinstance(safety_options, list):
            safety_options = ["fallback_on_error", "fallback_on_timeout", "cancel_only_on_success"]
        self._fallback_on_error = "fallback_on_error" in safety_options
        self._fallback_on_timeout = "fallback_on_timeout" in safety_options
        self._cancel_only_on_success = "cancel_only_on_success" in safety_options
        self._notify = bool(config.get("notify", True))
        self._record_limit = int(config.get("record_limit") or 80)
        self._test_title = str(config.get("test_title") or "CloudPilotBridge连通测试")
        self._recent: Dict[str, datetime] = {}
        self._suppressed_no_result_titles: Dict[str, dict] = {}
        self._suppressed_followup_titles: Dict[str, dict] = {}
        type(self)._active_plugin = self
        self._install_message_hook()

    def get_state(self) -> bool:
        return bool(self._enabled and self._cloudpilot_url and self._api_key)

    @staticmethod
    def get_command() -> list[dict]:
        return [
            {
                "cmd": "/cp_mode_cp",
                "event": EventType.PluginAction,
                "desc": "CP优先",
                "category": "订阅",
                "data": {"action": "cloudpilot_bridge_set_mode", "mode": "cp_first"},
            },
            {
                "cmd": "/cp_mode_hybrid",
                "event": EventType.PluginAction,
                "desc": "双轨模式",
                "category": "订阅",
                "data": {"action": "cloudpilot_bridge_set_mode", "mode": "hybrid"},
            },
            {
                "cmd": "/cp_mode_mp",
                "event": EventType.PluginAction,
                "desc": "MP优先",
                "category": "订阅",
                "data": {"action": "cloudpilot_bridge_set_mode", "mode": "mp_first"},
            },
        ]

    def get_service(self) -> list[dict]:
        return []

    def get_api(self) -> list[dict]:
        return [
            {
                "path": "/test",
                "endpoint": self.api_test,
                "methods": ["GET", "POST"],
                "auth": "apikey",
                "summary": "测试 CloudPilot Bridge 连通性",
            },
            {
                "path": "/records",
                "endpoint": self.api_records,
                "methods": ["GET"],
                "auth": "apikey",
                "summary": "查看 CloudPilot Bridge 交互记录",
            },
            {
                "path": "/clear",
                "endpoint": self.api_clear_records,
                "methods": ["POST"],
                "auth": "apikey",
                "summary": "清空 CloudPilot Bridge 交互记录",
            },
        ]

    def get_form(self):
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VSwitch",
                        "props": {
                            "model": "enabled",
                            "label": "启用 CloudPilot 下载前桥接",
                        },
                    },
                    {
                        "component": "VSelect",
                        "props": {
                            "model": "work_mode",
                            "label": "工作模式",
                            "items": [
                                {"title": "CP 优先模式：CP 成功后阻止 MP 下载", "value": "cp_first"},
                                {"title": "并行双轨模式：CP 转存与 MP 下载同时执行", "value": "hybrid"},
                                {"title": "MP 优先模式：CP 不介入", "value": "mp_first"},
                            ],
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "cloudpilot_url",
                            "label": "CloudPilot 地址",
                            "placeholder": "http://192.168.10.252:8899",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "api_key",
                            "label": "CloudPilot 桥接密钥",
                            "type": "password",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "timeout",
                            "label": "请求超时（秒）",
                            "type": "number",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "record_limit",
                            "label": "保留记录条数",
                            "type": "number",
                        },
                    },
                    {
                        "component": "VTextField",
                        "props": {
                            "model": "test_title",
                            "label": "连通测试标题",
                            "placeholder": "CloudPilotBridge连通测试",
                        },
                    },
                    {
                        "component": "VSwitch",
                        "props": {
                            "model": "notify",
                            "label": "CP 转存成功后发送 MoviePilot 通知",
                        },
                    },
                    {
                        "component": "VSelect",
                        "props": {
                            "model": "safety_options",
                            "label": "安全兜底策略",
                            "multiple": True,
                            "chips": True,
                            "items": [
                                {"title": "CP 异常时执行 MP", "value": "fallback_on_error"},
                                {"title": "CP 超时时执行 MP", "value": "fallback_on_timeout"},
                                {"title": "只有转存成功才取消 MP 下载", "value": "cancel_only_on_success"},
                            ],
                        },
                    },
                ],
            }
        ], {
            "enabled": False,
            "work_mode": "cp_first",
            "safety_options": ["fallback_on_error", "fallback_on_timeout", "cancel_only_on_success"],
            "cloudpilot_url": "http://192.168.10.252:8899",
            "api_key": "",
            "timeout": 30,
            "record_limit": 80,
            "test_title": "CloudPilotBridge连通测试",
            "notify": True,
        }

    def get_page(self) -> list[dict] | None:
        records = self._records()
        last = records[0] if records else {}
        status_color = "success" if self.get_state() else "warning"
        status_text = "运行中" if self.get_state() else "未启用或配置不完整"
        mode_text = self._mode_text()
        work_mode_text = self._work_mode_text()
        grouped = self._group_records(records[:40])
        test_url = "/api/v1/plugin/CloudPilotBridge/test"
        records_url = "/api/v1/plugin/CloudPilotBridge/records"
        clear_url = "/api/v1/plugin/CloudPilotBridge/clear"
        return [
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 4},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "color": status_color},
                                "content": [
                                    {"component": "VCardTitle", "text": "桥接状态"},
                                    {
                                        "component": "VCardText",
                                        "text": f"{status_text}\n工作模式：{work_mode_text}\n介入点：下载前 ResourceDownload\n策略：{mode_text}\nCP 地址：{self._cloudpilot_url or '未配置'}\n记录：{len(records)} 条",
                                    },
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 4},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "color": "info"},
                                "content": [
                                    {"component": "VCardTitle", "text": "连通测试"},
                                    {
                                        "component": "VCardText",
                                        "text": f"用 MP API Token 请求：{test_url}\n返回 MP 插件状态、CP 认证状态和 CP 响应。",
                                    },
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 4},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "color": "purple"},
                                "content": [
                                    {"component": "VCardTitle", "text": "最近动作"},
                                    {
                                        "component": "VCardText",
                                        "text": self._format_record_summary(last) if last else "还没有交互记录",
                                    },
                                ],
                            }
                        ],
                    },
                ],
            },
            {
                "component": "VAlert",
                "props": {"type": "info", "variant": "tonal", "class": "my-4"},
                "text": f"接口：测试 {test_url}；记录 {records_url}?action=download-handled；清空记录 POST {clear_url}。这些接口使用 MP 的 API Token 鉴权。",
            },
            {
                "component": "VCard",
                "content": [
                    {"component": "VCardTitle", "text": "MP 与 CP 交互记录"},
                    {"component": "VCardSubtitle", "text": "按下载接管、放行、异常和测试分类；记录接口支持 action/origin 参数筛选。"},
                    {
                        "component": "VCardText",
                        "content": self._record_groups(grouped),
                    },
                ],
            },
        ]

    def stop_service(self):
        if type(self)._active_plugin is self:
            type(self)._active_plugin = None
        self._recent = {}

    @classmethod
    def _install_message_hook(cls):
        if cls._message_hook_installed:
            return
        try:
            from app.chain import ChainBase
        except Exception as err:
            logger.warning(f"CloudPilot Bridge 安装消息改写钩子失败：{err}")
            return

        cls._original_chain_post_message = ChainBase.post_message

        def patched_post_message(chain_self, message=None, *args, **kwargs):
            plugin = cls._active_plugin
            if plugin and plugin._should_suppress_mp_followup_message(message):
                title = getattr(message, "title", "") or ""
                logger.info(f"CloudPilot Bridge 已静默 MP 原生后续通知：{title}")
                return None
            replacement = plugin._replacement_for_no_result_message(message) if plugin else None
            if replacement:
                title = getattr(message, "title", "") or ""
                logger.info(f"CloudPilot Bridge 已改写 MP 原生未搜索到通知：{title}")
                try:
                    message.title = replacement
                    if hasattr(message, "text"):
                        message.text = ""
                except Exception:
                    pass
            return cls._original_chain_post_message(chain_self, message, *args, **kwargs)

        ChainBase.post_message = patched_post_message
        cls._message_hook_installed = True

    def api_test(self) -> dict:
        started = perf_counter()
        result = {
            "success": False,
            "plugin": self.plugin_name,
            "enabled": self._enabled,
            "configured": self.get_state(),
            "cloudpilot_url": self._cloudpilot_url,
            "mp": {"ok": True, "message": "MoviePilot plugin API reachable"},
            "cp": {},
        }
        if not self.get_state():
            result["message"] = "插件未启用或 CloudPilot 地址/密钥未配置"
            self._append_record("test", "连通测试", "failed", result["message"], started=started)
            return result

        payload = {
            "title": self._test_title,
            "year": "",
            "tmdb_id": None,
            "media_type": "",
            "season": None,
            "episodes": [],
            "origin": "plugin-connectivity-test",
        }
        cp_result = self._request_cp(payload)
        result["cp"] = cp_result
        result["success"] = bool(cp_result.get("ok") and cp_result.get("status_code") == 200)
        result["message"] = "MP 与 CP 连通正常" if result["success"] else cp_result.get("message", "CP 测试失败")
        self._append_record(
            "test",
            payload["title"],
            "success" if result["success"] else "failed",
            result["message"],
            payload=payload,
            response=cp_result,
            started=started,
        )
        return result

    def api_records(self, action: Optional[str] = None, origin: Optional[str] = None) -> dict:
        records = self._records()
        if action:
            records = [item for item in records if item.get("action") == action]
        if origin:
            records = [item for item in records if origin in str(item.get("origin") or "")]
        return {"success": True, "count": len(records), "items": records}

    def api_clear_records(self) -> dict:
        self.save_data(self._DATA_KEY, [])
        return {"success": True, "message": "CloudPilot Bridge 交互记录已清空"}

    @eventmanager.register(ChainEventType.ResourceSelection, priority=1)
    def handle_resource_selection(self, event: Event):
        if not self.get_state():
            return
        # CloudPilot 只在下载前做最终决策；资源选择阶段不再接管，避免影响 MP 原生搜索和筛选。
        return

    @eventmanager.register(EventType.PluginAction)
    def handle_plugin_action(self, event: Event):
        data = event.event_data or {}
        if not isinstance(data, dict) or data.get("action") != "cloudpilot_bridge_set_mode":
            return
        mode = str(data.get("mode") or "").strip()
        if mode not in ("cp_first", "hybrid", "mp_first"):
            return
        previous_mode = self._work_mode
        self._work_mode = mode
        config = self.get_config() or {}
        if not isinstance(config, dict):
            config = {}
        config["work_mode"] = mode
        self.update_config(config)
        self._append_record(
            "wechat-command",
            "CloudPilot Bridge",
            "mode-changed",
            f"工作模式已从 {self._work_mode_text(previous_mode)} 切换为 {self._work_mode_text(mode)}",
        )
        self._notify_mode_changed(
            mode=mode,
            previous_mode=previous_mode,
            channel=data.get("channel"),
            userid=data.get("user"),
        )

    @eventmanager.register(ChainEventType.ResourceDownload, priority=1)
    def handle_resource_download(self, event: Event):
        if not self.get_state():
            return
        if self._work_mode == "mp_first":
            return
        event_data = event.event_data
        if getattr(event_data, "cancel", False):
            return
        origin = str(getattr(event_data, "origin", None) or "ResourceDownload")
        context = getattr(event_data, "context", None)
        decision = self._decide(
            context=context,
            episodes=getattr(event_data, "episodes", None),
            origin=f"mp-before-download:{origin}",
        )
        if not decision.get("handled"):
            return
        if decision.get("suppress_mp_notification"):
            event_data.cancel = bool(decision.get("cancel_mp", decision.get("handled")))
            event_data.source = self.plugin_name
            event_data.reason = decision.get("message") or "CloudPilot 已处理该资源"
            return
        if not bool(decision.get("cancel_mp", decision.get("handled"))):
            self._notify_handled(decision=decision, context=context, origin=origin)
            return
        event_data.cancel = True
        event_data.source = self.plugin_name
        event_data.reason = decision.get("message") or "CloudPilot 已处理该资源"
        self._notify_handled(decision=decision, context=context, origin=origin)

    def _decide(self, context: Any, episodes: Any = None, origin: Optional[str] = None) -> dict:
        started = perf_counter()
        title = "未知资源"
        payload: dict[str, Any] = {}
        try:
            payload = self._build_payload(context, episodes, origin)
            title = payload.get("title") or title
            cache_key = self._cache_key(payload)
            if self._recent_hit(cache_key):
                message = "CloudPilot 已在本轮处理过该资源，跳过重复请求"
                self._append_record(origin or "event", title, "download-handled", message, payload=payload, started=started)
                return {"handled": True, "cancel_mp": True, "suppress_mp_notification": True, "message": message}

            cp_result = self._request_cp(payload, endpoint="/api/mp/decision/download")
            data = cp_result.get("data") or {}
            handled = bool(cp_result.get("ok") and data.get("handled"))
            if handled:
                self._remember_hit(cache_key)
                cancel_mp = bool(data.get("cancel_mp", True))
                action = "download-handled" if cancel_mp else "download-hybrid-handled"
                message = data.get("message") or "CloudPilot 已接管，MoviePilot 原下载流程已中止"
                if cancel_mp:
                    self._remember_suppressed_followup_title(
                        title,
                        notice=self._conversation_success_notice(data),
                        markers=("未搜索到需要的资源", "已添加订阅", "开始下载"),
                        decision=data,
                    )
                else:
                    self._remember_suppressed_followup_title(
                        title,
                        markers=("已添加订阅",),
                        decision=data,
                    )
            elif cp_result.get("ok"):
                action = "download-passed"
                message = data.get("message") or "CloudPilot 未接管，MoviePilot 继续原流程"
                self._notify_fallback(decision=data, title=title)
            else:
                action = "download-error"
                message = cp_result.get("message") or "CloudPilot 调用失败，MoviePilot 继续原流程"

            self._append_record(
                origin or "event",
                title,
                action,
                message,
                payload=payload,
                response=cp_result,
                started=started,
            )
            if cp_result.get("ok"):
                return data
            return {"handled": False, "message": message}
        except Exception as err:
            message = f"CloudPilot Bridge 处理异常：{err}"
            logger.warning(message, exc_info=True)
            self._append_record(origin or "event", title, "download-error", message, payload=payload, started=started)
            return {"handled": False, "message": message}

    def _build_payload(self, context: Any, episodes: Any = None, origin: Optional[str] = None) -> dict[str, Any]:
        if not context:
            raise ValueError("缺少资源上下文")
        media = getattr(context, "media_info", None)
        meta = getattr(context, "meta_info", None)
        if not media and not meta:
            raise ValueError("缺少媒体信息")

        title = (
            getattr(media, "title", None)
            or getattr(media, "original_title", None)
            or getattr(meta, "title", None)
            or getattr(meta, "name", None)
            or ""
        )
        if not title:
            raise ValueError("缺少标题")

        return {
            "title": str(title),
            "year": str(getattr(media, "year", None) or getattr(meta, "year", None) or ""),
            "tmdb_id": getattr(media, "tmdb_id", None) or getattr(media, "tmdbid", None),
            "media_type": self._media_type(media),
            "season": getattr(meta, "begin_season", None) or getattr(meta, "season", None),
            "episodes": sorted(list(episodes or [])),
            "origin": origin or "",
            "bridge_mode": self._work_mode,
            "safety": {
                "fallback_on_error": self._fallback_on_error,
                "fallback_on_timeout": self._fallback_on_timeout,
                "cancel_only_on_success": self._cancel_only_on_success,
            },
        }

    def _request_cp(self, payload: dict, endpoint: str = "/api/mp/decision/download") -> dict:
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(
                    f"{self._cloudpilot_url}{endpoint}",
                    json=payload,
                    headers={"X-CloudPilot-Key": self._api_key},
                )
            data = {}
            try:
                data = response.json()
            except Exception:
                data = {"raw": response.text[:500]}
            return {
                "ok": response.status_code == 200,
                "status_code": response.status_code,
                "data": data,
                "message": data.get("message") if isinstance(data, dict) else "",
            }
        except Exception as err:
            logger.warning(f"CloudPilot Bridge 调用失败：{err}")
            return {"ok": False, "status_code": 0, "data": {}, "message": str(err)}

    def _media_type(self, media: Any) -> str:
        mtype = getattr(media, "type", None)
        if not mtype:
            return ""
        value = getattr(mtype, "value", mtype)
        text = str(value)
        if text in ("电影", "Movie", "movie"):
            return "movie"
        if text in ("电视剧", "TV", "tv"):
            return "tv"
        return text

    @staticmethod
    def _cache_key(payload: dict) -> str:
        return "|".join(str(payload.get(key) or "") for key in ("title", "year", "tmdb_id", "media_type", "origin"))

    def _recent_hit(self, key: str) -> bool:
        now = datetime.utcnow()
        self._recent = {
            k: v for k, v in self._recent.items()
            if now - v < timedelta(minutes=10)
        }
        return key in self._recent

    def _remember_hit(self, key: str):
        self._recent[key] = datetime.utcnow()

    @staticmethod
    def _normalize_title(text: str) -> str:
        import re
        return re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "", str(text or "")).lower()

    def _remember_suppressed_no_result_title(self, title: str, notice: str = ""):
        self._remember_suppressed_followup_title(title, notice=notice, markers=("未搜索到需要的资源",))

    def _remember_suppressed_followup_title(
        self,
        title: str,
        notice: str = "",
        markers: tuple[str, ...] = ("未搜索到需要的资源",),
        decision: Optional[dict] = None,
    ):
        decision = decision or {}
        notification = decision.get("notification") if isinstance(decision.get("notification"), dict) else {}
        media = decision.get("media_object") if isinstance(decision.get("media_object"), dict) else {}
        keys = {
            title,
            decision.get("title"),
            notification.get("title"),
            notification.get("media_title"),
            notification.get("resource_title"),
            media.get("title"),
        }
        if media.get("title") and media.get("year"):
            keys.add(f"{media.get('title')} ({media.get('year')})")
        item = {
            "time": datetime.utcnow(),
            "notice": notice or self._conversation_success_notice(decision) or "CloudPilot 已完成资源转存，MoviePilot 不再重复下载",
            "markers": list(markers),
        }
        for value in keys:
            key = self._normalize_title(value)
            if not key:
                continue
            self._suppressed_no_result_titles[key] = item
            self._suppressed_followup_titles[key] = item

    def _replacement_for_no_result_message(self, message: Any) -> str:
        if "rewrite_notice" not in self._decision_modes:
            return ""
        title = getattr(message, "title", "") or ""
        if "未搜索到需要的资源" not in str(title):
            return ""
        now = datetime.utcnow()
        self._suppressed_no_result_titles = {
            k: v for k, v in self._suppressed_no_result_titles.items()
            if now - v.get("time", now) < timedelta(minutes=5)
        }
        msg_key = self._normalize_title(str(title).replace("未搜索到需要的资源", ""))
        for key, item in self._suppressed_no_result_titles.items():
            if key and (key in msg_key or msg_key in key):
                return item.get("notice") or "CloudPilot 已完成资源转存，MoviePilot 不再重复下载"
        return ""

    def _should_suppress_mp_followup_message(self, message: Any) -> bool:
        if "rewrite_notice" not in self._decision_modes:
            return False
        title = str(getattr(message, "title", "") or "")
        text = str(getattr(message, "text", "") or "")
        content = f"{title}\n{text}"
        now = datetime.utcnow()
        self._suppressed_followup_titles = {
            k: v for k, v in self._suppressed_followup_titles.items()
            if now - v.get("time", now) < timedelta(minutes=5)
        }
        if not self._suppressed_followup_titles:
            return False
        marker_hit = any(
            any(marker in content for marker in (item.get("markers") or []))
            for item in self._suppressed_followup_titles.values()
        )
        if not marker_hit:
            return False
        msg_key = self._normalize_title(content)
        for key, item in self._suppressed_followup_titles.items():
            if key and (key in msg_key or msg_key in key):
                return True
        if "已添加订阅" in content:
            # MP 的订阅完成卡片有时只保留规范化媒体名，和下载前标题不完全一致。
            # 只在短时间内已有 CP 接管记录且消息明确是订阅完成时静默。
            return True
        return False

    def _records(self) -> list[dict]:
        data = self.get_data(self._DATA_KEY) or []
        return data if isinstance(data, list) else []

    def _mode_text(self) -> str:
        names = []
        if self._fallback_on_error:
            names.append("CP 异常放行 MP")
        if self._fallback_on_timeout:
            names.append("CP 超时放行 MP")
        if self._cancel_only_on_success:
            names.append("成功后才取消 MP")
        return "、".join(names) if names else "未选择兜底策略"

    def _work_mode_text(self, mode: str | None = None) -> str:
        return {
            "cp_first": "CP 优先模式",
            "hybrid": "并行双轨模式",
            "mp_first": "MP 优先模式",
        }.get(mode or self._work_mode, "CP 优先模式")

    def _append_record(
        self,
        origin: str,
        title: str,
        action: str,
        message: str,
        payload: Optional[dict] = None,
        response: Optional[dict] = None,
        started: Optional[float] = None,
    ):
        elapsed_ms = int((perf_counter() - started) * 1000) if started else 0
        record = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "origin": origin or "",
            "title": title or "",
            "action": action,
            "message": message or "",
            "elapsed_ms": elapsed_ms,
            "payload": payload or {},
            "response": self._compact_response(response or {}),
        }
        records = [record, *self._records()]
        self.save_data(self._DATA_KEY, records[: max(self._record_limit, 10)])

    @staticmethod
    def _compact_response(response: dict) -> dict:
        data = response.get("data") or {}
        return {
            "ok": response.get("ok"),
            "status_code": response.get("status_code"),
            "decision": data.get("decision") if isinstance(data, dict) else "",
            "display_status": data.get("display_status") if isinstance(data, dict) else "",
            "task_id": data.get("task_id") if isinstance(data, dict) else "",
            "disk_type": data.get("disk_type") if isinstance(data, dict) else "",
            "resource_status": data.get("resource_status") if isinstance(data, dict) else "",
            "notification": data.get("notification") if isinstance(data, dict) else {},
            "suppress_mp_notification": data.get("suppress_mp_notification") if isinstance(data, dict) else False,
            "message": response.get("message") or (data.get("message") if isinstance(data, dict) else ""),
        }

    def _record_cards(self, records: list[dict]) -> list[dict]:
        if not records:
            return [{"component": "VAlert", "props": {"type": "info", "variant": "tonal"}, "text": "暂无记录"}]

        cards = []
        color_map = {
            "download-handled": "success",
            "download-hybrid-handled": "success",
            "download-passed": "info",
            "download-error": "error",
            "handled": "success",
            "pre-handled": "success",
            "passed": "info",
            "pre-passed": "info",
            "error": "error",
            "failed": "error",
            "success": "success",
        }
        for item in records:
            action = item.get("action") or ""
            color = color_map.get(action, "info")
            response = item.get("response") or {}
            detail = (
                f"{item.get('time')} · {item.get('origin')} · {item.get('elapsed_ms')}ms\n"
                f"动作：{self._action_name(action)}\n"
                f"结果：{item.get('message')}\n"
                f"CP：HTTP {response.get('status_code') or '-'}，状态={response.get('display_status') or self._decision_name(response.get('decision'))}，task={response.get('task_id') or '-'}"
            )
            cards.append({
                "component": "VAlert",
                "props": {"type": color, "variant": "tonal", "class": "mb-3"},
                "text": f"{item.get('title')}\n{detail}",
            })
        return cards

    def _group_records(self, records: list[dict]) -> dict[str, list[dict]]:
        groups = {"download-handled": [], "download-hybrid-handled": [], "download-passed": [], "download-error": [], "test": []}
        for item in records:
            action = item.get("action") or ""
            if action in ("success", "failed"):
                groups["test"].append(item)
            elif action in groups:
                groups[action].append(item)
            elif "error" in action:
                groups["download-error"].append(item)
            elif "passed" in action:
                groups["download-passed"].append(item)
            else:
                groups["download-handled"].append(item)
        return groups

    def _record_groups(self, grouped: dict[str, list[dict]]) -> list[dict]:
        meta = [
            ("download-handled", "下载前接管", "success"),
            ("download-hybrid-handled", "并行双轨完成", "success"),
            ("download-passed", "下载前放行", "info"),
            ("download-error", "异常/失败", "error"),
            ("test", "连通测试", "info"),
        ]
        content = []
        for key, title, color in meta:
            items = grouped.get(key) or []
            content.append({
                "component": "VAlert",
                "props": {"type": color, "variant": "tonal", "class": "mb-3"},
                "text": f"{title}：{len(items)} 条",
            })
            content.extend(self._record_cards(items[:8]))
        return content

    @staticmethod
    def _action_name(action: str) -> str:
        return {
            "download-handled": "下载前：CP 已接管，MP 中止下载",
            "download-hybrid-handled": "并行双轨：CP 已转存，MP 继续下载",
            "download-passed": "下载前：CP 未接管，MP 继续下载",
            "download-error": "下载前：CP 调用异常，MP 继续下载",
            "pre-handled": "CP 已前置接管，MP 跳过站点搜索",
            "pre-passed": "CP 未接管，MP 继续站点搜索",
            "handled": "CP 已接管，MP 中止下载",
            "passed": "CP 未接管，MP 继续流程",
            "error": "CP 调用异常，MP 继续流程",
            "success": "连通测试成功",
            "failed": "连通测试失败",
            "mode-changed": "微信切换模式",
        }.get(action, action or "未知")

    @staticmethod
    def _decision_name(decision: str) -> str:
        return {
            "accepted": "已接管",
            "passed": "已放行",
        }.get(decision or "", decision or "-")

    def _format_record_summary(self, record: dict) -> str:
        return f"{record.get('time')}\n{record.get('title')}\n{self._action_name(record.get('action') or '')}"

    def _notify_handled(self, decision: dict, context: Any, origin: Optional[str]):
        if not self._notify:
            return
        media = getattr(context, "media_info", None)
        notice = decision.get("notification") if isinstance(decision.get("notification"), dict) else {}
        title = notice.get("title") or decision.get("title") or getattr(media, "title", "") or "未知资源"
        message = self._notification_text(notice, decision) or self._success_notice_text(decision) or "CloudPilot 已完成资源转存，MoviePilot 不再重复下载"
        image = notice.get("image") or self._media_image(media)
        link = notice.get("link") or ""
        try:
            self.post_message(
                mtype=NotificationType.Download,
                title=title,
                text=message,
                image=image,
                link=link,
            )
        except Exception as err:
            logger.warning(f"CloudPilot Bridge 发送通知失败：{err}")

    def _notify_fallback(self, decision: dict, title: str = ""):
        if not self._notify or self._work_mode != "cp_first":
            return
        notice = decision.get("fallback_notification") if isinstance(decision.get("fallback_notification"), dict) else {}
        if not notice:
            return
        try:
            self.post_message(
                mtype=NotificationType.Manual,
                title=notice.get("title") or "CloudPilot 未完成转存，已交给 MoviePilot 兜底下载",
                text=notice.get("text") or decision.get("message") or title,
                image=notice.get("image") or "",
                link=notice.get("link") or "",
            )
        except Exception as err:
            logger.warning(f"CloudPilot Bridge 发送兜底通知失败：{err}")

    def _notify_mode_changed(self, mode: str, previous_mode: str = "", channel: Any = None, userid: Any = None):
        try:
            self.post_message(
                channel=channel,
                mtype=NotificationType.Manual,
                title=f"CloudPilot Bridge 已切换为：{self._work_mode_text(mode)}",
                text=(
                    f"原模式：{self._work_mode_text(previous_mode)}\n"
                    f"当前模式：{self._work_mode_text(mode)}\n"
                    "后续下载前决策将按此模式执行。"
                ),
                userid=str(userid or "") or None,
            )
        except Exception as err:
            logger.warning(f"CloudPilot Bridge 发送模式切换通知失败：{err}")

    def _notify_handled_media(self, decision: dict, mediainfo: Any, origin: Optional[str]):
        if not self._notify:
            return
        title = decision.get("title") or getattr(mediainfo, "title", "") or "未知资源"
        message = self._success_notice_text(decision) or "CloudPilot 已完成资源转存，MoviePilot 不再重复站点搜索"
        task_id = decision.get("task_id") or ""
        try:
            self.post_message(
                mtype=NotificationType.Manual,
                title="CloudPilot 已完成资源转存",
                text=f"{title}\n{message}\n来源：{origin or 'MoviePilot'}\n任务：{task_id}",
            )
        except Exception as err:
            logger.warning(f"CloudPilot Bridge 发送前置通知失败：{err}")

    @staticmethod
    def _media_image(media: Any) -> str:
        if not media:
            return ""
        getter = getattr(media, "get_message_image", None)
        if callable(getter):
            try:
                return getter() or ""
            except Exception:
                return ""
        return getattr(media, "backdrop_path", None) or getattr(media, "poster_path", None) or ""

    @staticmethod
    def _success_notice_text(decision: dict) -> str:
        message = decision.get("message") or ""
        if message:
            return message
        disk = decision.get("disk_type") or ""
        save_path = decision.get("save_path") or decision.get("target_dir") or ""
        if disk and save_path:
            return f"CloudPilot 已转存到{disk}网盘：{save_path}"
        if disk:
            return f"CloudPilot 已转存到{disk}网盘"
        return ""

    @staticmethod
    def _conversation_success_notice(decision: dict) -> str:
        disk = decision.get("disk_type") or ""
        category = str(decision.get("category") or "").strip("/")
        save_path = f"/{category}" if category else (decision.get("save_path") or decision.get("target_dir") or "")
        title = decision.get("title") or ""
        prefix = f"{title} " if title else ""
        if disk and save_path:
            return f"{prefix}完成转存，{disk}网盘，{save_path}"
        if disk:
            return f"{prefix}完成转存，{disk}网盘"
        message = decision.get("message") or ""
        if message:
            return f"{prefix}{message}"
        return f"{prefix}完成转存"

    @staticmethod
    def _notification_text(notice: dict, decision: dict) -> str:
        text = notice.get("text") or ""
        if text and all(label in text for label in ("资源：", "网盘：", "位置：")):
            return text
        resource = notice.get("resource_title") or decision.get("title") or ""
        media = notice.get("media_title") or resource
        disk = notice.get("disk_type") or decision.get("disk_type") or ""
        path = notice.get("save_path") or notice.get("full_save_path") or decision.get("save_path") or decision.get("target_dir") or ""
        source = notice.get("source") or decision.get("source") or "CloudPilot"
        task = notice.get("task_id") or decision.get("task_id") or ""
        lines = []
        if resource:
            lines.append(f"资源：{resource}")
        if media and media != resource:
            lines.append(f"媒体：{media}")
        if disk:
            lines.append(f"网盘：{disk}")
        if path:
            path_text = str(path)
            lines.append(f"位置：{path_text if path_text.startswith('/') else '/' + path_text}")
        if source:
            lines.append(f"搜索来源：{source}")
        if task:
            lines.append(f"任务：{task}")
        return "\n".join(lines) or text
