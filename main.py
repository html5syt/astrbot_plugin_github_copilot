import time
import json
import asyncio
import aiohttp
from aiohttp import web

from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star, register
from astrbot.api import logger, AstrBotConfig
from .device_auth import get_device_code, poll_access_token


DEFAULT_COPILOT_API_BASE = "https://api.githubcopilot.com"
COPILOT_API_VERSION = "2026-08-01"
COPILOT_TOKEN_API_VERSION = "2025-04-01"
EDITOR_VERSION = "vscode/1.113.0"
EDITOR_PLUGIN_VERSION = "copilot-chat/0.41.2"
USER_AGENT = "GitHubCopilotChat/0.41.2"

SUPPORTED_EMBEDDING_MODELS = (
    "text-embedding-3-small",
    "text-embedding-3-small-inference",
    "text-embedding-ada-002",
)
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
DEFAULT_DECISION_MODEL = "gpt-6-luna-decisions"
DEFAULT_SYSTEMONE_MODEL = "microsoft-decision-1-1"
DEFAULT_RESPONSES_MODEL = "gpt-5.4-nano"


class CopilotLocalServer:
    def __init__(self, plugin, host: str, port: int, api_key: str):
        self.plugin = plugin
        self.host = host
        self.port = port
        self.api_key = api_key
        self.app = web.Application(
            client_max_size=1024**2 * 100
        )  # 100MB limit for image uploads
        self.app.router.add_post("/v1/chat/completions", self.handle_chat)
        self.app.router.add_post("/v1/responses", self.handle_responses)
        self.app.router.add_post("/responses", self.handle_responses)
        self.app.router.add_post("/v1/decisions", self.handle_decisions)
        self.app.router.add_post("/decisions", self.handle_decisions)
        self.app.router.add_post("/v1/systemone", self.handle_systemone)
        self.app.router.add_post("/systemone", self.handle_systemone)
        self.app.router.add_get("/v1/models", self.handle_models)
        self.app.router.add_post("/v1/embeddings", self.handle_embeddings)
        self.runner = None
        self.site = None

    async def start(self):
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, self.host, self.port)
        await self.site.start()

    async def stop(self):
        if self.site:
            await self.site.stop()
        if self.runner:
            await self.runner.cleanup()

    def _check_auth(self, request):
        auth = request.headers.get("Authorization", "")
        if self.api_key and auth != f"Bearer {self.api_key}":
            return web.json_response({"error": "Unauthorized proxy access"}, status=401)
        return None

    async def _parse_json_body(self, request, endpoint_name: str):
        try:
            req_data = await request.json()
        except Exception as e:
            logger.error(f"Invalid JSON payload in {endpoint_name}: {e}")
            return None, web.json_response({"error": "Invalid JSON payload"}, status=400)
        if not isinstance(req_data, dict):
            return None, web.json_response(
                {"error": "JSON payload must be an object"}, status=400
            )
        return req_data, None

    async def _prepare_copilot_headers(self):
        try:
            token = await self.plugin.get_session_token()
        except Exception as e:
            logger.error(f"Failed to acquire Copilot internal token: {e}")
            return None, web.json_response(
                {"error": f"Failed to acquire Copilot internal token: {e}"}, status=401
            )

        return {
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
            "Editor-Version": EDITOR_VERSION,
            "Editor-Plugin-Version": EDITOR_PLUGIN_VERSION,
            "Copilot-Integration-Id": "vscode-chat",
            "X-GitHub-Api-Version": COPILOT_API_VERSION,
            "OpenAI-Organization": "github-copilot",
            "OpenAI-Intent": "conversation-panel",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }, None

    def _format_upstream_error(
        self, status: int, err_text: str, log_label: str, already_logged: bool = False
    ):
        if not already_logged:
            logger.error(f"Github Copilot {log_label} error: HTTP {status} - {err_text}")
        try:
            err_json = json.loads(err_text)
            if isinstance(err_json, dict):
                return web.json_response(err_json, status=status)
        except Exception:
            pass
        if len(err_text) > 500:
            err_text = err_text[:500] + "... [truncated]"
        return web.json_response(
            {"error": f"HTTP {status}: {err_text}"},
            status=status,
        )

    async def handle_models(self, request):
        headers, err_resp = await self._prepare_copilot_headers()
        if err_resp:
            return err_resp

        async with self.plugin.session.get(
            f"{self.plugin.get_api_base()}/models",
            headers=headers,
        ) as copilot_resp:
            if copilot_resp.status != 200:
                err_text = await copilot_resp.text()
                return self._format_upstream_error(
                    copilot_resp.status, err_text, "/models"
                )
            data = await copilot_resp.json()

            # Format to OpenAI standard if necessary
            if "data" in data:
                for model in data["data"]:
                    model.setdefault("object", "model")
                    model.setdefault("created", 1700000000)
                    model.setdefault("owned_by", "github-copilot")
            else:
                data["object"] = "list"
                data.setdefault("data", [])

            return web.json_response(data)

    async def _proxy_json_or_stream(
        self,
        url: str,
        headers: dict,
        payload: dict,
        is_stream: bool,
        request,
        log_label: str,
    ):
        if is_stream:
            stream_headers = dict(headers)
            stream_headers["Accept"] = "text/event-stream"
            async with self.plugin.session.post(
                url,
                headers=stream_headers,
                json=payload,
            ) as copilot_resp:
                if copilot_resp.status != 200:
                    err_text = await copilot_resp.text()
                    logger.error(
                        f"Github Copilot {log_label} (stream) error: HTTP {copilot_resp.status} - {err_text}"
                    )
                    return self._format_upstream_error(
                        copilot_resp.status,
                        err_text,
                        log_label,
                        already_logged=True,
                    )

                resp = web.StreamResponse(
                    status=200,
                    reason="OK",
                    headers={"Content-Type": "text/event-stream"},
                )
                await resp.prepare(request)
                async for chunk in copilot_resp.content.iter_any():
                    if chunk:
                        await resp.write(chunk)
                return resp
        else:
            return await self._proxy_json_post(url, headers, payload, log_label)

    async def _proxy_json_post(
        self, url: str, headers: dict, payload: dict, log_label: str
    ):
        async with self.plugin.session.post(
            url,
            headers=headers,
            json=payload,
        ) as copilot_resp:
            if copilot_resp.status != 200:
                err_text = await copilot_resp.text()
                return self._format_upstream_error(
                    copilot_resp.status, err_text, log_label
                )

            try:
                data = await copilot_resp.json()
            except Exception:
                err_text = await copilot_resp.text()
                if len(err_text) > 500:
                    err_text = err_text[:500] + "... [truncated]"
                return web.json_response(
                    {
                        "error": f"Failed to parse JSON response. HTTP {copilot_resp.status}. Content: {err_text}"
                    },
                    status=502,
                )
            return web.json_response(data)

    async def handle_chat(self, request):
        if err_resp := self._check_auth(request):
            return err_resp

        req_data, err_resp = await self._parse_json_body(request, "handle_chat")
        if err_resp:
            return err_resp

        headers, err_resp = await self._prepare_copilot_headers()
        if err_resp:
            return err_resp

        payload = dict(req_data)
        model = payload.get("model") or "gpt-4"
        if model == "github_copilot":
            model = "gpt-4"
        payload["model"] = model
        payload.setdefault("messages", [])
        payload.setdefault("stream", False)

        return await self._proxy_json_or_stream(
            f"{self.plugin.get_api_base()}/chat/completions",
            headers,
            payload,
            bool(payload["stream"]),
            request,
            "/chat/completions",
        )

    async def handle_responses(self, request):
        if err_resp := self._check_auth(request):
            return err_resp

        req_data, err_resp = await self._parse_json_body(request, "handle_responses")
        if err_resp:
            return err_resp

        headers, err_resp = await self._prepare_copilot_headers()
        if err_resp:
            return err_resp

        payload = dict(req_data)
        model = payload.get("model") or DEFAULT_RESPONSES_MODEL
        if model == "github_copilot":
            model = DEFAULT_RESPONSES_MODEL
        payload["model"] = model

        return await self._proxy_json_or_stream(
            f"{self.plugin.get_api_base()}/responses",
            headers,
            payload,
            bool(payload.get("stream", False)),
            request,
            "/responses",
        )

    async def handle_decisions(self, request):
        try:
            if err_resp := self._check_auth(request):
                return err_resp

            req_data, err_resp = await self._parse_json_body(
                request, "handle_decisions"
            )
            if err_resp:
                return err_resp

            headers, err_resp = await self._prepare_copilot_headers()
            if err_resp:
                return err_resp

            payload = dict(req_data)
            model = payload.get("model") or DEFAULT_DECISION_MODEL
            if model == "github_copilot":
                model = DEFAULT_DECISION_MODEL
            payload["model"] = model

            # If caller targets microsoft-decision-1-1 via /v1/decisions, route to /v1/systemone
            if model == DEFAULT_SYSTEMONE_MODEL:
                return await self._proxy_json_post(
                    f"{self.plugin.get_api_base()}/v1/systemone",
                    headers,
                    payload,
                    "/v1/systemone",
                )

            # Convenience fallback: allow OpenAI-style `messages` if `input` is omitted
            if "input" not in payload and "messages" in payload:
                payload["input"] = payload.pop("messages")

            return await self._proxy_json_post(
                f"{self.plugin.get_api_base()}/v1/decisions",
                headers,
                payload,
                "/v1/decisions",
            )
        except Exception as e:
            logger.error(f"Error handling decisions request: {e}", exc_info=True)
            return web.json_response(
                {"error": f"Internal server error: {e}"}, status=500
            )

    async def handle_systemone(self, request):
        try:
            if err_resp := self._check_auth(request):
                return err_resp

            req_data, err_resp = await self._parse_json_body(
                request, "handle_systemone"
            )
            if err_resp:
                return err_resp

            headers, err_resp = await self._prepare_copilot_headers()
            if err_resp:
                return err_resp

            payload = dict(req_data)
            model = payload.get("model") or DEFAULT_SYSTEMONE_MODEL
            if model == "github_copilot":
                model = DEFAULT_SYSTEMONE_MODEL
            payload["model"] = model

            return await self._proxy_json_post(
                f"{self.plugin.get_api_base()}/v1/systemone",
                headers,
                payload,
                "/v1/systemone",
            )
        except Exception as e:
            logger.error(f"Error handling systemone request: {e}", exc_info=True)
            return web.json_response(
                {"error": f"Internal server error: {e}"}, status=500
            )

    async def handle_embeddings(self, request):
        try:
            if err_resp := self._check_auth(request):
                return err_resp

            req_data, err_resp = await self._parse_json_body(
                request, "handle_embeddings"
            )
            if err_resp:
                return err_resp

            headers, err_resp = await self._prepare_copilot_headers()
            if err_resp:
                return err_resp

            input_data = req_data.get("input")
            if input_data is None:
                return web.json_response(
                    {"error": "Missing required parameter: 'input'"}, status=400
                )
            inputs_list = [input_data] if isinstance(input_data, str) else input_data

            requested_model = req_data.get("model") or DEFAULT_EMBEDDING_MODEL
            dimensions = req_data.get("dimensions")

            # 向下兼容旧版配置 text-embedding-3-small-512，自动映射至 CAPI 支持的模型与 512 维度
            if requested_model == "text-embedding-3-small-512":
                target_model = DEFAULT_EMBEDDING_MODEL
                if dimensions is None:
                    dimensions = 512
            elif requested_model not in SUPPORTED_EMBEDDING_MODELS:
                logger.warning(
                    f"Unsupported embedding model '{requested_model}', fallback to '{DEFAULT_EMBEDDING_MODEL}'"
                )
                target_model = DEFAULT_EMBEDDING_MODEL
            else:
                target_model = requested_model

            payload = {
                "input": inputs_list,
                "model": target_model,
            }
            if dimensions is not None and target_model != "text-embedding-ada-002":
                payload["dimensions"] = dimensions
            if "encoding_format" in req_data:
                payload["encoding_format"] = req_data["encoding_format"]
            if "user" in req_data:
                payload["user"] = req_data["user"]

            async with self.plugin.session.post(
                f"{self.plugin.get_api_base()}/embeddings",
                headers=headers,
                json=payload,
            ) as copilot_resp:
                if copilot_resp.status != 200:
                    err_text = await copilot_resp.text()
                    return self._format_upstream_error(
                        copilot_resp.status, err_text, "/embeddings"
                    )

                try:
                    data = await copilot_resp.json()
                except Exception:
                    err_text = await copilot_resp.text()
                    if len(err_text) > 500:
                        err_text = err_text[:500] + "... [truncated]"
                    return web.json_response(
                        {
                            "error": f"Failed to parse JSON response. HTTP {copilot_resp.status}. Content: {err_text}"
                        },
                        status=502,
                    )

            # Normalize Copilot CAPI response to strict OpenAI /v1/embeddings format
            resp_payload = {
                "object": data.get("object") or "list",
                "data": [],
                "model": data.get("model") or target_model,
            }
            if "usage" in data:
                resp_payload["usage"] = data["usage"]

            items = data.get("data")
            if items is None and "embeddings" in data:
                items = data["embeddings"]

            for idx, item in enumerate(items or []):
                if isinstance(item, dict):
                    item.setdefault("object", "embedding")
                    item.setdefault("index", idx)
                    resp_payload["data"].append(item)

            return web.json_response(resp_payload)

        except Exception as e:
            logger.error(f"Error handling embeddings request: {e}", exc_info=True)
            return web.json_response(
                {"error": f"Internal server error: {e}"}, status=500
            )


