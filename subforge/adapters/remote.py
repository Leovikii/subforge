from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from ..core.engine import compact, system_rules
from ..core.subtitles import FORMATS


class RemoteError(ValueError):
    def __init__(self, message: str, *, delay: float | None = None, usage=None, truncated: bool = False):
        super().__init__(message)
        self.delay = delay
        self.usage = usage or {}
        self.truncated = truncated


@dataclass(frozen=True)
class Provider:
    base: str = "https://api.deepseek.com"
    model: str = ""
    key: str = ""
    json_mode: bool = True
    temperature: bool = True

    @classmethod
    def from_environment(cls):
        return cls(os.getenv("SUBFORGE_API_URL", cls.base), os.getenv("SUBFORGE_MODEL", ""),
                   os.getenv("SUBFORGE_API_KEY", ""), os.getenv("SUBFORGE_JSON_MODE", "1") != "0",
                   os.getenv("SUBFORGE_TEMPERATURE", "1") != "0")

    def profile(self) -> dict:
        return {"base": self.base.rstrip("/"), "model": self.model, "json_mode": self.json_mode,
                "temperature": self.temperature}

    def endpoint(self) -> str:
        base = self.base.rstrip("/")
        parts = urlsplit(base)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or
                parts.query or parts.fragment):
            raise ValueError("请输入无凭据和查询的 HTTP(S) API 基础地址")
        if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("远端模型接口需要 HTTPS")
        if not self.model.strip() or not self.key.strip():
            raise ValueError("请配置模型名称和 API 密钥")
        return base if base.endswith("/chat/completions") else base + "/chat/completions"


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("模型 JSON 含重复字段")
        result[key] = value
    return result


def usage_counts(value: dict) -> dict:
    usage = value.get("usage")
    if not isinstance(usage, dict):
        return {}
    keys = ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
    data = {key: usage[key] for key in keys if type(usage.get(key)) is int and usage[key] >= 0}
    detail = usage.get("prompt_tokens_details")
    if isinstance(detail, dict) and type(detail.get("cached_tokens")) is int:
        data.setdefault("prompt_cache_hit_tokens", detail["cached_tokens"])
    return data


async def chat(client: httpx.AsyncClient, provider: Provider, mode: str, question: dict) -> tuple[object, dict]:
    body = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": "\n".join(system_rules(mode, bool(question.get("auxiliary"))))},
            {"role": "user", "content": compact(question)},
        ],
    }
    if provider.json_mode:
        body["response_format"] = {"type": "json_object"}
    if mode == "proofread" and provider.temperature:
        body["temperature"] = 0
    try:
        response = await client.post(provider.endpoint(), json=body, headers={"Authorization": "Bearer " + provider.key})
    except httpx.TransportError as error:
        raise RemoteError("模型连接失败或超时", delay=2) from error
    if response.status_code in (408, 429, 500, 502, 503, 504):
        raw = response.headers.get("Retry-After", "")
        delay = min(300, max(2, int(raw))) if raw.isascii() and raw.isdigit() and len(raw) < 7 else 2
        raise RemoteError(f"模型服务暂不可用（HTTP {response.status_code}）", delay=delay)
    if response.status_code >= 300:
        raise RemoteError(f"模型接口返回 HTTP {response.status_code}，请检查地址、模型、凭据或请求能力配置")
    try:
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
    except ValueError as error:
        raise RemoteError("模型响应不是 JSON 对象") from error
    usage = usage_counts(data)
    try:
        choice = data["choices"][0]
        if choice.get("finish_reason") not in ("stop", None):
            raise RemoteError("模型响应被截断或未完整结束", usage=usage, truncated=choice.get("finish_reason") == "length")
        return json.loads(choice["message"]["content"], object_pairs_hook=unique), usage
    except RemoteError:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        raise RemoteError("模型未返回可解析的字幕结果", usage=usage, delay=1) from error


class OpenSubtitles:
    def __init__(self, client: httpx.AsyncClient, key: str, token: str = ""):
        self.client = client
        self.key = key
        self.token = token

    async def request(self, method: str, route: str, **options) -> dict:
        if not self.key:
            raise ValueError("需要配置 OpenSubtitles 应用 API key")
        headers = {"Api-Key": self.key, "User-Agent": "SubForge v0.1.0", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            response = await self.client.request(method, "https://api.opensubtitles.com/api/v1/" + route,
                                                 headers=headers, **options)
        except httpx.TransportError as error:
            raise ValueError("OpenSubtitles 连接失败") from error
        if response.status_code >= 300:
            labels = {401: "认证失败", 403: "访问被拒绝", 406: "下载额度或请求条件有误", 429: "请求限流"}
            raise ValueError(f"OpenSubtitles {labels.get(response.status_code, '请求失败')}（HTTP {response.status_code}）")
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("OpenSubtitles 返回了无效数据")
        return data

    async def search(self, query: str, languages: str, hash_: str = "", season=None, episode=None, *,
                     year: int | None = None) -> list[dict]:
        params = {"query": query.strip().lower(), "languages": languages.strip().lower(), "moviehash": hash_,
                  "season_number": season, "episode_number": episode, "year": year}
        if not (params["query"] or hash_):
            raise ValueError("请输入作品名或选择视频")
        data = await self.request("GET", "subtitles", params=sorted((key, value) for key, value in params.items()
                                                                     if value is not None and value != ""))
        candidates = []
        for row in data.get("data", []):
            attributes = row.get("attributes", {})
            for file in attributes.get("files", []):
                feature = attributes.get("feature_details", {})
                candidates.append({"id": file["file_id"], "name": file.get("file_name", "subtitle.srt"),
                                   "language": attributes.get("language", ""), "exact": bool(attributes.get("moviehash_match")),
                                   "release": attributes.get("release", ""), "title": feature.get("title", ""),
                                   "season": feature.get("season_number"), "episode": feature.get("episode_number")})
        return sorted(candidates, key=lambda item: not item["exact"])

    async def download(self, file_id: int) -> tuple[str, bytes, int | None]:
        if type(file_id) is not int or file_id <= 0:
            raise ValueError("无效字幕 file_id")
        result = await self.request("POST", "download", json={"file_id": file_id})
        name, url = result.get("file_name") or "subtitle.srt", result.get("link", "")
        parts = urlsplit(url)
        domain = parts.hostname or ""
        if parts.scheme != "https" or not (domain.endswith(".opensubtitles.com") or domain.endswith(".opensubtitles.org")):
            raise ValueError("下载链接不是受支持的 OpenSubtitles HTTPS 地址")
        if not any(name.lower().endswith(format_) for format_ in FORMATS):
            raise ValueError("该在线素材不是 ASS／SRT")
        chunks = bytearray()
        async with self.client.stream("GET", url, follow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError(f"字幕链接下载失败（HTTP {response.status_code}）")
            async for chunk in response.aiter_bytes():
                chunks.extend(chunk)
                if len(chunks) > 32 * 1024 * 1024:
                    raise ValueError("字幕下载超过单文件 32 MiB 上限")
        return name, bytes(chunks), result.get("remaining")
