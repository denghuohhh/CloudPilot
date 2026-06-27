from datetime import datetime, timedelta
import base64
import json
import re
import httpx
from fastapi import FastAPI, Depends, HTTPException, Form, Header, UploadFile, File
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, select
from pydantic import BaseModel
from .auth import admin_user, create_token, current_user, hash_password, verify_password
from .cloud import ADAPTERS, create_adapter
from .classify import classify_resource
from .db import get_session, init_db
from .models import CloudSaveTask, CloudSearchHistory, CloudSubscription, MPBridgeLog, Setting, User
from .notify import send_notification
from .pansou import PanSouProvider
from .tmdb import TMDBClient
from .mediaserver import with_trimemedia
from .settings import get_setting, set_setting
from .config import settings as app_settings
app = FastAPI(title='CloudPilot', version='0.1.0')
class SaveRequest(BaseModel):
    title: str; disk_type: str; share_url: str; share_code: str = ''; target_dir: str = ''; media_type: str = ''; category: str = ''; match_title: str = ''; raw: dict = {}; media_object: dict = {}
class SharePreviewRequest(BaseModel):
    disk_type: str; share_url: str; share_code: str = ''; match_title: str = ''
class SubscriptionCreate(BaseModel):
    keyword: str; disk_type: str = 'all'; include_words: str = ''; exclude_words: str = ''; target_dir: str = ''; interval_minutes: int = 360; enabled: bool = True
class MPDecisionSearchRequest(BaseModel):
    title: str
    year: str = ''
    tmdb_id: int | str | None = None
    media_type: str = ''
    season: int | str | None = None
    episodes: list[int | str] = []
    origin: str = ''
    bridge_mode: str = ''
    safety: dict = {}

class MPResourceTransferRequest(MPDecisionSearchRequest):
    candidate: dict = {}
    candidate_index: int = 0
    candidate_total: int = 0
class MediaRecognizeRequest(BaseModel):
    title: str
    subtitle: str = ''
    year: str = ''
    tmdb_id: int | None = None
    media_type: str = ''
    season: int | None = None
    episode: int | None = None

class ProfileUpdateRequest(BaseModel):
    username: str = ''

class PasswordUpdateRequest(BaseModel):
    old_password: str
    new_password: str

class MediaServerConfigRequest(BaseModel):
    enabled: bool = True
    name: str = 'FnOS'
    type: str = 'trimemedia'
    host: str = ''
    username: str = ''
    password: str = ''
    play_host: str = ''

class MediaObject(BaseModel):
    tmdb_id: int | None = None
    title: str = ''
    original_title: str = ''
    year: str = ''
    media_type: str = ''
    season: int | None = None
    episode: int | None = None
    category: str = '未分类'
    confidence: int = 0

RESOURCE_STATUS = {
    'matching': 'MATCHING',
    'transferring': 'TRANSFERRING',
    'success': 'TRANSFER_SUCCESS',
    'failed': 'TRANSFER_FAILED',
    'passed': 'PASSED_TO_MOVIEPILOT',
}

def user_response(user: User) -> dict:
    return {
        'id': user.id,
        'username': user.username,
        'avatar': user.avatar or '',
        'is_admin': user.is_admin,
        'disabled': user.disabled,
        'created_at': user.created_at,
        'updated_at': user.updated_at,
    }

def validate_password_strength(password: str):
    if not re.match(r'^(?![a-zA-Z]+$)(?!\d+$)(?![^\da-zA-Z\s]+$).{6,50}$', password or ''):
        raise HTTPException(status_code=400, detail='密码需要同时包含字母、数字、特殊字符中的至少两项，且长度大于6位')

def parse_dt(value):
    if isinstance(value, datetime):
        return value
    return datetime.min

def configured_drive_count(session: Session, user_id: int) -> int:
    count = 0
    for disk in sorted(set(ADAPTERS.keys())):
        if is_drive_configured(session, user_id, disk):
            count += 1
    return count

def bridge_mode(session: Session, user_id: int) -> str:
    mode = (get_setting(session, user_id, 'cp_bridge_mode', 'cp_first') or 'cp_first').strip()
    return mode if mode in ('cp_first', 'hybrid', 'mp_first') else 'cp_first'

def request_bridge_mode(payload: MPDecisionSearchRequest, session: Session, user_id: int) -> str:
    mode = (payload.bridge_mode or '').strip()
    if mode in ('cp_first', 'hybrid', 'mp_first'):
        return mode
    return bridge_mode(session, user_id)

def bridge_mode_label(mode: str) -> str:
    return {
        'cp_first': 'CP 优先模式',
        'hybrid': '并行双轨模式',
        'mp_first': 'MP 优先模式',
    }.get(mode or '', 'CP 优先模式')

def bridge_log_request(log: MPBridgeLog | None) -> dict:
    if not log or not log.request_json:
        return {}
    try:
        data = json.loads(log.request_json)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def bridge_safety_config(session: Session, user_id: int) -> dict:
    try:
        timeout = int(get_setting(session, user_id, 'cp_bridge_timeout', '10') or 10)
    except (TypeError, ValueError):
        timeout = 10
    return {
        'fallback_on_error': (get_setting(session, user_id, 'cp_bridge_fallback_on_error', 'true') or '').lower() != 'false',
        'fallback_on_timeout': (get_setting(session, user_id, 'cp_bridge_fallback_on_timeout', 'true') or '').lower() != 'false',
        'cancel_only_on_success': (get_setting(session, user_id, 'cp_bridge_cancel_only_on_success', 'true') or '').lower() != 'false',
        'timeout': timeout,
    }

def request_bridge_safety(payload: MPDecisionSearchRequest, session: Session, user_id: int) -> dict:
    safety = bridge_safety_config(session, user_id)
    incoming = payload.safety if isinstance(payload.safety, dict) else {}
    for key in ('fallback_on_error', 'fallback_on_timeout', 'cancel_only_on_success'):
        if key in incoming:
            safety[key] = bool(incoming.get(key))
    return safety

def dashboard_data(user: User, session: Session) -> dict:
    now = datetime.utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    searches = session.exec(select(CloudSearchHistory).where(CloudSearchHistory.owner_id == user.id)).all()
    tasks = session.exec(select(CloudSaveTask).where(CloudSaveTask.owner_id == user.id)).all()
    logs = session.exec(select(MPBridgeLog).where(MPBridgeLog.owner_id == user.id)).all()
    elapsed_logs = [item.elapsed_ms for item in logs if item.elapsed_ms and item.elapsed_ms > 0]
    recent_tasks = [unified_save_task(item) for item in sorted(tasks, key=lambda x: x.updated_at or x.created_at, reverse=True)[:6]]
    recent_logs = [unified_bridge_log(item) for item in sorted(logs, key=lambda x: x.created_at, reverse=True)[:6]]
    recent = sorted(recent_tasks + recent_logs, key=lambda x: parse_dt(x.get('updated_at') or x.get('created_at')), reverse=True)[:8]
    return {
        'stats': {
            'today_searches': sum(1 for item in searches if item.created_at >= today),
            'total_searches': len(searches),
            'successful_transfers': sum(1 for item in tasks if item.status == 'success'),
            'failed_transfers': sum(1 for item in tasks if item.status == 'failed'),
            'bridge_accepted': sum(1 for item in logs if item.handled),
            'bridge_passed': sum(1 for item in logs if not item.handled),
            'configured_drives': configured_drive_count(session, user.id),
            'average_decision_ms': int(sum(elapsed_logs) / len(elapsed_logs)) if elapsed_logs else 0,
        },
        'bridge': bridge_status_data(user, session),
        'recent': recent,
    }

def task_public_id(task_id: int | str | None) -> str:
    return f'cp_{task_id}' if task_id else ''

def normalize_media_type_value(value: str = '') -> str:
    text = str(value or '').strip()
    if text in ('movie', '电影', 'Movie'):
        return 'movie'
    if text in ('tv', '电视剧', 'TV'):
        return 'tv'
    return text

def optional_int(value):
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

def safe_int(value, default: int = 0) -> int:
    parsed = optional_int(value)
    return parsed if parsed is not None else default

def build_media_object(payload: SaveRequest, raw: dict, fallback_cls: dict) -> dict:
    source = {}
    for candidate in (
        payload.media_object,
        raw.get('media_object') if isinstance(raw, dict) else {},
        raw.get('tmdb') if isinstance(raw, dict) else {},
        raw,
    ):
        if isinstance(candidate, dict):
            source.update({k: v for k, v in candidate.items() if v not in (None, '')})
    mp = raw.get('mp') if isinstance(raw, dict) else {}
    if isinstance(mp, dict):
        if mp.get('tmdb_id') not in (None, ''):
            source.setdefault('tmdb_id', mp.get('tmdb_id'))
        if mp.get('season') not in (None, ''):
            source.setdefault('season', mp.get('season'))
        episodes = mp.get('episodes') or []
        if episodes and not source.get('episode'):
            source['episode'] = episodes[0]
    media_type = normalize_media_type_value(
        payload.media_type
        or source.get('media_type')
        or source.get('media_type_cn')
        or fallback_cls.get('media_type')
    )
    category = (
        payload.category
        or source.get('category')
        or fallback_cls.get('category')
        or '未分类'
    )
    confidence = source.get('confidence') or fallback_cls.get('confidence') or 0
    media = MediaObject(
        tmdb_id=optional_int(source.get('tmdb_id') or source.get('id')),
        title=source.get('tmdb_title') or source.get('title') or payload.match_title or payload.title,
        original_title=source.get('tmdb_original_title') or source.get('original_title') or '',
        year=str(source.get('tmdb_year') or source.get('year') or ''),
        media_type=media_type,
        season=optional_int(source.get('season')),
        episode=optional_int(source.get('episode')),
        category=category,
        confidence=safe_int(confidence),
    )
    result = media.model_dump()
    for key in ('poster', 'backdrop', 'rating', 'overview', 'source'):
        if source.get(key) not in (None, ''):
            result[key] = source.get(key)
    for raw_key, target_key in (
        ('tmdb_poster', 'poster'),
        ('tmdb_backdrop', 'backdrop'),
        ('tmdb_rating', 'rating'),
        ('tmdb_overview', 'overview'),
    ):
        if source.get(raw_key) not in (None, '') and not result.get(target_key):
            result[target_key] = source.get(raw_key)
    return result

