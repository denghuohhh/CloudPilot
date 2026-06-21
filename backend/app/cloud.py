from dataclasses import dataclass
from urllib.parse import urlparse
import re
import httpx

@dataclass
class CloudSaveResult:
    ok: bool
    message: str
    saved_id: str = ''

class CloudDriveAdapter:
    disk_type = 'unknown'
    def __init__(self, cookie='', token='', target_dir=''):
        self.cookie = cookie
        self.token = token
        self.target_dir = target_dir

    async def test(self):
        if not (self.cookie or self.token):
            return CloudSaveResult(False, '未配置 Cookie/Token')
        return CloudSaveResult(True, '配置已填写')

    async def preview_share(self, share_url, share_code='', match_title=''):
        return {'ok': False, 'message': f'{self.disk_type} preview not supported', 'total_count': 0, 'match_count': 0}

    async def save_share(self, share_url, share_code='', target_dir='', category='未分类', match_title=''):
        return CloudSaveResult(False, f'{self.disk_type} 真实转存接口尚未接入')

class QuarkAdapter(CloudDriveAdapter):
    disk_type='quark'
    api_base='https://drive-pc.quark.cn/1/clouddrive'

    def headers(self):
        return {
            'cookie': self.cookie,
            'content-type': 'application/json',
            'referer': 'https://pan.quark.cn/',
            'user-agent': 'Mozilla/5.0'
        }

    def parse_pwd_id(self, share_url):
        path=urlparse(share_url).path.rstrip('/')
        return path.split('/')[-1]

    def normalize_name(self, text):
        return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', str(text or '')).lower()

    def item_name(self, item):
        return item.get('file_name') or item.get('title') or item.get('name') or ''

    def match_score(self, item, match_title):
        query=self.normalize_name(match_title)
        name=self.normalize_name(self.item_name(item))
        if not query or not name:
            return 0
        if name == query:
            return 1000
        if query in name:
            if name.startswith(query):
                tail=name[len(query):]
                if not tail:
                    return 990
                if tail[:4].isdigit() and tail[:2] in ('19','20'):
                    return 900
                if tail[:1].isdigit() and not query[-1:].isdigit():
                    return 80
                return 850
            return 500
        return 0

    async def _post(self, client, path, json):
        url=f'{self.api_base}{path}'
        r=await client.post(url, params={'pr':'ucpro','fr':'pc'}, json=json, headers=self.headers())
        return r.json()

    async def _get(self, client, path, params):
        url=f'{self.api_base}{path}'
        base={'pr':'ucpro','fr':'pc'}
        base.update(params)
        r=await client.get(url, params=base, headers=self.headers())
        return r.json()

    async def share_token(self, client, pwd_id, share_code=''):
        token_data=await self._post(client, '/share/sharepage/token', {
            'pwd_id': pwd_id,
            'passcode': share_code or ''
        })
        stoken=token_data.get('data',{}).get('stoken')
        if not stoken:
            code=token_data.get('code') or token_data.get('status')
            message=str(token_data.get('message') or token_data.get('msg') or token_data)
            if code in (41010, 41011, 41012) or any(word in message for word in ('失效','取消','不存在','expired','cancel')):
                raise ValueError(f'SHARE_INVALID:{message}')
            raise RuntimeError(f'获取分享 token 失败：{token_data}')
        return stoken

    async def list_share_items(self, client, pwd_id, stoken, pdir_fid=0, depth=0, max_depth=2):
        detail=await self._get(client, '/share/sharepage/detail', {
            'pwd_id': pwd_id,
            'stoken': stoken,
            'pdir_fid': pdir_fid,
            '_page': 1,
            '_size': 200,
            '_fetch_banner': 0,
            '_fetch_share': 0,
            '_fetch_total': 1
        })
        items=detail.get('data',{}).get('list',[]) or []
        result=[]
        for item in items:
            copy=dict(item)
            copy['_parent_fid']=pdir_fid
            result.append(copy)
            if item.get('dir') is True and item.get('fid') and depth < max_depth:
                try:
                    result.extend(await self.list_share_items(client, pwd_id, stoken, item.get('fid'), depth+1, max_depth))
                except Exception:
                    pass
        return result

    def choose_share_item(self, items, match_title=''):
        candidates=[x for x in items if x.get('fid') and x.get('share_fid_token')]
        if not candidates:
            return None
        if match_title:
            scored=sorted(((self.match_score(x, match_title), x) for x in candidates), key=lambda p:p[0], reverse=True)
            if scored and scored[0][0] > 0:
                return scored[0][1]
        return candidates[0]

    async def preview_share(self, share_url, share_code='', match_title=''):
        if not self.cookie:
            return {'ok': False, 'message': '未配置夸克 Cookie', 'total_count': 0, 'match_count': 0}
        pwd_id=self.parse_pwd_id(share_url)
        async with httpx.AsyncClient(timeout=30) as client:
            try:
                stoken=await self.share_token(client, pwd_id, share_code)
                items=await self.list_share_items(client, pwd_id, stoken)
                resource_items=[x for x in items if x.get('dir') is not True] or items
                selected=self.choose_share_item(items, match_title)
                return {
                    'ok': True,
                    'message': 'ok',
                    'total_count': len(resource_items),
                    'match_count': 1 if selected else 0,
                    'match_name': self.item_name(selected) if selected else '',
                    'items': [{'name': self.item_name(x), 'dir': bool(x.get('dir'))} for x in resource_items[:20]]
                }
            except Exception as e:
                if str(e).startswith('SHARE_INVALID:'):
                    return {'ok': False, 'invalid': True, 'message': str(e).split(':',1)[1], 'total_count': 0, 'match_count': 0}
                return {'ok': False, 'message': f'读取分享内容失败：{e}', 'total_count': 0, 'match_count': 0}

    async def ensure_folder(self, client, parent_fid, name):
        data=await self._get(client, '/file/sort', {
            'pdir_fid': parent_fid,
            '_page': 1,
            '_size': 200,
            '_fetch_total': 1,
            '_fetch_sub_dirs': 0,
            '_sort': 'file_type:asc,updated_at:desc'
        })
        for item in data.get('data',{}).get('list',[]) or []:
            if item.get('file_name') == name and item.get('dir') is True:
                return item.get('fid')

        data=await self._post(client, '/file', {
            'pdir_fid': parent_fid,
            'file_name': name,
            'dir_path': '',
            'dir_init_lock': False
        })
        fid=data.get('data',{}).get('fid')
        if not fid:
            raise RuntimeError(f'创建分类目录失败：{data}')
        return fid

    async def save_share(self, share_url, share_code='', target_dir='', category='未分类', match_title=''):
        if not self.cookie:
            return CloudSaveResult(False, '未配置夸克 Cookie')
        root_fid=target_dir or self.target_dir
        if not root_fid:
            return CloudSaveResult(False, '未配置夸克总目录 FID')

        pwd_id=self.parse_pwd_id(share_url)

        async with httpx.AsyncClient(timeout=30) as client:
            try:
                stoken=await self.share_token(client, pwd_id, share_code)

                category_fid=await self.ensure_folder(client, root_fid, category)

                file_list=await self.list_share_items(client, pwd_id, stoken)
                if not file_list:
                    return CloudSaveResult(False, '分享文件列表为空')

                selected=self.choose_share_item(file_list, match_title)
                if not selected:
                    return CloudSaveResult(False, '未找到可转存的分享文件')

                fid_list=[selected.get('fid')]
                fid_token_list=[selected.get('share_fid_token')]

                save_data=await self._post(client, '/share/sharepage/save', {
                    'fid_list': fid_list,
                    'fid_token_list': fid_token_list,
                    'to_pdir_fid': category_fid,
                    'pwd_id': pwd_id,
                    'stoken': stoken,
                    'pdir_fid': selected.get('_parent_fid') or 0,
                    'scene': 'link'
                })

                if save_data.get('code') not in (0, '0', None):
                    return CloudSaveResult(False, f'夸克转存失败：{save_data}')

                task_id=save_data.get('data',{}).get('task_id','')
                return CloudSaveResult(True, f'已转存 1 项：{self.item_name(selected)} → {category}', str(task_id))

            except Exception as e:
                return CloudSaveResult(False, f'夸克转存异常：{e}')

