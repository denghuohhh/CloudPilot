import hashlib
import json
import random
import time
from dataclasses import dataclass
from typing import Any

import httpx


TRIMEMEDIA_API_KEY = "16CCEB3D-AB42-077D-36A1-F355324E4237"
TRIMEMEDIA_SIGN_SECRET = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"


@dataclass
class TrimeMediaVersion:
    frontend: str = ""
    backend: str = ""


class TrimeMediaClient:
    def __init__(self, host: str, username: str, password: str, play_host: str = ""):
        self.raw_host = (host or "").strip().rstrip("/")
        self.host = self.raw_host
        self.play_host = (play_host or "").strip().rstrip("/")
        self.username = username or ""
        self.password = password or ""
        self.token = ""
        self.user: dict[str, Any] = {}
        self.version = TrimeMediaVersion()
        self.api_path = "/api/v1"
        self.client = httpx.AsyncClient(timeout=15, verify=False)

    async def close(self):
        await self.client.aclose()

    def configured(self) -> bool:
        return bool(self.raw_host and self.username and self.password)

    def _authx(self, api_path: str, body: str = "") -> str:
        if not api_path.startswith("/v"):
            api_path = "/v" + api_path
        nonce = str(random.randint(100000, 999999))
        timestamp = str(int(time.time() * 1000))
        data_hash = hashlib.md5((body or "").encode()).hexdigest()
        sign_raw = "_".join(
            [TRIMEMEDIA_SIGN_SECRET, api_path, nonce, timestamp, data_hash, TRIMEMEDIA_API_KEY]
        )
        sign = hashlib.md5(sign_raw.encode()).hexdigest()
        return f"nonce={nonce}&timestamp={timestamp}&sign={sign}"

    async def _request(
        self,
        api: str,
        method: str | None = None,
        params: dict | None = None,
        data: dict | None = None,
    ) -> dict:
        api_path = f"{self.api_path}{api if api.startswith('/') else '/' + api}"
        url = f"{self.host}{api_path}"
        if method is None:
            method = "get" if data is None else "post"
        body = json.dumps(data, ensure_ascii=False, allow_nan=False) if method != "get" and data is not None else ""
        query_body = "&".join([f"{k}={v}" for k, v in (params or {}).items()])
        headers = {
            "User-Agent": "CloudPilot/0.1",
            "Accept": "application/json",
            "Referer": self.host,
            "Authorization": self.token,
            "authx": self._authx(api_path, body or query_body),
        }
        if method != "get":
            headers["Content-Type"] = "application/json"
        response = await self.client.request(
            method=method,
            url=url,
            headers=headers,
            params=params,
            content=body.encode() if body else None,
        )
        response.raise_for_status()
        payload = response.json()
        code = int(payload.get("code", -1))
        if code != 0:
            raise RuntimeError(payload.get("msg") or f"飞牛接口错误：{code}")
        return payload.get("data")

    async def _try_host(self, host: str) -> TrimeMediaVersion | None:
        self.host = host.rstrip("/")
        try:
            data = await self._request("/sys/version")
            return TrimeMediaVersion(
                frontend=str((data or {}).get("version") or ""),
                backend=str((data or {}).get("mediasrvVersion") or ""),
            )
        except Exception:
            return None

    async def connect(self) -> bool:
        if not self.configured():
            raise RuntimeError("飞牛影视配置不完整")
        candidates = []
        base = self.raw_host.rstrip("/")
        if not base.endswith("/v"):
            candidates.append(base + "/v")
        candidates.append(base)
        for candidate in candidates:
            version = await self._try_host(candidate)
            if version:
                self.version = version
                break
        else:
            raise RuntimeError("无法连接飞牛影视服务端")
        login = await self._request(
            "/login",
            data={"username": self.username, "password": self.password, "app_name": "trimemedia-web"},
        )
        self.token = (login or {}).get("token") or ""
        if not self.token:
            raise RuntimeError("飞牛影视登录失败")
        self.user = await self._request("/user/info") or {}
        if not self.user:
            raise RuntimeError("飞牛影视用户信息读取失败")
        return True

    async def logout(self):
        if self.token:
            try:
                await self._request("/user/logout", method="post")
            except Exception:
                pass
        self.token = ""

    async def mdb_sum(self) -> dict:
        return await self._request("/mediadb/sum") or {}

    async def libraries(self) -> list[dict]:
        is_admin = int(self.user.get("is_admin") or 0) == 1
        data = await self._request("/mdb/list" if is_admin else "/mediadb/list") or []
        items = []
        for item in data:
            category = item.get("category")
            if category == "Others":
                continue
            if category == "Movie":
                media_type = "movie"
            elif category == "TV":
                media_type = "tv"
            else:
                media_type = "unknown"
            guid = item.get("guid") or ""
            posters = item.get("posters") or []
            image_list = []
            for poster in posters[:4]:
                if poster:
                    path = poster if str(poster).startswith("/") else f"/{poster}"
                    image_list.append(f"{self.host}/api/v1/sys/img{path}?w=256")
            items.append(
                {
                    "id": guid,
                    "name": item.get("name") or item.get("title") or "",
                    "type": media_type,
                    "category": category,
                    "path": item.get("dir_list") or [],
                    "link": f"{self.play_host or self.host}/library/{guid}" if guid else "",
                    "image_list": image_list,
                    "use_cookies": True,
                }
            )
        return items

    async def latest(self, count: int = 12) -> list[dict]:
        data = await self._request(
            "/item/list",
            data={
                "tags": {"type": ["Movie", "TV"]},
                "sort_type": "DESC",
                "sort_column": "create_time",
                "page": 1,
                "page_size": max(20, min(100, count * 4)),
                "exclude_grouped_video": 1,
            },
        )
        result = []
        for item in (data or {}).get("list", [])[:count]:
            item_type = item.get("type")
            guid = item.get("guid") or ""
            poster = item.get("poster") or item.get("posters") or ""
            if poster:
                poster = poster if str(poster).startswith("/") else f"/{poster}"
                poster = f"{self.host}/api/v1/sys/img{poster}?w=256"
            result.append(
                {
                    "id": guid,
                    "title": item.get("title") or "",
                    "subtitle": "电影" if item_type == "Movie" else "电视剧",
                    "type": "movie" if item_type == "Movie" else "tv",
                    "image": poster,
                    "link": self._play_url(guid, item_type),
                }
            )
        return result

    def _play_url(self, guid: str, item_type: str) -> str:
        host = self.play_host or self.host
        if item_type == "Movie":
            return f"{host}/movie/{guid}"
        if item_type == "TV":
            return f"{host}/tv/{guid}"
        return f"{host}/other/{guid}"


async def with_trimemedia(config: dict):
    client = TrimeMediaClient(
        host=config.get("host") or "",
        username=config.get("username") or "",
        password=config.get("password") or "",
        play_host=config.get("play_host") or "",
    )
    try:
        await client.connect()
        return client
    except Exception:
        await client.close()
        raise