def task_response(task: CloudSaveTask, media_object: dict | None = None) -> dict:
    media_object = media_object or {}
    category = media_object.get('category') or '未分类'
    target_dir = task.target_dir or ''
    save_path = f'{target_dir.rstrip("/")}/{category}' if target_dir else category
    status_map = {
        'saving': RESOURCE_STATUS['transferring'],
        'success': RESOURCE_STATUS['success'],
        'failed': RESOURCE_STATUS['failed'],
    }
    return {
        'task_id': task_public_id(task.id),
        'status': task.status,
        'resource_status': status_map.get(task.status, task.status),
        'title': task.title,
        'disk_type': task.disk_type,
        'target_dir': target_dir,
        'category': category,
        'save_path': save_path,
        'message': task.message,
        'media_object': media_object,
    }

def bridge_notification_payload(task: CloudSaveTask, media_object: dict | None = None, raw: dict | None = None, source_item: dict | None = None) -> dict:
    media_object = media_object or {}
    raw = raw or {}
    source_item = source_item or {}
    category = media_object.get('category') or source_item.get('category') or raw.get('category') or '未分类'
    target_dir = task.target_dir or ''
    save_path = f'{target_dir.rstrip("/")}/{category}' if target_dir else category
    display_path = f'/{str(category).strip("/")}' if category else (save_path if str(save_path).startswith('/') else f'/{save_path}')
    title = media_object.get('title') or task.title
    year = media_object.get('year') or raw.get('year') or ''
    media_title = f'{title} ({year})' if year else title
    poster = (
        media_object.get('backdrop')
        or media_object.get('poster')
        or source_item.get('backdrop')
        or source_item.get('poster')
        or raw.get('backdrop')
        or raw.get('poster')
        or raw.get('image')
        or ''
    )
    source_name = (
        source_item.get('source')
        or raw.get('source')
        or raw.get('site')
        or raw.get('provider')
        or raw.get('channel')
        or 'CloudPilot'
    )
    quality = raw.get('quality') or raw.get('resolution') or source_item.get('quality') or source_item.get('resolution') or ''
    size = raw.get('size') or raw.get('volume') or source_item.get('size') or source_item.get('volume') or ''
    seeders = raw.get('seeders') or raw.get('seed') or raw.get('seeder') or source_item.get('seeders') or ''
    lines = [
        f'资源：{task.title}',
        f'媒体：{media_title}',
        f'网盘：{task.disk_type}',
        f'位置：{display_path}',
        f'搜索来源：{source_name}',
    ]
    if quality:
        lines.append(f'质量：{quality}')
    if size:
        lines.append(f'大小：{size}')
    if seeders:
        lines.append(f'做种数：{seeders}')
    lines.append(f'任务：{task_public_id(task.id)}')
    return {
        'title': f'{media_title} 完成转存',
        'text': '\n'.join(lines),
        'image': poster,
        'link': '',
        'source': source_name,
        'save_path': display_path,
        'full_save_path': save_path if str(save_path).startswith('/') else f'/{save_path}',
        'disk_type': task.disk_type,
        'resource_title': task.title,
        'media_title': media_title,
        'task_id': task_public_id(task.id),
    }

def bridge_fallback_notification_payload(media_object: dict | None, failures: list[str], attempted: int) -> dict:
    media_object = media_object or {}
    title = media_object.get('title') or ''
    year = media_object.get('year') or ''
    media_title = f'{title} ({year})' if title and year else (title or '未知媒体')
    joined = '；'.join(failures)
    if 'SHARE_INVALID' in joined or '取消了分享' in joined:
        reason = '夸克分享已失效 / 候选资源全部失败'
    elif failures:
        reason = failures[0].split('：', 1)[-1][:80]
    else:
        reason = '候选资源全部失败'
    text = '\n'.join([
        f'媒体：{media_title}',
        f'原因：{reason}',
        f'已尝试：{attempted} 个候选',
        '后续：MoviePilot 将继续原生下载',
    ])
    return {
        'title': 'CloudPilot 未完成转存，已交给 MoviePilot 兜底下载',
        'text': text,
        'image': media_object.get('backdrop') or media_object.get('poster') or '',
        'media_title': media_title,
        'reason': reason,
        'attempted_candidates': attempted,
    }

def bridge_response(handled: bool, message: str, task: CloudSaveTask | None = None, **extra) -> dict:
    cancel_mp = extra.pop('cancel_mp', handled)
    response = {
        'handled': handled,
        'cancel_mp': bool(cancel_mp),
        'decision': 'accepted' if handled else 'passed',
        'display_status': 'CP 已完成资源转存，MoviePilot 不再重复下载' if handled and cancel_mp else ('CP 转存已执行，MoviePilot 继续下载' if handled else 'CP 未接管，交回 MoviePilot 处理'),
        'suppress_mp_notification': False,
        'message': message,
    }
    if task:
        response.update(task_response(task, extra.get('media_object') or {}))
        if extra.get('notification'):
            response['notification'] = extra.get('notification')
    if extra.get('fallback_notification'):
        response['fallback_notification'] = extra.get('fallback_notification')
    response.update({k: v for k, v in extra.items() if k != 'media_object'})
    return response

def empty_media_object(title: str = '', fallback_cls: dict | None = None, **extra) -> dict:
    fallback_cls = fallback_cls or {}
    media = MediaObject(
        tmdb_id=optional_int(extra.get('tmdb_id')),
        title=title or extra.get('title') or '',
        original_title=extra.get('original_title') or '',
        year=str(extra.get('year') or ''),
        media_type=normalize_media_type_value(extra.get('media_type') or fallback_cls.get('media_type') or ''),
        season=optional_int(extra.get('season')),
        episode=optional_int(extra.get('episode')),
        category=extra.get('category') or fallback_cls.get('category') or '未分类',
        confidence=safe_int(extra.get('confidence') or fallback_cls.get('confidence') or 0),
    )
    return media.model_dump()

def parse_mp_context_to_media_object(data: dict, fallback_title: str = '') -> dict | None:
    if not isinstance(data, dict):
        return None
    media = data.get('media_info') or data.get('media') or data.get('data') or data
    if not isinstance(media, dict):
        return None
    title = media.get('title') or media.get('name') or fallback_title
    if not title:
        return None
    mtype = media.get('type') or media.get('media_type') or media.get('type_name') or ''
    category = media.get('category') or media.get('resource_category') or media.get('cate') or ''
    media_object = empty_media_object(
        title=title,
        tmdb_id=media.get('tmdb_id') or media.get('tmdbid'),
        original_title=media.get('original_title') or media.get('original_name') or '',
        year=media.get('year') or '',
        media_type=mtype,
        season=media.get('season'),
        episode=media.get('episode'),
        category=category or '未分类',
        confidence=95 if media.get('tmdb_id') or media.get('tmdbid') else 75,
    )
    media_object.update({
        'source': 'moviepilot',
        'poster': media.get('poster_path') or '',
        'backdrop': media.get('backdrop_path') or '',
        'rating': media.get('vote_average') or 0,
        'overview': media.get('overview') or '',
    })
    return media_object

async def recognize_by_moviepilot(session: Session, user: User, title: str, subtitle: str = '') -> dict | None:
    base = get_setting(session, user.id, 'moviepilot_base_url', '').strip().rstrip('/')
    token = get_setting(session, user.id, 'moviepilot_api_token', '').strip()
    if not base or not token:
        return None
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(
            f'{base}/api/v1/media/recognize2',
            params={'token': token, 'title': title, 'subtitle': subtitle or ''},
        )
        if r.status_code >= 400:
            raise RuntimeError(f'MoviePilot 识别失败：HTTP {r.status_code} {r.text[:160]}')
        return parse_mp_context_to_media_object(r.json(), title)

async def recognize_by_tmdb(session: Session, user: User, title: str, fallback: dict | None = None) -> dict | None:
    tmdb_key = get_setting(session, user.id, 'tmdb_api_key', '')
    if not tmdb_key:
        return None
    best = await TMDBClient(tmdb_key).search_best(title)
    if not best:
        return None
    media = empty_media_object(
        title=best.get('tmdb_title') or title,
        tmdb_id=best.get('tmdb_id'),
        original_title=best.get('tmdb_original_title') or '',
        year=best.get('tmdb_year') or '',
        media_type=best.get('media_type') or best.get('media_type_cn') or '',
        category=best.get('category') or (fallback or {}).get('category') or '未分类',
        confidence=best.get('confidence') or 0,
    )
    media.update({
        'poster': best.get('tmdb_poster') or '',
        'backdrop': best.get('tmdb_backdrop') or '',
        'rating': best.get('tmdb_rating') or 0,
        'overview': best.get('tmdb_overview') or '',
    })
    return media

async def enrich_media_artwork_by_tmdb_id(session: Session, user: User, media: dict, tmdb_id, media_type: str = '') -> dict:
    if not isinstance(media, dict) or not tmdb_id:
        return media
    tmdb_key = get_setting(session, user.id, 'tmdb_api_key', '')
    if not tmdb_key:
        return media
    normalized_type = normalize_media_type_value(media_type or media.get('media_type') or '')
    tmdb_type = 'tv' if normalized_type in ('tv', '电视剧') else 'movie'
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            r = await client.get(
                f'https://api.themoviedb.org/3/{tmdb_type}/{tmdb_id}',
                params={'api_key': tmdb_key, 'language': 'zh-CN'},
            )
        if r.status_code != 200:
            return media
        data = r.json()
        title = data.get('title') or data.get('name') or ''
        original_title = data.get('original_title') or data.get('original_name') or ''
        date_text = data.get('release_date') or data.get('first_air_date') or ''
        if title:
            media['title'] = title
        if original_title:
            media['original_title'] = original_title
        if date_text:
            media['year'] = date_text[:4]
        media['tmdb_id'] = optional_int(tmdb_id)
        media['media_type'] = 'tv' if tmdb_type == 'tv' else 'movie'
        if not media.get('poster'):
            media['poster'] = tmdb_image(data.get('poster_path'))
        if not media.get('backdrop'):
            media['backdrop'] = tmdb_image(data.get('backdrop_path'))
        if not media.get('overview'):
            media['overview'] = data.get('overview') or ''
        if not media.get('rating'):
            media['rating'] = data.get('vote_average') or 0
        if not media.get('title'):
            media['title'] = data.get('title') or data.get('name') or ''
    except Exception:
        return media
    return media