@register(
    "astrbot_plugin_github_copilot",
    "Mr. Tim",
    "通过在本地启动微型Web转化API接入GitHub Copilot，支持对话、Responses、Decision决策、嵌入向量与多模态。",
    "1.2.0",
)
class GithubCopilotPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

        self.session = None
        self.session_token = None
        self.token_expires_at = 0
        self.last_token_info = {}
        self.api_base = DEFAULT_COPILOT_API_BASE

        self.server = None

    def get_api_base(self) -> str:
        return self.api_base or DEFAULT_COPILOT_API_BASE

    async def initialize(self):
        """Plugin init: start local API Server"""
        self.session = aiohttp.ClientSession(trust_env=True)
        host = self.config.get("api_host", "127.0.0.1")
        port = self.config.get("api_port", 8089)
        key = self.config.get("api_key", "sk-copilot")
        self.server = CopilotLocalServer(self, host, port, key)

        try:
            await self.server.start()
            logger.info(
                f"🚀 GitHub Copilot 本地转换 API 已启动: http://{host}:{port}/v1 (鉴权: {key})"
            )
        except Exception as e:
            logger.error(f"❌ GitHub Copilot 本地服务器启动失败 (端口是否被占用?): {e}")

    async def _fetch_copilot_token_info(self, ghu_token: str):
        headers = {
            "Authorization": f"token {ghu_token}"
            if ghu_token.startswith("gho_")
            else f"Bearer {ghu_token}",
            "Accept": "application/json",
            "X-GitHub-Api-Version": COPILOT_TOKEN_API_VERSION,
            "User-Agent": USER_AGENT,
            "Editor-Version": EDITOR_VERSION,
            "Editor-Plugin-Version": EDITOR_PLUGIN_VERSION,
            "Copilot-Integration-Id": "vscode-chat",
        }
        async with self.session.get(
            "https://api.github.com/copilot_internal/v2/token", headers=headers
        ) as resp:
            if resp.status == 200:
                data = await resp.json()
                return True, data
            else:
                return False, f"HTTP {resp.status}: {await resp.text()}"

    async def get_session_token(self):
        if self.session_token and time.time() < self.token_expires_at:
            return self.session_token

        ghu_token = self.config.get("ghu_token", "")
        if not ghu_token or ghu_token == "YOUR_GITHUB_COPILOT_TOKEN_HERE":
            raise Exception(
                "请检查 `config.json` 的 ghu_token，或通过 /copilot_login 授权。"
            )

        success, result = await self._fetch_copilot_token_info(ghu_token)
        if success:
            self.session_token = result.get("token")
            # 提前 5 分钟刷新
            self.token_expires_at = result.get("expires_at", time.time() + 1800) - 300
            self.last_token_info = result
            endpoints = result.get("endpoints")
            if isinstance(endpoints, dict) and endpoints.get("api"):
                self.api_base = str(endpoints["api"]).rstrip("/")
            return self.session_token
        else:
            raise Exception(f"未能获取 Copilot 内部 Token: {result}")

    @filter.command("copilot_login")
    async def copilot_login(self, event: AstrMessageEvent):
        """通过设备授权(Device Auth)获取 GitHub Copilot 凭据"""
        yield event.plain_result("正在初始化 GitHub 授权流程，请稍候...")
        try:
            device_info = await get_device_code(self.session)
            user_code = device_info.get("user_code")
            ver_uri = device_info.get("verification_uri")
            interval = device_info.get("interval", 5)
            device_code = device_info.get("device_code")

            yield event.plain_result(
                f"🔑 **GitHub 设备授权**:\n请在浏览器打开以下链接:\n{ver_uri}\n\n👉 输入验证码: {user_code}\n\n(等待您完成授权，超时15分钟)"
            )

            github_token = await asyncio.wait_for(
                poll_access_token(self.session, device_code, interval), timeout=900
            )

            # 保存到配置
            self.config["ghu_token"] = github_token
            self.config.save_config()

            yield event.plain_result("🎉 授权成功！GitHub 凭据已被更新。")
            self.session_token = None

        except asyncio.TimeoutError:
            yield event.plain_result("❌ 授权超时。如果需要请重新触发指令。")
        except Exception as e:
            yield event.plain_result(f"❌ 授权中发生错误: {str(e)}")

    async def _fetch_user_quota(self, ghu_token: str):
        headers_user = {
            "Authorization": f"token {ghu_token}"
            if ghu_token.startswith("gho_")
            else f"Bearer {ghu_token}",
            "Accept": "application/json",
            "X-GitHub-Api-Version": COPILOT_TOKEN_API_VERSION,
            "User-Agent": USER_AGENT,
            "Editor-Version": EDITOR_VERSION,
            "Editor-Plugin-Version": EDITOR_PLUGIN_VERSION,
        }

        user_info = {"user": "Unknown", "sku": "Unknown", "chat_enabled": False}
        limits_info = []

        async with self.session.get(
            "https://api.github.com/copilot_internal/user", headers=headers_user
        ) as user_resp:
            if user_resp.status == 200:
                user_data = await user_resp.json()
                user_info.update(
                    {
                        "user": user_data.get("login", "Unknown"),
                        "sku": user_data.get("access_type_sku", "Unknown"),
                        "chat_enabled": user_data.get("chat_enabled", False),
                    }
                )
                quota = user_data.get("quota_snapshots", {})
                for key, label in [
                    ("chat", "基础请求(Core)"),
                    ("premium_interactions", "高级请求(Advanced)"),
                ]:
                    q_data = quota.get(key, {})
                    if not q_data:
                        limits_info.append(
                            f"{label}: 无限制 (Unlimited 或当前接口未返回)"
                        )
                    elif q_data.get("unlimited"):
                        limits_info.append(f"{label}: 无限制 (Unlimited)")
                    else:
                        total, remaining = (
                            q_data.get("entitlement", 0),
                            q_data.get("remaining", 0),
                        )
                        extra = ""
                        if q_data.get("token_based_billing"):
                            credits_used = q_data.get("credits_used", 0)
                            extra = f" | 按Token计费(已用 Credits: {credits_used})"
                        limits_info.append(
                            f"{label}: {total - remaining} / {total} (剩余 {remaining}){extra}"
                        )

                if reset_date := user_data.get("quota_reset_date"):
                    limits_info.append(f"配额重置时间: {reset_date}")

        # fallback info
        if not limits_info or user_info["user"] == "Unknown":
            success, result = await self._fetch_copilot_token_info(ghu_token)
            if not success:
                raise Exception(f"Token query failed: {result}")

            user_info.update(
                {
                    "sku": result.get("sku", "Unknown"),
                    "user": result.get("user", "Unknown"),
                    "chat_enabled": result.get("chat_enabled", False),
                }
            )

            if not limits_info:
                endpoints = result.get("endpoints")
                api_base = (
                    str(endpoints["api"]).rstrip("/")
                    if isinstance(endpoints, dict) and endpoints.get("api")
                    else DEFAULT_COPILOT_API_BASE
                )
                headers_models = {
                    "Authorization": f"Bearer {result.get('token')}",
                    "User-Agent": USER_AGENT,
                    "Editor-Version": EDITOR_VERSION,
                    "Editor-Plugin-Version": EDITOR_PLUGIN_VERSION,
                    "X-GitHub-Api-Version": COPILOT_API_VERSION,
                }
                async with self.session.get(
                    f"{api_base}/models", headers=headers_models
                ) as models_resp:
                    hw = lambda k: models_resp.headers.get(k)
                    for label, kind in [
                        ("基础请求(Core)", "core"),
                        ("高级请求(Advanced)", "advanced"),
                    ]:
                        rem = hw(
                            f"x-ratelimit-user-chat-{kind}-requests-remaining"
                        ) or hw(f"x-ratelimit-user-{kind}-remaining")
                        tot = hw(f"x-ratelimit-user-chat-{kind}-requests-limit") or hw(
                            f"x-ratelimit-user-{kind}-limit"
                        )
                        if rem is not None and tot is not None:
                            limits_info.append(
                                f"{label}: {int(tot) - int(rem)} / {tot} (剩余 {rem})"
                            )
                        else:
                            limits_info.append(
                                f"{label}: 无限制 (Unlimited 或当前接口未返回)"
                            )

        return user_info, limits_info

    @filter.command("copilot_usage")
    async def copilot_usage(self, event: AstrMessageEvent):
        """查询 GitHub Copilot 当前订阅和内部 Token 状态"""
        ghu_token = self.config.get("ghu_token", "")
        if not ghu_token or ghu_token == "YOUR_GITHUB_COPILOT_TOKEN_HERE":
            yield event.plain_result(
                "未配置有效 `ghu_token`。请在 /copilot_login 授权或修改配置文件。"
            )
            return

        yield event.plain_result("正在查询 GitHub Copilot 订阅状态，请稍后...")

        try:
            user_info, limits_info = await self._fetch_user_quota(ghu_token)
            advanced_limits_str = "\n".join(["🚀 " + item for item in limits_info])
        except Exception as e:
            user_info = {"user": "Unknown", "sku": "Unknown", "chat_enabled": False}
            advanced_limits_str = f"🚀 额度查询失败 ({e})"

        msg = (
            "👩‍💻 **GitHub Copilot 状态信息**\n"
            f"👤 用户：{user_info.get('user', 'Unknown')}\n"
            f"📦 订阅类型：{user_info.get('sku', 'Unknown')}\n"
            f"{advanced_limits_str}\n"
            f"💬 Chat权限：{'✅ 允许' if user_info.get('chat_enabled', False) else '❌ 拒绝'}"
        )
        yield event.plain_result(msg)

    async def terminate(self):
        self.session_token = None
        if self.server:
            await self.server.stop()
        if self.session:
            await self.session.close()
