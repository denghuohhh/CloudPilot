import json
from typing import Mapping

import httpx


def _text(title: str, content: str = "", link: str = "") -> str:
    msg = f"{title}\n{content}".strip()
    if link:
        msg = f"{msg}\n点击查看：{link}"
    return msg


def _normal_proxy(proxy: str = "") -> str:
    proxy = (proxy or "").strip().rstrip("/")
    return proxy or "https://qyapi.weixin.qq.com"


async def send_webhook(url, title, content):
    if not url:
        return False, "Webhook 未配置"
    payloads = [
        {"msgtype": "text", "text": {"content": _text(title, content)}},
        {"msg_type": "text", "content": {"text": _text(title, content)}},
        {"title": title, "content": content},
        {"text": _text(title, content)},
    ]
    last = ""
    async with httpx.AsyncClient(timeout=15) as client:
        for payload in payloads:
            try:
                r = await client.post(url, json=payload)
                if r.status_code < 400:
                    return True, r.text[:200]
                last = f"{r.status_code}: {r.text[:200]}"
            except Exception as e:
                last = str(e)
    return False, last


async def send_wechat(settings: Mapping[str, str], title: str, content: str = "", link: str = ""):
    corpid = (settings.get("wechat_corpid") or "").strip()
    app_secret = (settings.get("wechat_app_secret") or "").strip()
    app_id = (settings.get("wechat_app_id") or "").strip()
    proxy = _normal_proxy(settings.get("wechat_proxy") or "")
    touser = (settings.get("wechat_to_user") or "").strip() or "@all"

    if not corpid or not app_secret or not app_id:
        return False, "企业微信 CorpID、AgentId、Secret 不能为空"

    async with httpx.AsyncClient(timeout=15) as client:
        token_res = await client.get(
            f"{proxy}/cgi-bin/gettoken",
            params={"corpid": corpid, "corpsecret": app_secret},
        )
        if token_res.status_code >= 400:
            return False, f"获取 access_token 失败：{token_res.status_code} {token_res.text[:200]}"

        token_data = token_res.json()
        if token_data.get("errcode") != 0:
            return False, f"获取 access_token 失败：{token_data.get('errmsg') or json.dumps(token_data, ensure_ascii=False)}"

        payload = {
            "touser": touser,
            "msgtype": "text",
            "agentid": int(app_id) if app_id.isdigit() else app_id,
            "text": {"content": _text(title, content, link)[:1900]},
            "safe": 0,
            "enable_id_trans": 0,
            "enable_duplicate_check": 0,
        }
        send_res = await client.post(
            f"{proxy}/cgi-bin/message/send",
            params={"access_token": token_data.get("access_token")},
            json=payload,
        )
        if send_res.status_code >= 400:
            return False, f"发送企业微信失败：{send_res.status_code} {send_res.text[:200]}"

        send_data = send_res.json()
        if send_data.get("errcode") != 0:
            return False, f"发送企业微信失败：{send_data.get('errmsg') or json.dumps(send_data, ensure_ascii=False)}"

    return True, "企业微信通知已发送"


async def send_notification(settings: Mapping[str, str], title: str, content: str = "", link: str = ""):
    if str(settings.get("wechat_enabled") or "").lower() in ("1", "true", "yes", "on"):
        return await send_wechat(settings, title, content, link)
    return await send_webhook(settings.get("notify_webhook") or "", title, content)