async def recognize_media_object(session: Session, user: User, title: str, subtitle: str = '', fallback: dict | None = None) -> dict:
    fallback = fallback or classify_resource(title=title, note=subtitle or '', source='')
    use_mp = (get_setting(session, user.id, 'use_moviepilot_recognition', 'false') or '').strip().lower() == 'true'
    provider = 'moviepilot' if use_mp else (get_setting(session, user.id, 'recognition_provider', 'tmdb') or 'tmdb').strip().lower()
    errors = []
    if provider == 'moviepilot':
        try:
            media = await recognize_by_moviepilot(session, user, title, subtitle)
            if media:
                if media.get('category') == '未分类' and fallback.get('category'):
                    media['category'] = fallback.get('category')
                return media
        except Exception as e:
            errors.append(str(e))
        media = empty_media_object(title=title, fallback_cls=fallback)
        media['source'] = 'moviepilot'
        media['recognition_error'] = 'MoviePilot 未返回可用媒体信息' if not errors else ' | '.join(errors[-2:])
        return media
    try:
        media = await recognize_by_tmdb(session, user, title, fallback)
        if media:
            return media
    except Exception as e:
        errors.append(str(e))
    media = empty_media_object(title=title, fallback_cls=fallback)
    if errors:
        media['recognition_error'] = ' | '.join(errors[-2:])
    return media

def task_raw_json(task: CloudSaveTask) -> dict:
    try:
        return json.loads(task.raw_json or '{}')
    except Exception:
        return {}

def unified_save_task(task: CloudSaveTask) -> dict:
    raw = task_raw_json(task)
    media_object = raw.get('media_object') if isinstance(raw, dict) else {}
    response = task_response(task, media_object if isinstance(media_object, dict) else {})
    return {
        **response,
        'id': task_public_id(task.id),
        'kind': 'resource',
        'decision': 'accepted',
        'display_status': '已接管' if task.status == 'success' else ('转存失败' if task.status == 'failed' else '转存中'),
        'media_status': 'WAITING_MOVIEPILOT' if task.status == 'success' else '',
        'share_code': task.share_code,
        'target_dir': task.target_dir,
        'raw_json': task.raw_json,
        'created_at': task.created_at,
        'updated_at': task.updated_at,
    }

def unified_bridge_log(log: MPBridgeLog) -> dict:
    response = {}
    try:
        response = json.loads(log.response_json or '{}')
    except Exception:
        response = {}
    media_object = response.get('media_object') if isinstance(response, dict) else {}
    return {
        'id': log.task_id or f'mp_log_{log.id}',
        'kind': 'bridge',
        'task_id': log.task_id or f'mp_log_{log.id}',
        'title': log.title,
        'disk_type': log.disk_type,
        'status': 'success' if log.handled else 'passed',
        'resource_status': response.get('resource_status') or RESOURCE_STATUS['passed'],
        'media_status': '',
        'decision': response.get('decision') or ('accepted' if log.handled else 'passed'),
        'display_status': response.get('display_status') or ('已接管' if log.handled else '未接管，已放行 MoviePilot'),
        'message': log.message,
        'media_object': media_object if isinstance(media_object, dict) else {},
        'origin': log.origin,
        'elapsed_ms': log.elapsed_ms,
        'created_at': log.created_at,
        'updated_at': log.created_at,
    }

def normalize_title(text: str) -> str:
    import re
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', str(text or '')).lower()

def get_mp_user(
    x_cloudpilot_key: str = Header(default=''),
    authorization: str = Header(default=''),
    session: Session = Depends(get_session)
) -> User:
    user = session.exec(select(User).where(User.username == app_settings.admin_user)).first()
    if not user:
        raise HTTPException(status_code=401, detail='CloudPilot admin user not initialized')
    expected = get_setting(session, user.id, 'mp_api_key', '')
    supplied = x_cloudpilot_key or ''
    if not supplied and authorization.lower().startswith('bearer '):
        supplied = authorization.split(' ', 1)[1].strip()
    if not expected or supplied != expected:
        raise HTTPException(status_code=401, detail='Invalid CloudPilot bridge key')
    return user

def is_drive_configured(session: Session, user_id: int, disk: str) -> bool:
    disk=(disk or '').lower()
    return bool(
        get_setting(session,user_id,f'{disk}_target_dir','').strip()
        and (
            get_setting(session,user_id,f'{disk}_cookie','').strip()
            or get_setting(session,user_id,f'{disk}_token','').strip()
        )
    )

def choose_mp_candidates(results: list[dict], payload: MPDecisionSearchRequest, session: Session, user: User, limit: int = 5) -> list[dict]:
    query = normalize_title(payload.title)
    year = str(payload.year or '').strip()
    scored = []
    for item in results:
        disk = (item.get('disk_type') or '').lower()
        if not is_drive_configured(session, user.id, disk):
            continue
        title = item.get('title') or item.get('raw',{}).get('title') or item.get('raw',{}).get('note') or ''
        note = item.get('raw',{}).get('note') or ''
        haystack = normalize_title(f'{title} {note}')
        if not query or query not in haystack:
            continue
        score = 700
        if normalize_title(title) == query:
            score += 300
        if year and year in f'{title} {note}':
            score += 100
        scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:max(1, limit)]]

def choose_mp_candidate(results: list[dict], payload: MPDecisionSearchRequest, session: Session, user: User) -> dict | None:
    candidates = choose_mp_candidates(results, payload, session, user, limit=1)
    return candidates[0] if candidates else None

def mp_candidate_public_item(item: dict, payload: MPDecisionSearchRequest, media_object: dict | None = None, index: int = 0, total: int = 0) -> dict:
    raw = item.get('raw') or {}
    disk = (item.get('disk_type') or raw.get('disk_type') or raw.get('disk') or '').lower()
    title = item.get('title') or raw.get('title') or raw.get('note') or payload.title
    source_name = (
        item.get('source')
        or raw.get('source')
        or raw.get('site')
        or raw.get('provider')
        or raw.get('channel')
        or 'CloudPilot'
    )
    size = item.get('size') or raw.get('size') or raw.get('volume') or ''
    quality = item.get('quality') or raw.get('quality') or raw.get('resolution') or ''
    seeders = raw.get('seeders') or raw.get('seed') or raw.get('seeder') or item.get('seeders') or 0
    url = item.get('url') or raw.get('url') or raw.get('link') or raw.get('share_url') or ''
    password = item.get('password') or raw.get('password') or raw.get('pwd') or raw.get('code') or ''
    public_item = {
        **item,
        'index': index,
        'total': total,
        'title': title,
        'disk_type': disk,
        'source': source_name,
        'size': size,
        'quality': quality,
        'seeders': seeders,
        'url': url,
        'password': password,
        'media_type': payload.media_type or item.get('media_type') or '',
        'category': (media_object or {}).get('category') or item.get('category') or '',
        'year': payload.year or item.get('year') or '',
        'tmdb_id': payload.tmdb_id or item.get('tmdb_id'),
        'media_object': media_object or item.get('media_object') or {},
    }
    public_item['raw'] = {
        **raw,
        'source': source_name,
        'size': size,
        'quality': quality,
        'seeders': seeders,
        'match_title': payload.title,
        'candidate_index': index,
        'candidate_total': total,
    }
    return public_item

def record_mp_bridge_log(
    session: Session,
    user: User,
    payload: MPDecisionSearchRequest,
    response: dict,
    action: str,
    started_at: datetime,
):
    elapsed_ms = int((datetime.utcnow() - started_at).total_seconds() * 1000)
    log = MPBridgeLog(
        owner_id=user.id,
        origin=payload.origin or '',
        title=payload.title or '',
        action=action,
        handled=bool(response.get('handled')),
        message=str(response.get('message') or ''),
        task_id=str(response.get('task_id') or ''),
        disk_type=str(response.get('disk_type') or ''),
        elapsed_ms=elapsed_ms,
        request_json=payload.model_dump_json(),
        response_json=json.dumps(response, ensure_ascii=False),
    )
    session.add(log)
    session.commit()
    return response

async def create_save_task_from_item(payload: SaveRequest, user: User, session: Session):
    disk=(payload.disk_type or 'unknown').lower()
    target=payload.target_dir or get_setting(session,user.id,f'{disk}_target_dir','')
    raw = dict(payload.raw or {})
    cls = classify_resource(
        title=payload.title,
        note=raw.get('note') or raw.get('title') or '',
        source=raw.get('source') or ''
    )
    media_object = build_media_object(payload, raw, cls)
    if not payload.media_object and not raw.get('media_object'):
        media_object = await recognize_media_object(
            session,
            user,
            payload.match_title or payload.title,
            fallback=cls,
        )
    raw['media_object'] = media_object
    raw['category'] = media_object.get('category') or raw.get('category') or '未分类'
    task=CloudSaveTask(owner_id=user.id,title=payload.title,disk_type=disk,share_url=payload.share_url,share_code=payload.share_code,target_dir=target,status='saving',raw_json=json.dumps(raw,ensure_ascii=False))
    session.add(task); session.commit(); session.refresh(task)
    adapter=create_adapter(disk, cookie=get_setting(session,user.id,f'{disk}_cookie',''), token=get_setting(session,user.id,f'{disk}_token',''), target_dir=target)
    category = media_object.get('category') or '未分类'
    match_title=payload.match_title or raw.get('match_title') or payload.title
    result=await adapter.save_share(payload.share_url,payload.share_code,target,category=category,match_title=match_title)
    task.status='success' if result.ok else 'failed'; task.message=result.message; task.updated_at=datetime.utcnow(); session.add(task); session.commit(); session.refresh(task)
    notify_keys = [
        'notify_webhook',
        'wechat_enabled',
        'wechat_corpid',
        'wechat_app_secret',
        'wechat_app_id',
        'wechat_proxy',
        'wechat_to_user',
    ]
    notify_cfg = {k: get_setting(session, user.id, k, '') for k in notify_keys}
    if notify_cfg.get('notify_webhook') or notify_cfg.get('wechat_enabled'):
        if task.status == 'success':
            title = 'CloudPilot 已接管资源获取'
            content = f'{task.title}\n任务：{task_public_id(task.id)}\n状态：已成功转存，等待 MoviePilot 处理媒体\n网盘：{task.disk_type}\n归类：{category}\n{task.message}'
        else:
            title = 'CloudPilot 未接管资源获取'
            content = f'{task.title}\n任务：{task_public_id(task.id)}\n状态：转存失败，已放行 MoviePilot 继续原流程\n网盘：{task.disk_type}\n{task.message}'
        await send_notification(notify_cfg, title, content)
    return task