class OneOneFiveAdapter(CloudDriveAdapter): disk_type='115'
class AliyunAdapter(CloudDriveAdapter): disk_type='aliyun'
class UCAdapter(CloudDriveAdapter): disk_type='uc'
class BaiduAdapter(CloudDriveAdapter): disk_type='baidu'
class TianyiAdapter(CloudDriveAdapter): disk_type='tianyi'
class PikPakAdapter(CloudDriveAdapter): disk_type='pikpak'
class XunleiAdapter(CloudDriveAdapter): disk_type='xunlei'
class MobileAdapter(CloudDriveAdapter): disk_type='mobile'
class Cloud123Adapter(CloudDriveAdapter): disk_type='123'

ADAPTERS={'quark':QuarkAdapter,'115':OneOneFiveAdapter,'aliyun':AliyunAdapter,'alipan':AliyunAdapter,'uc':UCAdapter,'baidu':BaiduAdapter,'tianyi':TianyiAdapter,'pikpak':PikPakAdapter,'xunlei':XunleiAdapter,'mobile':MobileAdapter,'123':Cloud123Adapter}

def create_adapter(disk_type, cookie='', token='', target_dir=''):
    key=(disk_type or '').lower()
    cls=ADAPTERS.get(key, CloudDriveAdapter)
    obj=cls(cookie=cookie, token=token, target_dir=target_dir)
    if cls is CloudDriveAdapter:
        obj.disk_type=key or 'unknown'
    return obj