@app.on_event('startup')
def startup(): init_db()
@app.post('/api/auth/login')
def login(username: str = Form(...), password: str = Form(...), session: Session = Depends(get_session)):
    user=session.exec(select(User).where(User.username==username)).first()
    if not user or not verify_password(password,user.password_hash): raise HTTPException(status_code=401, detail='用户名或密码错误')
    return {'access_token':create_token(user.username),'token_type':'bearer','user':user_response(user)}
@app.get('/api/me')
def me(user: User = Depends(current_user)): return user_response(user)
@app.get('/api/profile')
def profile(user: User = Depends(current_user)): return user_response(user)
@app.post('/api/profile')
def update_profile(payload: ProfileUpdateRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    username = (payload.username or user.username).strip()
    if not username:
        raise HTTPException(status_code=400, detail='用户名不能为空')
    exists = session.exec(select(User).where(User.username == username, User.id != user.id)).first()
    if exists:
        raise HTTPException(status_code=400, detail='用户名已被使用')
    user.username = username
    user.updated_at = datetime.utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return {'ok': True, 'user': user_response(user), 'access_token': create_token(user.username)}
@app.post('/api/profile/password')
def update_password(payload: PasswordUpdateRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(status_code=400, detail='旧密码不正确')
    validate_password_strength(payload.new_password)
    user.password_hash = hash_password(payload.new_password)
    user.updated_at = datetime.utcnow()
    session.add(user)
    session.commit()
    return {'ok': True}
@app.post('/api/profile/avatar')
async def upload_avatar(file: UploadFile = File(...), user: User=Depends(current_user), session: Session=Depends(get_session)):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail='头像文件为空')
    if len(content) > 1024 * 1024:
        raise HTTPException(status_code=400, detail='头像不能超过 1MB')
    mime = file.content_type or 'image/png'
    if not mime.startswith('image/'):
        raise HTTPException(status_code=400, detail='请上传图片文件')
    user.avatar = f'data:{mime};base64,{base64.b64encode(content).decode("ascii")}'
    user.updated_at = datetime.utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return {'ok': True, 'user': user_response(user)}
@app.get('/api/users')
def list_users(_: User = Depends(admin_user), session: Session = Depends(get_session)): return [user_response(item) for item in session.exec(select(User)).all()]
@app.post('/api/users')
def create_user(username: str, password: str, is_admin: bool=False, _: User=Depends(admin_user), session: Session=Depends(get_session)):
    if session.exec(select(User).where(User.username==username)).first(): raise HTTPException(status_code=400, detail='用户已存在')
    session.add(User(username=username,password_hash=hash_password(password),is_admin=is_admin)); session.commit(); return {'ok':True}
@app.get('/api/settings')
def read_settings(user: User=Depends(current_user), session: Session=Depends(get_session)): return {r.key:r.value for r in session.exec(select(Setting).where(Setting.owner_id==user.id)).all()}
@app.post('/api/settings')
def write_settings(data: dict, user: User=Depends(current_user), session: Session=Depends(get_session)):
    for k,v in data.items(): set_setting(session,user.id,k,str(v or ''))
    return {'ok':True}

def bridge_status_data(user: User, session: Session) -> dict:
    logs = session.exec(
        select(MPBridgeLog)
        .where(MPBridgeLog.owner_id == user.id)
        .order_by(MPBridgeLog.id.desc())
        .limit(200)
    ).all()
    recent = logs[0] if logs else None
    recent_request = bridge_log_request(recent)
    recent_mode = recent_request.get('bridge_mode')
    mode = recent_mode if recent_mode in ('cp_first', 'hybrid', 'mp_first') else bridge_mode(session, user.id)
    safety = bridge_safety_config(session, user.id)
    recent_safety = recent_request.get('safety') if isinstance(recent_request.get('safety'), dict) else {}
    for key in ('fallback_on_error', 'fallback_on_timeout', 'cancel_only_on_success'):
        if key in recent_safety:
            safety[key] = bool(recent_safety.get(key))
    handled = sum(1 for item in logs if item.handled)
    passed = sum(1 for item in logs if not item.handled and 'error' not in (item.action or '') and 'failed' not in (item.action or ''))
    failed = len(logs) - handled - passed
    return {
        'enabled': True,
        'mode': mode,
        'mode_label': bridge_mode_label(mode),
        'controlled_by': 'moviepilot_plugin',
        'hook': 'ResourceSelection + ResourceDownload',
        'forbidden_hooks': ['SearchChain'],
        'safety': safety,
        'cloudpilot_url': get_setting(session, user.id, 'cloudpilot_public_url', '') or '',
        'api_key_configured': bool(get_setting(session, user.id, 'mp_api_key', '')),
        'stats': {
            'total': len(logs),
            'handled': handled,
            'passed': passed,
            'failed': failed,
        },
        'recent': {
            'title': recent.title,
            'action': recent.action,
            'message': recent.message,
            'created_at': recent.created_at,
            'elapsed_ms': recent.elapsed_ms,
        } if recent else None,
    }

@app.get('/api/mp/bridge/status')
def mp_bridge_status(user: User=Depends(current_user), session: Session=Depends(get_session)):
    return bridge_status_data(user, session)

@app.post('/api/mp/bridge/test')
async def mp_bridge_test(payload: MPDecisionSearchRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    payload.origin = payload.origin or 'cp-ui-test'
    return await handle_mp_decision(payload, user, session, stage='download')

def media_server_config(session: Session, user_id: int, override: dict | None = None) -> dict:
    override = override or {}
    return {
        'enabled': str(override.get('enabled', get_setting(session, user_id, 'mediaserver_enabled', 'true'))).lower() != 'false',
        'name': override.get('name') or get_setting(session, user_id, 'mediaserver_name', 'FnOS'),
        'type': (override.get('type') or get_setting(session, user_id, 'mediaserver_type', 'trimemedia')).lower(),
        'host': override.get('host') or get_setting(session, user_id, 'trimemedia_host', ''),
        'username': override.get('username') or get_setting(session, user_id, 'trimemedia_username', ''),
        'password': override.get('password') or get_setting(session, user_id, 'trimemedia_password', ''),
        'play_host': override.get('play_host') or get_setting(session, user_id, 'trimemedia_play_host', ''),
    }

async def trimemedia_overview(config: dict, include_latest: bool = False) -> dict:
    if not config.get('enabled'):
        return {'ok': False, 'message': '媒体服务器未启用', 'config': {'name': config.get('name'), 'type': config.get('type')}}
    if config.get('type') != 'trimemedia':
        return {'ok': False, 'message': '当前仅接入飞牛影视', 'config': {'name': config.get('name'), 'type': config.get('type')}}
    client = await with_trimemedia(config)
    try:
        statistic = await client.mdb_sum()
        libraries = await client.libraries()
        data = {
            'ok': True,
            'message': '连接成功',
            'server': {
                'name': config.get('name') or 'FnOS',
                'type': 'trimemedia',
                'host': client.host,
                'play_host': client.play_host or '',
                'version': {
                    'frontend': client.version.frontend,
                    'backend': client.version.backend,
                },
                'user': {
                    'username': client.user.get('username') or config.get('username') or '',
                    'is_admin': int(client.user.get('is_admin') or 0) == 1,
                },
            },
            'statistic': {
                'movie': int(statistic.get('movie') or 0),
                'tv': int(statistic.get('tv') or 0),
                'video': int(statistic.get('video') or 0),
                'favorite': int(statistic.get('favorite') or 0),
                'total': int(statistic.get('total') or 0),
            },
            'libraries': libraries,
        }
        if include_latest:
            data['latest'] = await client.latest(12)
        return data
    finally:
        await client.logout()
        await client.close()

@app.post('/api/media-servers/test')
async def test_media_server(payload: MediaServerConfigRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    config = media_server_config(session, user.id, payload.model_dump())
    try:
        return await trimemedia_overview(config)
    except Exception as e:
        return {'ok': False, 'message': str(e)}

@app.get('/api/media-servers/overview')
async def media_server_overview(user: User=Depends(current_user), session: Session=Depends(get_session)):
    config = media_server_config(session, user.id)
    try:
        return await trimemedia_overview(config, include_latest=True)
    except Exception as e:
        return {'ok': False, 'message': str(e), 'libraries': [], 'latest': []}

@app.get('/api/media-servers/libraries')
async def media_server_libraries(user: User=Depends(current_user), session: Session=Depends(get_session)):
    data = await media_server_overview(user, session)
    return data.get('libraries') or []

@app.get('/api/cloud-drives')
def cloud_drives(): return {'supported': sorted(set(ADAPTERS.keys()))}
@app.post('/api/share/preview')
async def share_preview(payload: SharePreviewRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    disk=(payload.disk_type or 'unknown').lower()
    adapter=create_adapter(disk, cookie=get_setting(session,user.id,f'{disk}_cookie',''), token=get_setting(session,user.id,f'{disk}_token',''), target_dir=get_setting(session,user.id,f'{disk}_target_dir',''))
    return await adapter.preview_share(payload.share_url,payload.share_code,payload.match_title)
@app.get('/api/search')
async def search(keyword: str, user: User=Depends(current_user), session: Session=Depends(get_session)):
    provider=PanSouProvider(get_setting(session,user.id,'pansou_base_url',''))
    results=await provider.search(keyword)

    similar_media=[]
    recognized_media = await recognize_media_object(session, user, keyword)
    provider_name = media_data_provider(session, user)
    use_mp_recognition = provider_name == 'moviepilot'
    tmdb_key=get_setting(session,user.id,'tmdb_api_key','')
    if use_mp_recognition and recognized_media.get('tmdb_id'):
        similar_media=[{
            'tmdb_id': recognized_media.get('tmdb_id'),
            'title': recognized_media.get('title') or keyword,
            'original_title': recognized_media.get('original_title') or '',
            'year': recognized_media.get('year') or '',
            'media_type': recognized_media.get('media_type') or '',
            'poster': recognized_media.get('poster') or '',
            'backdrop': recognized_media.get('backdrop') or '',
            'rating': recognized_media.get('rating') or 0,
            'overview': recognized_media.get('overview') or '',
            'category': recognized_media.get('category') or '未分类',
        }]
    if tmdb_key and not use_mp_recognition:
        tmdb=TMDBClient(tmdb_key)
        try:
            similar_media=await tmdb.search_related(keyword)
        except Exception:
            similar_media=[]
    if tmdb_key and results and not use_mp_recognition:
        cache={}
        for item in results[:20]:
            title=item.get('title') or item.get('raw',{}).get('note') or keyword
            key=keyword
            if key not in cache:
                try:
                    cache[key]=await tmdb.search_best(keyword)
                except Exception:
                    cache[key]=None
            if cache[key]:
                item['tmdb']=cache[key]
                item['media_type']=cache[key].get('media_type_cn') or cache[key].get('media_type') or item.get('media_type')
                item['category']=cache[key].get('category') or item.get('category')
                item['confidence']=cache[key].get('confidence') or item.get('confidence')
                item['poster']=cache[key].get('tmdb_poster','')
                item['year']=cache[key].get('tmdb_year','')
                item['rating']=cache[key].get('tmdb_rating',0)
                item['overview']=cache[key].get('tmdb_overview','')
                item['tmdb_title']=cache[key].get('tmdb_title','')
            if recognized_media:
                item['media_object'] = recognized_media
                item['media_type'] = recognized_media.get('media_type') or item.get('media_type')
                item['category'] = recognized_media.get('category') or item.get('category')
                item['confidence'] = recognized_media.get('confidence') or item.get('confidence')
    if recognized_media:
        for item in results:
            item.setdefault('media_object', recognized_media)
            item.setdefault('media_type', recognized_media.get('media_type') or '')
            item.setdefault('category', recognized_media.get('category') or '未分类')
            item.setdefault('confidence', recognized_media.get('confidence') or 0)
            item.setdefault('tmdb_id', recognized_media.get('tmdb_id'))
            item.setdefault('tmdb_title', recognized_media.get('title') or '')
            item.setdefault('year', recognized_media.get('year') or '')
            item.setdefault('poster', recognized_media.get('poster') or '')
            item.setdefault('backdrop', recognized_media.get('backdrop') or '')
            item.setdefault('rating', recognized_media.get('rating') or 0)
            item.setdefault('overview', recognized_media.get('overview') or '')

    session.add(CloudSearchHistory(owner_id=user.id,keyword=keyword,result_count=len(results))); session.commit()
    return {'keyword':keyword,'count':len(results),'items':results,'similar_media':similar_media,'media_object':recognized_media}

@app.post('/api/media/recognize')
async def media_recognize(payload: MediaRecognizeRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    fallback = classify_resource(title=payload.title, note=payload.subtitle or '', source='')
    media = await recognize_media_object(session, user, payload.title, payload.subtitle, fallback=fallback)
    for key in ('tmdb_id', 'year', 'media_type', 'season', 'episode'):
        value = getattr(payload, key)
        if value not in (None, '') and not media.get(key):
            media[key] = value
    if payload.tmdb_id:
        media = await enrich_media_artwork_by_tmdb_id(session, user, media, payload.tmdb_id, payload.media_type)
    provider = 'moviepilot' if (get_setting(session, user.id, 'use_moviepilot_recognition', 'false') or '').strip().lower() == 'true' else (get_setting(session, user.id, 'recognition_provider', 'tmdb') or 'tmdb')
    return {'ok': True, 'provider': provider, 'media_object': media}

async def mp_payload_media_object(payload: MPDecisionSearchRequest, user: User, session: Session, candidate: dict | None = None) -> dict:
    raw = (candidate or {}).get('raw') or {}
    media = await recognize_media_object(
        session,
        user,
        payload.title,
        fallback=classify_resource(title=payload.title, note=raw.get('note') or raw.get('title') or '', source=raw.get('source') or '')
    )
    if payload.tmdb_id:
        media['tmdb_id'] = payload.tmdb_id
    if payload.year and not media.get('year'):
        media['year'] = payload.year
    if payload.media_type and not media.get('media_type'):
        media['media_type'] = normalize_media_type_value(payload.media_type)
    if payload.season and not media.get('season'):
        media['season'] = payload.season
    if payload.episodes and not media.get('episode'):
        media['episode'] = payload.episodes[0]
    return await enrich_media_artwork_by_tmdb_id(session, user, media, payload.tmdb_id, payload.media_type)

async def save_mp_candidate(
    payload: MPDecisionSearchRequest,
    candidate: dict,
    user: User,
    session: Session,
    media_object: dict | None = None,
):
    raw = candidate.get('raw') or {}
    media_object = media_object or await mp_payload_media_object(payload, user, session, candidate)
    disk = (candidate.get('disk_type') or raw.get('disk_type') or '').lower()
    save_payload = SaveRequest(
        title=candidate.get('title') or raw.get('title') or raw.get('note') or payload.title,
        disk_type=disk,
        share_url=candidate.get('url') or raw.get('url') or raw.get('link') or raw.get('share_url') or '',
        share_code=candidate.get('password') or raw.get('password') or raw.get('pwd') or raw.get('code') or '',
        media_type=payload.media_type or candidate.get('media_type') or '',
        category=media_object.get('category') or candidate.get('category') or '',
        match_title=payload.title,
        raw={**raw, 'mp': payload.model_dump(), 'match_title': payload.title, 'media_object': dict(media_object)},
        media_object=dict(media_object),
    )
    if not save_payload.share_url:
        raise ValueError('缺少分享链接')
    task = await create_save_task_from_item(save_payload, user, session)
    return task, media_object, raw

@app.post('/api/mp/resources/search')
async def mp_resources_search(payload: MPDecisionSearchRequest, user: User=Depends(get_mp_user), session: Session=Depends(get_session)):
    started_at = datetime.utcnow()
    keyword = (payload.title or '').strip()
    mode = request_bridge_mode(payload, session, user.id)
    if not keyword:
        return record_mp_bridge_log(session, user, payload, {'handled': False, 'items': [], 'message': '缺少标题'}, 'selection-skip-empty-title', started_at)
    if mode != 'cp_first':
        return record_mp_bridge_log(session, user, payload, {'handled': False, 'items': [], 'message': f'{bridge_mode_label(mode)} 不替换 MoviePilot 资源列表'}, 'selection-pass-mode', started_at)
    provider = PanSouProvider(get_setting(session, user.id, 'pansou_base_url', ''))
    try:
        results = await provider.search(keyword)
    except Exception as e:
        return record_mp_bridge_log(session, user, payload, {'handled': False, 'items': [], 'message': f'CloudPilot 搜索失败：{e}'}, 'selection-search-error', started_at)
    candidates = choose_mp_candidates(results, payload, session, user, limit=8)
    if not candidates:
        return record_mp_bridge_log(session, user, payload, {'handled': False, 'items': [], 'message': 'CloudPilot 未找到可转存资源'}, 'selection-no-candidate', started_at)
    media_object = await mp_payload_media_object(payload, user, session, candidates[0])
    items = [
        mp_candidate_public_item(item, payload, media_object=media_object, index=index, total=len(candidates))
        for index, item in enumerate(candidates, start=1)
    ]
    return record_mp_bridge_log(
        session,
        user,
        payload,
        {
            'handled': True,
            'items': items,
            'count': len(items),
            'media_object': media_object,
            'message': f'CloudPilot 找到 {len(items)} 条可转存资源，已替换 MoviePilot 资源列表',
        },
        'selection-handled',
        started_at,
    )

@app.post('/api/mp/resources/transfer')
async def mp_resource_transfer(payload: MPResourceTransferRequest, user: User=Depends(get_mp_user), session: Session=Depends(get_session)):
    started_at = datetime.utcnow()
    mode = request_bridge_mode(payload, session, user.id)
    candidate = payload.candidate or {}
    if mode == 'mp_first':
        return record_mp_bridge_log(session, user, payload, bridge_response(False, 'MP 优先模式：CloudPilot 不介入', mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False), 'selected-mp-first', started_at)
    if not candidate:
        return record_mp_bridge_log(session, user, payload, bridge_response(False, '缺少 CloudPilot 候选资源，已交回 MoviePilot', mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False), 'selected-missing-candidate', started_at)
    try:
        media_object = await mp_payload_media_object(payload, user, session, candidate)
        task, media_object, raw = await save_mp_candidate(payload, candidate, user, session, media_object)
        if task.status != 'success':
            failures = [f'{candidate.get("title") or payload.title}：{task.message or "转存失败"}']
            return record_mp_bridge_log(
                session,
                user,
                payload,
                bridge_response(False, f'CloudPilot 指定资源转存失败：{task.message or "转存失败"}', task, media_object=media_object, fallback_notification=bridge_fallback_notification_payload(media_object, failures, 1), mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False, attempted_candidates=1, skipped_candidates=failures),
                'selected-save-failed',
                started_at,
            )
        category = media_object.get('category') or '未分类'
        target_dir = task.target_dir or ''
        save_path = f'{target_dir.rstrip("/")}/{category}' if target_dir else category
        notification = bridge_notification_payload(task, media_object=media_object, raw=raw, source_item=candidate)
        cancel_mp = mode == 'cp_first'
        return record_mp_bridge_log(
            session,
            user,
            payload,
            bridge_response(True, f'CloudPilot 已转存到{task.disk_type}网盘：{save_path}', task, media_object=media_object, notification=notification, mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=cancel_mp, display_status='CP 已完成资源转存，MoviePilot 不再重复下载' if cancel_mp else '并行双轨完成：CP 已转存，MoviePilot 继续原生下载', attempted_candidates=1, skipped_candidates=[]),
            'selected-handled' if cancel_mp else 'selected-hybrid-handled',
            started_at,
        )
    except Exception as e:
        media_object = await mp_payload_media_object(payload, user, session, candidate)
        failures = [f'{candidate.get("title") or payload.title}：{e}']
        return record_mp_bridge_log(
            session,
            user,
            payload,
            bridge_response(False, f'CloudPilot 指定资源转存异常：{e}', media_object=media_object, fallback_notification=bridge_fallback_notification_payload(media_object, failures, 1), mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False, attempted_candidates=1, skipped_candidates=failures),
            'selected-error',
            started_at,
        )

async def handle_mp_decision(payload: MPDecisionSearchRequest, user: User, session: Session, stage: str = 'download'):
    started_at = datetime.utcnow()
    keyword=(payload.title or '').strip()
    action_prefix = 'download' if stage == 'download' else 'search'
    stage_label = '下载前' if stage == 'download' else '搜索前'
    mode = request_bridge_mode(payload, session, user.id)
    safety = request_bridge_safety(payload, session, user.id)
    if not keyword:
        return record_mp_bridge_log(session, user, payload, bridge_response(False, f'缺少标题，已放行 MoviePilot', mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False), f'{action_prefix}-skip-empty-title', started_at)
    if mode == 'mp_first':
        return record_mp_bridge_log(
            session,
            user,
            payload,
            bridge_response(False, 'MP 优先模式：CloudPilot 不介入，MoviePilot 按原生流程下载', mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False),
            f'{action_prefix}-mp-first',
            started_at
        )
    provider=PanSouProvider(get_setting(session,user.id,'pansou_base_url',''))
    try:
        results=await provider.search(keyword)
    except Exception as e:
        msg = f'CloudPilot 搜索失败，已放行 MoviePilot：{e}' if safety.get('fallback_on_error') else f'CloudPilot 搜索失败：{e}'
        return record_mp_bridge_log(session, user, payload, bridge_response(False, msg, mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False), f'{action_prefix}-search-error', started_at)
    candidates=choose_mp_candidates(results, payload, session, user, limit=5)
    if not candidates:
        return record_mp_bridge_log(session, user, payload, bridge_response(False, f'CloudPilot 未找到可转存资源，已放行 MoviePilot {stage_label}流程', mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False), f'{action_prefix}-pass-no-candidate', started_at)
    first_raw=(candidates[0].get('raw') or {}) if candidates else {}
    recognized_media = await recognize_media_object(
        session,
        user,
        payload.title,
        fallback=classify_resource(title=payload.title, note=first_raw.get('note') or '', source=first_raw.get('source') or '')
    )
    if payload.tmdb_id:
        recognized_media['tmdb_id'] = payload.tmdb_id
    if payload.year and not recognized_media.get('year'):
        recognized_media['year'] = payload.year
    if payload.media_type and not recognized_media.get('media_type'):
        recognized_media['media_type'] = normalize_media_type_value(payload.media_type)
    if payload.season and not recognized_media.get('season'):
        recognized_media['season'] = payload.season
    if payload.episodes and not recognized_media.get('episode'):
        recognized_media['episode'] = payload.episodes[0]
    recognized_media = await enrich_media_artwork_by_tmdb_id(session, user, recognized_media, payload.tmdb_id, payload.media_type)
    failures = []
    last_task = None
    last_media_object = recognized_media
    for index, item in enumerate(candidates, start=1):
        disk=(item.get('disk_type') or '').lower()
        raw=item.get('raw') or {}
        save_payload=SaveRequest(
            title=item.get('title') or payload.title,
            disk_type=disk,
            share_url=item.get('url') or raw.get('url') or raw.get('link') or raw.get('share_url') or '',
            share_code=item.get('password') or raw.get('password') or raw.get('pwd') or raw.get('code') or '',
            media_type=payload.media_type or item.get('media_type') or '',
            category=recognized_media.get('category') or item.get('category') or '',
            match_title=payload.title,
            raw={**raw, 'mp': payload.model_dump(), 'match_title': payload.title, 'media_object': dict(recognized_media), 'candidate_index': index, 'candidate_total': len(candidates)},
            media_object=dict(recognized_media),
        )
        item_title = item.get('title') or raw.get('title') or raw.get('note') or payload.title
        if not save_payload.share_url:
            failures.append(f'{item_title}：缺少分享链接')
            continue
        task=await create_save_task_from_item(save_payload, user, session)
        last_task = task
        task_raw = json.loads(task.raw_json or '{}') if task.raw_json else {}
        media_object = task_raw.get('media_object') if isinstance(task_raw, dict) else {}
        last_media_object = media_object if isinstance(media_object, dict) else recognized_media
        if task.status != 'success':
            failures.append(f'{item_title}：{task.message or "转存失败"}')
            continue
        category = last_media_object.get('category') or '未分类'
        target_dir = task.target_dir or ''
        save_path = f'{target_dir.rstrip("/")}/{category}' if target_dir else category
        success_message = f'CloudPilot 已转存到{task.disk_type}网盘：{save_path}'
        if failures:
            success_message = f'{success_message}（已跳过 {len(failures)} 个失效候选）'
        notification = bridge_notification_payload(task, media_object=last_media_object, raw=raw, source_item=item)
        cancel_mp = mode == 'cp_first' and safety.get('cancel_only_on_success', True)
        action = f'{action_prefix}-handled' if cancel_mp else f'{action_prefix}-hybrid-handled'
        display = 'CP 已完成资源转存，MoviePilot 不再重复下载' if cancel_mp else '并行双轨完成：CP 已转存，MoviePilot 继续原生下载'
        return record_mp_bridge_log(
            session,
            user,
            payload,
            bridge_response(True, success_message, task, media_object=last_media_object, notification=notification, mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=cancel_mp, display_status=display, attempted_candidates=len(failures) + 1, skipped_candidates=failures),
            action,
            started_at
        )
    failure_summary = '；'.join(failures[:3]) if failures else '没有可用候选'
    if len(failures) > 3:
        failure_summary += f'；另有 {len(failures) - 3} 个候选失败'
    return record_mp_bridge_log(
        session,
        user,
        payload,
        bridge_response(False, f'CloudPilot 尝试 {len(candidates)} 个候选均失败：{failure_summary}，已放行 MoviePilot', last_task, media_object=last_media_object, fallback_notification=bridge_fallback_notification_payload(last_media_object, failures, len(candidates)), mode=mode, mode_label=bridge_mode_label(mode), cancel_mp=False, attempted_candidates=len(candidates), skipped_candidates=failures),
        f'{action_prefix}-pass-save-failed',
        started_at
    )

@app.post('/api/mp/decision/search')
async def mp_decision_search(payload: MPDecisionSearchRequest, user: User=Depends(get_mp_user), session: Session=Depends(get_session)):
    return await handle_mp_decision(payload, user, session, stage='search')

@app.post('/api/mp/decision/download')
async def mp_decision_download(payload: MPDecisionSearchRequest, user: User=Depends(get_mp_user), session: Session=Depends(get_session)):
    return await handle_mp_decision(payload, user, session, stage='download')

@app.get('/api/mp/logs')
def mp_bridge_logs(limit: int = 100, user: User=Depends(current_user), session: Session=Depends(get_session)):
    limit = max(1, min(int(limit or 100), 300))
    items = session.exec(
        select(MPBridgeLog)
        .where(MPBridgeLog.owner_id == user.id)
        .order_by(MPBridgeLog.id.desc())
        .limit(limit)
    ).all()
    return {'count': len(items), 'items': items}

@app.delete('/api/mp/logs')
def clear_mp_bridge_logs(user: User=Depends(current_user), session: Session=Depends(get_session)):
    items = session.exec(select(MPBridgeLog).where(MPBridgeLog.owner_id == user.id)).all()
    for item in items:
        session.delete(item)
    session.commit()
    return {'ok': True, 'count': len(items)}
@app.post('/api/save')
async def save_to_cloud(payload: SaveRequest, user: User=Depends(current_user), session: Session=Depends(get_session)):
    return await create_save_task_from_item(payload, user, session)
@app.get('/api/save-tasks')
def save_tasks(user: User=Depends(current_user), session: Session=Depends(get_session)): return session.exec(select(CloudSaveTask).where(CloudSaveTask.owner_id==user.id).order_by(CloudSaveTask.id.desc())).all()

@app.get('/api/tasks')
def tasks(user: User=Depends(current_user), session: Session=Depends(get_session)):
    save_items = session.exec(
        select(CloudSaveTask)
        .where(CloudSaveTask.owner_id == user.id)
        .order_by(CloudSaveTask.id.desc())
        .limit(200)
    ).all()
    task_ids = {task_public_id(item.id) for item in save_items}
    bridge_items = session.exec(
        select(MPBridgeLog)
        .where(MPBridgeLog.owner_id == user.id)
        .order_by(MPBridgeLog.id.desc())
        .limit(200)
    ).all()
    items = [unified_save_task(item) for item in save_items]
    for log in bridge_items:
        if log.task_id and log.task_id in task_ids:
            continue
        items.append(unified_bridge_log(log))
    items.sort(key=lambda x: x.get('updated_at') or x.get('created_at') or datetime.min, reverse=True)
    summary = {
        'total': len(items),
        'accepted': sum(1 for x in items if x.get('decision') == 'accepted'),
        'passed': sum(1 for x in items if x.get('decision') == 'passed'),
        'success': sum(1 for x in items if x.get('resource_status') == RESOURCE_STATUS['success']),
        'failed': sum(1 for x in items if x.get('resource_status') == RESOURCE_STATUS['failed']),
    }
    return {'count': len(items), 'summary': summary, 'items': items[:200]}

@app.get('/api/dashboard')
def dashboard(user: User=Depends(current_user), session: Session=Depends(get_session)):
    return dashboard_data(user, session)

@app.get('/api/logs')
def global_logs(limit: int = 120, user: User=Depends(current_user), session: Session=Depends(get_session)):
    limit = max(1, min(int(limit or 120), 300))
    search_items = session.exec(
        select(CloudSearchHistory)
        .where(CloudSearchHistory.owner_id == user.id)
        .order_by(CloudSearchHistory.id.desc())
        .limit(limit)
    ).all()
    task_items = session.exec(
        select(CloudSaveTask)
        .where(CloudSaveTask.owner_id == user.id)
        .order_by(CloudSaveTask.id.desc())
        .limit(limit)
    ).all()
    bridge_items = session.exec(
        select(MPBridgeLog)
        .where(MPBridgeLog.owner_id == user.id)
        .order_by(MPBridgeLog.id.desc())
        .limit(limit)
    ).all()
    items = []
    for item in search_items:
        items.append({
            'id': f'search_{item.id}',
            'type': 'search',
            'level': 'info',
            'title': item.keyword,
            'message': f'搜索返回 {item.result_count} 条结果',
            'created_at': item.created_at,
        })
    for item in task_items:
        items.append({
            'id': task_public_id(item.id),
            'type': 'transfer',
            'level': 'success' if item.status == 'success' else ('error' if item.status == 'failed' else 'info'),
            'title': item.title,
            'message': f'{item.disk_type} · {item.status} · {item.message or ""}'.strip(),
            'created_at': item.updated_at or item.created_at,
        })
    for item in bridge_items:
        items.append({
            'id': item.task_id or f'mp_log_{item.id}',
            'type': 'bridge',
            'level': 'success' if item.handled else 'info',
            'title': item.title,
            'message': item.message,
            'origin': item.origin,
            'elapsed_ms': item.elapsed_ms,
            'created_at': item.created_at,
        })
    items.sort(key=lambda x: parse_dt(x.get('created_at')), reverse=True)
    return {'count': len(items[:limit]), 'items': items[:limit]}
@app.get('/api/subscriptions')
def subscriptions(user: User=Depends(current_user), session: Session=Depends(get_session)):
    raise HTTPException(status_code=410, detail='CloudPilot 不提供订阅能力')
@app.post('/api/subscriptions')
def create_subscription(payload: SubscriptionCreate, user: User=Depends(current_user), session: Session=Depends(get_session)):
    raise HTTPException(status_code=410, detail='CloudPilot 不提供订阅能力')
@app.delete('/api/subscriptions/{sub_id}')
def delete_subscription(sub_id: int, user: User=Depends(current_user), session: Session=Depends(get_session)):
    raise HTTPException(status_code=410, detail='CloudPilot 不提供订阅能力')
@app.post('/api/notify/test')
async def notify_test(data: dict = None, user: User=Depends(current_user), session: Session=Depends(get_session)):
    keys = [
        'notify_webhook',
        'wechat_enabled',
        'wechat_corpid',
        'wechat_app_secret',
        'wechat_app_id',
        'wechat_proxy',
        'wechat_to_user',
        'wechat_token',
        'wechat_encoding_aeskey',
    ]
    cfg = {k: get_setting(session, user.id, k, '') for k in keys}
    if data:
        cfg.update({k: str(v or '') for k, v in data.items() if k in keys})
    ok,msg=await send_notification(cfg,'CloudPilot 测试通知','这是一条企业微信测试消息')
    return {'ok':ok,'message':msg}


async def tmdb_request(path: str, params: dict, session: Session, user: User):
    api_key=get_setting(session,user.id,'tmdb_api_key','')
    if not api_key:
        raise HTTPException(status_code=400, detail='未配置 TMDB API Key')

    base='https://api.themoviedb.org/3'
    params=dict(params or {})
    params['api_key']=api_key
    params.setdefault('language','zh-CN')

    async with httpx.AsyncClient(timeout=15) as client:
        r=await client.get(base+path, params=params)
        if r.status_code >= 400:
            raise HTTPException(status_code=r.status_code, detail=r.text[:500])
        return r.json()

def media_data_provider(session: Session, user: User) -> str:
    provider = (get_setting(session, user.id, 'recognition_provider', 'tmdb') or 'tmdb').strip().lower()
    if (get_setting(session, user.id, 'use_moviepilot_recognition', 'false') or '').strip().lower() == 'true':
        provider = 'moviepilot'
    return 'moviepilot' if provider == 'moviepilot' else 'tmdb'

def mp_media_config(session: Session, user: User) -> tuple[str, str]:
    base = get_setting(session, user.id, 'moviepilot_base_url', '').strip().rstrip('/')
    token = get_setting(session, user.id, 'moviepilot_api_token', '').strip()
    if not base or not token:
        raise HTTPException(status_code=400, detail='未配置 MoviePilot 地址或 API Token')
    return base, token

async def mp_request(path: str, params: dict, session: Session, user: User):
    base, token = mp_media_config(session, user)
    params = dict(params or {})
    params['token'] = token
    async with httpx.AsyncClient(timeout=20, verify=False) as client:
        r = await client.get(base + path, params=params)
        if r.status_code >= 400:
            raise HTTPException(status_code=r.status_code, detail=r.text[:500])
        return r.json()

def mp_image(value: str, session: Session | None = None, user: User | None = None):
    if not value:
        return ''
    text = str(value)
    if text.startswith('http://') or text.startswith('https://'):
        return text
    if text.startswith('/'):
        try:
            base, token = mp_media_config(session, user) if session and user else ('', '')
            sep = '&' if '?' in text else '?'
            return f'{base}{text}{sep}token={token}' if base else text
        except Exception:
            return text
    return text

def mp_media_type(value: str = '') -> str:
    text = str(value or '').strip().lower()
    if text in ('movie', '电影', 'movies'):
        return 'movie'
    if text in ('tv', '电视剧', '剧集', 'series'):
        return 'tv'
    return 'tv' if 'tv' in text else 'movie'

def normalize_mp_item(x: dict, session: Session, user: User, media_type: str = '') -> dict:
    mt = mp_media_type(media_type or x.get('type') or x.get('media_type') or '')
    title = x.get('title') or x.get('name') or x.get('title_year') or ''
    date = x.get('release_date') or ''
    return {
        'id': x.get('tmdb_id') or x.get('tmdbid') or x.get('id'),
        'title': title,
        'year': str(x.get('year') or (date[:4] if date else '')),
        'media_type': mt,
        'poster': mp_image(x.get('poster_path') or x.get('poster') or '', session, user),
        'backdrop': mp_image(x.get('backdrop_path') or x.get('backdrop') or '', session, user),
        'rating': x.get('vote_average') or x.get('rating') or 0,
        'overview': x.get('overview') or '',
        'popularity': x.get('popularity') or 0,
        'source': 'moviepilot',
    }

def media_type_cn(media_type: str) -> str:
    return '电视剧' if media_type == 'tv' else '电影'

async def mp_recommend_sections(session: Session, user: User) -> dict:
    specs = [
        ('流行趋势', '/api/v1/recommend/tmdb_trending', {}, 'mixed'),
        ('TMDB热门电影', '/api/v1/recommend/tmdb_movies', {'sort_by': 'popularity.desc'}, 'movie'),
        ('TMDB热门电视剧', '/api/v1/recommend/tmdb_tvs', {'sort_by': 'popularity.desc'}, 'tv'),
    ]
    sections = []
    for title, path, params, media in specs:
        try:
            data = await mp_request(path, {'page': 1, **params}, session, user)
        except Exception:
            data = []
        items = []
        for x in (data if isinstance(data, list) else data.get('items', []))[:14]:
            mt = mp_media_type(x.get('type') or x.get('media_type') or media)
            if media != 'mixed' and mt != media:
                mt = media
            items.append(normalize_mp_item(x, session, user, mt))
        sections.append({'title': title, 'items': items})
    return {'source': 'moviepilot', 'sections': sections}

async def mp_discover_items(session: Session, user: User, media_type: str, sort_by: str, genre: str, language: str, vote_min: float, page: int) -> dict:
    mt = 'tv' if media_type == 'tv' else 'movie'
    path = '/api/v1/discover/tmdb_tvs' if mt == 'tv' else '/api/v1/discover/tmdb_movies'
    data = await mp_request(path, {
        'page': page,
        'sort_by': sort_by,
        'with_genres': genre or '',
        'with_original_language': language or '',
        'vote_average': vote_min or 0,
    }, session, user)
    items = [normalize_mp_item(x, session, user, mt) for x in (data if isinstance(data, list) else [])[:40]]
    return {'source': 'moviepilot', 'page': page, 'total_pages': page + (1 if items else 0), 'items': items}

async def mp_detail_item(session: Session, user: User, media_type: str, media_id: int) -> dict:
    mt = 'tv' if media_type == 'tv' else 'movie'
    detail = await mp_request(f'/api/v1/media/tmdb:{media_id}', {'type_name': media_type_cn(mt)}, session, user)
    item = normalize_mp_item(detail if isinstance(detail, dict) else {}, session, user, mt)
    rec_data = await mp_request(f'/api/v1/tmdb/recommend/{media_id}/{media_type_cn(mt)}', {}, session, user)
    credits_data = await mp_request(f'/api/v1/tmdb/credits/{media_id}/{media_type_cn(mt)}', {}, session, user)
    people = credits_data if isinstance(credits_data, list) else []
    cast = [{
        'id': x.get('id'),
        'name': x.get('name') or '',
        'role': x.get('character') or '',
        'avatar': mp_image(x.get('profile_path') or x.get('avatar') or '', session, user),
    } for x in people[:12]]
    crew = [{
        'id': x.get('id'),
        'name': x.get('name') or '',
        'job': x.get('known_for_department') or x.get('character') or '',
        'avatar': mp_image(x.get('profile_path') or x.get('avatar') or '', session, user),
    } for x in people[12:21]]
    return {
        'id': item.get('id') or media_id,
        'title': item.get('title') or '',
        'year': item.get('year') or '',
        'media_type': mt,
        'poster': item.get('poster') or '',
        'backdrop': item.get('backdrop') or '',
        'rating': item.get('rating') or 0,
        'overview': item.get('overview') or '',
        'genres': [],
        'runtime': '',
        'status': '',
        'original_title': detail.get('original_title') or detail.get('en_title') or '',
        'original_language': detail.get('original_language') or '',
        'release_date': detail.get('release_date') or '',
        'countries': [],
        'companies': [],
        'cast': cast,
        'crew': crew,
        'recommendations': [normalize_mp_item(x, session, user, mt) for x in (rec_data if isinstance(rec_data, list) else [])[:14]],
        'external_ids': {},
        'source': 'moviepilot',
    }

def tmdb_image(path: str):
    if not path:
        return ''
    return 'https://image.tmdb.org/t/p/w500' + path

def normalize_tmdb_item(x: dict, media_type: str):
    title=x.get('title') or x.get('name') or x.get('original_title') or x.get('original_name') or ''
    date=x.get('release_date') or x.get('first_air_date') or ''
    year=date[:4] if date else ''
    return {
        'id': x.get('id'),
        'title': title,
        'year': year,
        'media_type': media_type,
        'poster': tmdb_image(x.get('poster_path')),
        'backdrop': tmdb_image(x.get('backdrop_path')),
        'rating': x.get('vote_average') or 0,
        'overview': x.get('overview') or '',
        'popularity': x.get('popularity') or 0
    }

@app.get('/api/tmdb/recommend')
async def tmdb_recommend(user: User=Depends(current_user), session: Session=Depends(get_session)):
    if media_data_provider(session, user) == 'moviepilot':
        return await mp_recommend_sections(session, user)

    sections=[]

    specs=[
        ('流行趋势','/trending/all/day',{'page':1},'mixed'),
        ('正在热映','/movie/now_playing',{'page':1,'region':'CN'},'movie'),
        ('TMDB热门电影','/movie/popular',{'page':1},'movie'),
        ('TMDB热门电视剧','/tv/popular',{'page':1},'tv'),
    ]

    for title,path,params,media in specs:
        data=await tmdb_request(path,params,session,user)
        items=[]
        for x in data.get('results',[])[:14]:
            mt=x.get('media_type') if media=='mixed' else media
            if mt not in ('movie','tv'):
                continue
            items.append(normalize_tmdb_item(x,mt))
        sections.append({'title':title,'items':items})

    return {'source':'tmdb','sections':sections}

@app.get('/api/tmdb/discover')
async def tmdb_discover(
    media_type: str='movie',
    sort_by: str='popularity.desc',
    genre: str='',
    language: str='',
    vote_min: float=0,
    page: int=1,
    user: User=Depends(current_user),
    session: Session=Depends(get_session)
):
    if media_data_provider(session, user) == 'moviepilot':
        return await mp_discover_items(session, user, media_type, sort_by, genre, language, vote_min, page)

    media_type='tv' if media_type=='tv' else 'movie'
    params={
        'page':page,
        'sort_by':sort_by,
        'vote_average.gte':vote_min
    }
    if genre:
        params['with_genres']=genre
    if language:
        params['with_original_language']=language

    data=await tmdb_request(f'/discover/{media_type}',params,session,user)
    return {
        'source':'tmdb',
        'page': data.get('page',1),
        'total_pages': data.get('total_pages',1),
        'items':[normalize_tmdb_item(x,media_type) for x in data.get('results',[])[:40]]
    }

@app.get('/api/tmdb/genres')
async def tmdb_genres(media_type: str='movie', user: User=Depends(current_user), session: Session=Depends(get_session)):
    if media_data_provider(session, user) == 'moviepilot':
        # MoviePilot 的探索接口使用 TMDB 分类参数；这里仍经 MP 作为数据源，但分类表固定为 TMDB 常用中文分类。
        if media_type == 'tv':
            return {'source':'moviepilot','genres':[
                {'id':10759,'name':'动作冒险'},{'id':16,'name':'动画'},{'id':35,'name':'喜剧'},{'id':80,'name':'犯罪'},
                {'id':99,'name':'纪录'},{'id':18,'name':'剧情'},{'id':10751,'name':'家庭'},{'id':10765,'name':'科幻奇幻'},
            ]}
        return {'source':'moviepilot','genres':[
            {'id':28,'name':'动作'},{'id':12,'name':'冒险'},{'id':16,'name':'动画'},{'id':35,'name':'喜剧'},
            {'id':80,'name':'犯罪'},{'id':99,'name':'纪录'},{'id':18,'name':'剧情'},{'id':10751,'name':'家庭'},
            {'id':14,'name':'奇幻'},{'id':878,'name':'科幻'},{'id':53,'name':'惊悚'},
        ]}
    media_type='tv' if media_type=='tv' else 'movie'
    data=await tmdb_request(f'/genre/{media_type}/list',{},session,user)
    return {'source':'tmdb','genres':data.get('genres',[])}




@app.get('/api/tmdb/detail')
async def tmdb_detail(
    media_type: str,
    media_id: int,
    user: User=Depends(current_user),
    session: Session=Depends(get_session)
):
    if media_data_provider(session, user) == 'moviepilot':
        return await mp_detail_item(session, user, media_type, media_id)

    media_type='tv' if media_type=='tv' else 'movie'

    data=await tmdb_request(
        f'/{media_type}/{media_id}',
        {'append_to_response':'credits,recommendations,external_ids'},
        session,
        user
    )

    title=data.get('title') or data.get('name') or ''
    date=data.get('release_date') or data.get('first_air_date') or ''
    year=date[:4] if date else ''

    credits=data.get('credits') or {}
    cast=[
        {
            'id':x.get('id'),
            'name':x.get('name') or '',
            'role':x.get('character') or '',
            'avatar':tmdb_image(x.get('profile_path'))
        }
        for x in (credits.get('cast') or [])[:12]
    ]

    crew=[
        {
            'id':x.get('id'),
            'name':x.get('name') or '',
            'job':x.get('job') or '',
            'avatar':tmdb_image(x.get('profile_path'))
        }
        for x in (credits.get('crew') or [])
        if x.get('job') in ('Director','Writer','Producer','Editor')
    ][:9]

    rec_items=[]
    for x in ((data.get('recommendations') or {}).get('results') or [])[:14]:
        rec_items.append(normalize_tmdb_item(x,media_type))

    return {
        'source':'tmdb',
        'id':data.get('id'),
        'title':title,
        'year':year,
        'media_type':media_type,
        'poster':tmdb_image(data.get('poster_path')),
        'backdrop':tmdb_image(data.get('backdrop_path')),
        'rating':data.get('vote_average') or 0,
        'overview':data.get('overview') or '',
        'genres':[x.get('name') for x in data.get('genres',[])],
        'runtime':data.get('runtime') or data.get('episode_run_time') or '',
        'status':data.get('status') or '',
        'original_title':data.get('original_title') or data.get('original_name') or '',
        'original_language':data.get('original_language') or '',
        'release_date':date,
        'countries':[x.get('name') for x in data.get('production_countries',[])],
        'companies':[x.get('name') for x in data.get('production_companies',[])[:4]],
        'cast':cast,
        'crew':crew,
        'recommendations':rec_items,
        'external_ids':data.get('external_ids') or {}
    }




def fmt_bytes(n):
    try:
        n=float(n or 0)
    except Exception:
        n=0
    units=['B','KB','MB','GB','TB','PB']
    i=0
    while n>=1024 and i<len(units)-1:
        n/=1024
        i+=1
    if i==0:
        return f'{int(n)} {units[i]}'
    return f'{n:.2f} {units[i]}'

async def quark_quota(cookie: str):
    if not cookie:
        return {'ok':False,'message':'未配置 Cookie','used':'--','total':'--','percent':0}

    headers={
        'cookie':cookie,
        'user-agent':'Mozilla/5.0',
        'referer':'https://pan.quark.cn/',
        'origin':'https://pan.quark.cn'
    }

    url='https://drive-pc.quark.cn/1/clouddrive/member'
    params={'pr':'ucpro','fr':'pc'}
    account_name=''
    vip_label=''

    async with httpx.AsyncClient(timeout=15) as client:
        r=await client.get(url,headers=headers,params=params)
        if r.status_code != 200:
            return {'ok':False,'message':f'HTTP {r.status_code}','used':'--','total':'--','percent':0}

        data=r.json()
        if data.get('status') not in (0,200,None) and not data.get('data'):
            return {'ok':False,'message':str(data)[:120],'used':'--','total':'--','percent':0}

        d=data.get('data') or {}
        member_type=str(d.get('member_type') or '')
        if 'SVIP' in member_type:
            vip_label='SVIP'
        elif 'VIP' in member_type:
            vip_label='VIP'

        try:
            account_r=await client.get('https://pan.quark.cn/account/info',headers=headers)
            account_data=account_r.json() if account_r.status_code == 200 else {}
            account=account_data.get('data') or {}
            account_name=account.get('nickname') or account.get('username') or account.get('mobilekps') or ''
        except Exception:
            account_name=''

        total=d.get('total_capacity') or d.get('secret_total_capacity') or d.get('total') or d.get('capacity') or 0
        used=d.get('use_capacity') or d.get('used_capacity') or d.get('secret_use_capacity') or d.get('used') or 0

        try:
            total_num=float(total or 0)
            used_num=float(used or 0)
        except Exception:
            total_num=0
            used_num=0

        if total_num <= 0:
            return {
                'ok':False,
                'message':'未读取到夸克容量字段',
                'used':'--',
                'total':'--',
                'percent':0,
                'used_bytes':0,
                'total_bytes':0,
                'account_name':account_name,
                'vip_label':vip_label
            }

        try:
            percent=round(used_num/total_num*100,1) if total_num>0 else 0
        except Exception:
            percent=0

        return {
            'ok':True,
            'message':'ok',
            'used':fmt_bytes(used_num),
            'total':fmt_bytes(total_num),
            'percent':percent,
            'used_bytes':int(used_num),
            'total_bytes':int(total_num),
            'account_name':account_name,
            'vip_label':vip_label
        }

@app.get('/api/cloud-drives/quota')
async def cloud_drive_quota(user: User=Depends(current_user), session: Session=Depends(get_session)):
    result={}

    for disk in ['quark','115','aliyun','uc','baidu','tianyi','xunlei','mobile','123']:
        cookie=get_setting(session,user.id,f'{disk}_cookie','')
        token=get_setting(session,user.id,f'{disk}_token','')
        target=get_setting(session,user.id,f'{disk}_target_dir','')

        if not (cookie or token or target):
            continue

        if disk == 'quark':
            result[disk]=await quark_quota(cookie)
        else:
            result[disk]={
                'ok':False,
                'message':'容量接口待接入',
                'used':'--',
                'total':'--',
                'percent':0
            }

    return result


app.mount('/assets', StaticFiles(directory='/app/frontend/assets'), name='assets')

@app.get('/manifest.webmanifest')
def manifest():
    return FileResponse('/app/frontend/manifest.webmanifest', media_type='application/manifest+json')

@app.get('/sw.js')
def service_worker():
    return FileResponse('/app/frontend/sw.js', media_type='application/javascript')

@app.get('/{path:path}')
def index(path: str=''): return FileResponse('/app/frontend/index.html')
