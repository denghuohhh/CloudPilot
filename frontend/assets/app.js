let token=localStorage.getItem('cloudpilot_token')||sessionStorage.getItem('cloudpilot_token')||'';

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js?v=mp-plugin-controls-bridge-20260619').catch(() => {});
  });
}

const drives=['all','quark','115','aliyun','uc','baidu','tianyi','xunlei','mobile','123'];
const configDrives=['quark','115','aliyun','uc','baidu','tianyi','xunlei','mobile','123'];
const driveNames={all:'全部',quark:'夸克','115':'115',aliyun:'阿里',uc:'UC',baidu:'百度',tianyi:'天翼',xunlei:'迅雷',mobile:'移动云盘','123':'123云盘'};
const driveLogo={
  quark:'/assets/drive-logos/quark.jpg',
  uc:'/assets/drive-logos/uc.jpg',
  '115':'/assets/drive-logos/115.jpg',
  aliyun:'/assets/drive-logos/aliyun.jpg',
  baidu:'/assets/drive-logos/baidu.jpg',
  tianyi:'/assets/drive-logos/tianyi.jpg',
  xunlei:'/assets/drive-logos/xunlei.jpg',
  mobile:'/assets/drive-logos/mobile.jpg',
  '123':'/assets/drive-logos/123.jpg'
};

const qualityFilters=['','4K','REMUX','原盘','HDR','DV','蓝光'];

let allResults=[];
let similarMedia=[];
let resourceSearchPending=false;
let selectedMediaMeta=null;
let sharePreviewQueue=[];
const sharePreviewCache=new Map();
let settingsCache={};
let driveQuotaCache={};
let modalSearchOpen=false;
let currentUser=null;
let mpBridgeItems=[];

const cp2PageTitles={
  dashboard:['仪表盘','资源决策总览'],
  search:['搜索','资源决策中心'],
  recommend:['推荐','根据当前媒体源推荐'],
  explore:['探索','发现媒体与资源'],
  tasks:['记录','决策审计中心'],
  settings:['设置','媒体源、搜索源、桥接与通知'],
  logs:['全局日志','系统运行和接口调用记录'],
  'mp-bridge':['MP 桥接','CP 与 MP 下载前协同策略']
};

function setCp2PageTitle(tab, overrideDesc){
  const meta=cp2PageTitles[tab] || cp2PageTitles.dashboard;
  if($('pageTitle')) $('pageTitle').textContent=meta[0];
  if($('pageDesc')) $('pageDesc').textContent=overrideDesc || meta[1];
}

function showToast(message){
  let el=$('toast');
  if(!el){
    el=document.createElement('div');
    el.id='toast';
    el.className='toast';
    document.body.appendChild(el);
  }
  el.textContent=message;
  el.classList.add('show');
  setTimeout(()=>el.classList.remove('show'),1600);
}

const defaultWeightOrder=['disc','remux','dv','hdr','atmos','dts','k4','p1080','size','configured'];

const weightLabels={
  disc:'原盘',
  remux:'REMUX',
  dv:'DV / 杜比视界',
  hdr:'HDR',
  atmos:'Atmos / 杜比全景声',
  dts:'DTS',
  k4:'4K',
  p1080:'1080P',
  size:'文件大小',
  configured:'已配置网盘'
};

function getWeightOrder(){
  const raw=settingsCache.weight_order || defaultWeightOrder.join(',');
  const arr=String(raw).split(',').filter(x=>defaultWeightOrder.includes(x));
  const rest=defaultWeightOrder.filter(x=>!arr.includes(x));
  return [...arr,...rest];
}

function getWeight(key){
  const order=getWeightOrder();
  const idx=order.indexOf(key);
  if(idx<0) return 0;

  // 越靠前分越高
  return (order.length-idx)*100;
}

function renderWeightOrder(){
  const el=$('weightOrderList');
  if(!el) return;

  const order=getWeightOrder();
  el.innerHTML=order.map(k=>`
    <div class="weight-item" draggable="true" data-key="${k}">
      <span class="drag-handle">☰</span>
      <span>${weightLabels[k]||k}</span>
    </div>
  `).join('');

  bindWeightDrag();
}

function bindWeightDrag(){
  const list=$('weightOrderList');
  if(!list) return;

  let dragging=null;

  list.querySelectorAll('.weight-item').forEach(item=>{
    item.ondragstart=()=>{
      dragging=item;
      item.classList.add('dragging');
    };

    item.ondragend=()=>{
      item.classList.remove('dragging');
      dragging=null;
      saveWeightOrderToCache();
    };
  });

  list.ondragover=e=>{
    e.preventDefault();
    const after=getDragAfterElement(list,e.clientY);
    if(!dragging) return;
    if(after==null) list.appendChild(dragging);
    else list.insertBefore(dragging,after);
  };
}

function getDragAfterElement(container,y){
  const els=[...container.querySelectorAll('.weight-item:not(.dragging)')];

  return els.reduce((closest,child)=>{
    const box=child.getBoundingClientRect();
    const offset=y-box.top-box.height/2;

    if(offset<0 && offset>closest.offset){
      return {offset,element:child};
    }
    return closest;
  },{offset:Number.NEGATIVE_INFINITY}).element;
}

function saveWeightOrderToCache(){
  const el=$('weightOrderList');
  if(!el) return;
  const order=[...el.querySelectorAll('.weight-item')].map(x=>x.dataset.key);
  settingsCache.weight_order=order.join(',');
}

function isTruthySetting(v){
  return ['1','true','yes','on'].includes(String(v||'').toLowerCase());
}

function collectNotifySettings(){
  return {
    notify_webhook:$('notify_webhook')?.value || settingsCache.notify_webhook || '',
    wechat_enabled:$('wechat_enabled')?.checked ? 'true' : '',
    wechat_corpid:$('wechat_corpid')?.value || settingsCache.wechat_corpid || '',
    wechat_app_id:$('wechat_app_id')?.value || settingsCache.wechat_app_id || '',
    wechat_app_secret:$('wechat_app_secret')?.value || settingsCache.wechat_app_secret || '',
    wechat_proxy:$('wechat_proxy')?.value || settingsCache.wechat_proxy || '',
    wechat_to_user:$('wechat_to_user')?.value || settingsCache.wechat_to_user || '',
    wechat_token:$('wechat_token')?.value || settingsCache.wechat_token || '',
    wechat_encoding_aeskey:$('wechat_encoding_aeskey')?.value || settingsCache.wechat_encoding_aeskey || ''
  };
}

function fillNotifySettings(s){
  if($('notify_webhook')) $('notify_webhook').value=s.notify_webhook||'';
  if($('wechat_enabled')) $('wechat_enabled').checked=isTruthySetting(s.wechat_enabled);
  if($('wechat_corpid')) $('wechat_corpid').value=s.wechat_corpid||'';
  if($('wechat_app_id')) $('wechat_app_id').value=s.wechat_app_id||'';
  if($('wechat_app_secret')) $('wechat_app_secret').value=s.wechat_app_secret||'';
  if($('wechat_proxy')) $('wechat_proxy').value=s.wechat_proxy||'https://qyapi.weixin.qq.com';
  if($('wechat_to_user')) $('wechat_to_user').value=s.wechat_to_user||'@all';
  if($('wechat_token')) $('wechat_token').value=s.wechat_token||'';
  if($('wechat_encoding_aeskey')) $('wechat_encoding_aeskey').value=s.wechat_encoding_aeskey||'';
}

function collectMediaServerSettings(){
  return {
    mediaserver_enabled:$('mediaserver_enabled')?.checked ? 'true' : 'false',
    mediaserver_name:$('mediaserver_name')?.value || settingsCache.mediaserver_name || 'FnOS',
    mediaserver_type:$('mediaserver_type')?.value || settingsCache.mediaserver_type || 'trimemedia',
    trimemedia_host:$('trimemedia_host')?.value || settingsCache.trimemedia_host || '',
    trimemedia_play_host:$('trimemedia_play_host')?.value || settingsCache.trimemedia_play_host || '',
    trimemedia_username:$('trimemedia_username')?.value || settingsCache.trimemedia_username || '',
    trimemedia_password:$('trimemedia_password')?.value || settingsCache.trimemedia_password || '',
    trimemedia_sync_libraries:collectMediaLibrarySelection()
  };
}

function fillMediaServerSettings(s){
  if($('mediaserver_enabled')) $('mediaserver_enabled').checked=(s.mediaserver_enabled||'true')!=='false';
  if($('mediaserver_name')) $('mediaserver_name').value=s.mediaserver_name||'FnOS';
  if($('mediaserver_type')) $('mediaserver_type').value=s.mediaserver_type||'trimemedia';
  if($('trimemedia_host')) $('trimemedia_host').value=s.trimemedia_host||'';
  if($('trimemedia_play_host')) $('trimemedia_play_host').value=s.trimemedia_play_host||'';
  if($('trimemedia_username')) $('trimemedia_username').value=s.trimemedia_username||'';
  if($('trimemedia_password')) $('trimemedia_password').value=s.trimemedia_password||'';
  syncMediaServerTypeUi(s.mediaserver_type||'trimemedia');
  renderMediaLibraryPicker(mediaServerLibraryCache,s.trimemedia_sync_libraries||'all');
}

function mediaServerPayload(){
  const s=collectMediaServerSettings();
  return {
    enabled:s.mediaserver_enabled!=='false',
    name:s.mediaserver_name,
    type:s.mediaserver_type,
    host:s.trimemedia_host,
    username:s.trimemedia_username,
    password:s.trimemedia_password,
    play_host:s.trimemedia_play_host
  };
}

let mediaServerLibraryCache=[];

function renderMediaServerOverview(data){
  const box=$('mediaServerOverview');
  if(!box) return;
  const configured=Boolean((settingsCache.trimemedia_host||'').trim() || (settingsCache.trimemedia_username||'').trim());
  if(!configured){
    box.innerHTML=`
      <div class="media-server-empty">
        <div class="media-empty-icon">▤</div>
        <strong>还没有媒体服务器</strong>
        <span>添加飞牛影视后，CP 可以读取媒体库、统计和最近入库。Plex、Emby 会复用这里的卡片入口。</span>
        <button class="primary" type="button" onclick="openMediaServerModal('add')">添加媒体服务器</button>
      </div>
    `;
    return;
  }
  const statusOk=Boolean(data && data.ok);
  const stat=data?.statistic||{};
  const server=data?.server||{};
  const libraries=data?.libraries||[];
  if(libraries.length){
    mediaServerLibraryCache=libraries;
    renderMediaLibraryPicker(libraries,settingsCache.trimemedia_sync_libraries||'all');
  }
  const enabled=(settingsCache.mediaserver_enabled||'true')!=='false';
  const displayName=settingsCache.mediaserver_name || server.name || 'FnOS';
  const host=settingsCache.trimemedia_host || '';
  const username=settingsCache.trimemedia_username || server.user?.username || '';
  const version=[server.version?.frontend,server.version?.backend].filter(Boolean).join(' / ');
  const summary=statusOk ? [username, version].filter(Boolean).join(' · ') : (data?.message || (enabled?'等待测试连接':'已停用'));
  const cardClass=statusOk?'ok':(enabled?'failed':'muted');
  const typeLabel=mediaServerTypeLabel(settingsCache.mediaserver_type||'trimemedia');
  box.innerHTML=mediaServerCardHtml({cardClass,displayName,typeLabel,summary,host,enabled,statusOk,stat,libraries,message:data?.message});
}

async function loadMediaServerOverview(){
  const box=$('mediaServerOverview');
  if(!box) return;
  if(!(settingsCache.trimemedia_host||settingsCache.trimemedia_username)){
    renderMediaServerOverview({ok:false,message:'未配置媒体服务器'});
    return;
  }
  box.innerHTML='<div class="activity-empty">正在读取媒体服务器...</div>';
  try{
    renderMediaServerOverview(await api('/api/media-servers/overview'));
  }catch(e){
    renderMediaServerOverview({ok:false,message:e.message});
  }
}
window.loadMediaServerOverview=loadMediaServerOverview;

function mediaServerTypeLabel(type){
  return ({trimemedia:'飞牛影视',plex:'Plex',emby:'Emby',jellyfin:'Jellyfin',linkding:'绿联影视',custom:'自定义'})[type] || type || '媒体服务器';
}

function mediaServerCardHtml({cardClass,displayName,typeLabel,summary,host,enabled,statusOk,stat,libraries,message}){
  const total=Number(stat?.total||0);
  const movie=Number(stat?.movie||0);
  const tv=Number(stat?.tv||0);
  const favorite=Number(stat?.favorite||0);
  return `
    <div class="media-server-card ${cardClass}">
      <button class="media-server-card-main" type="button" onclick="openMediaServerModal('edit')">
        <span class="media-server-card-body">
          <span class="media-card-title-row">
            <strong>${escapeHtml(displayName)}</strong>
          </span>
          <span class="media-card-metrics">
            <span title="电影">◉ ${movie || total}</span>
            <span title="电视剧"><b>TV</b> ${tv}</span>
            <span title="收藏">♟ ${favorite}</span>
          </span>
          <span class="media-card-host">${escapeHtml(summary || host || typeLabel || '-')}</span>
        </span>
        <span class="media-server-logo"><img src="/assets/logos/fnos.jpg" alt="FnOS"/></span>
      </button>
      <div class="media-card-status"><span>${enabled ? (statusOk ? '已连接' : '需处理') : '已停用'}</span></div>
      <div class="media-server-actions drive-actions-menu">
        <button class="drive-more-button" type="button" onclick="toggleMediaServerMenu(event)">×</button>
        <div class="drive-dropdown">
          <button type="button" onclick="openMediaServerModal('edit')">编辑配置</button>
          <button type="button" onclick="testCurrentMediaServer()">测试连接</button>
          <button type="button" onclick="toggleCurrentMediaServer()">${enabled?'停用':'启用'}</button>
          <button type="button" onclick="deleteCurrentMediaServer()">删除</button>
        </div>
      </div>
    </div>
    <div class="media-server-detail ${statusOk?'':'hidden'}">
      <div class="media-stat-grid">
        <div><span>电影</span><strong>${Number(stat?.movie||0)}</strong></div>
        <div><span>电视剧</span><strong>${Number(stat?.tv||0)}</strong></div>
        <div><span>视频</span><strong>${Number(stat?.video||0)}</strong></div>
        <div><span>总计</span><strong>${Number(stat?.total||0)}</strong></div>
      </div>
      <div class="media-library-list">
        ${(libraries||[]).map(lib=>`
          <article class="media-library-card">
            <div>
              <strong>${escapeHtml(lib.name||'-')}</strong>
              <span>${escapeHtml(lib.type||'unknown')} · ${(lib.path||[]).map(escapeHtml).join(' / ')}</span>
            </div>
            ${lib.link?`<a href="${escapeHtml(lib.link)}" target="_blank" rel="noreferrer">打开</a>`:''}
          </article>
        `).join('') || '<div class="activity-empty">暂无媒体库</div>'}
      </div>
    </div>
    ${!statusOk && message ? `<div class="media-server-inline-error">${escapeHtml(message)}</div>` : ''}
  `;
}

function syncMediaServerTypeUi(type='trimemedia'){
  if($('mediaserver_type')) $('mediaserver_type').value=type;
}

window.openMediaServerModal=function(mode='edit'){
  if(mode==='add' && !(settingsCache.trimemedia_host||settingsCache.trimemedia_username)){
    fillMediaServerSettings({mediaserver_enabled:'true',mediaserver_name:'FnOS',mediaserver_type:'trimemedia'});
  }else{
    fillMediaServerSettings(settingsCache);
  }
  if($('mediaServerModalTitle')) $('mediaServerModalTitle').textContent=mode==='add'?'服务器':'服务器';
  if($('deleteMediaServer')) $('deleteMediaServer').classList.toggle('hidden',mode==='add' && !(settingsCache.trimemedia_host||settingsCache.trimemedia_username));
  if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='';
  $('mediaServerModal')?.classList.remove('hidden');
};

function collectMediaLibrarySelection(){
  const picker=$('mediaLibraryPicker');
  if(!picker) return settingsCache.trimemedia_sync_libraries || 'all';
  const checked=[...picker.querySelectorAll('input[type="checkbox"]:checked')].map(input=>input.value);
  if(!checked.length || checked.includes('all')) return 'all';
  return checked.join(',');
}

function renderMediaLibraryPicker(libraries=[],selected='all'){
  const picker=$('mediaLibraryPicker');
  if(!picker) return;
  const selectedSet=new Set(String(selected||'all').split(',').map(s=>s.trim()).filter(Boolean));
  const allSelected=!selectedSet.size || selectedSet.has('all');
  const options=(libraries||[]).map(lib=>{
    const value=lib.id || lib.guid || lib.name || '';
    const label=lib.name || value || '-';
    return `<label><input type="checkbox" value="${attrEscape(value)}" ${allSelected||selectedSet.has(String(value))?'checked':''}/> ${escapeHtml(label)}</label>`;
  }).join('');
  picker.innerHTML=`
    <label><input type="checkbox" value="all" ${allSelected?'checked':''}/> 全部</label>
    ${options || '<div class="media-library-empty">测试连接后可刷新媒体库</div>'}
  `;
  picker.querySelectorAll('input[type="checkbox"]').forEach(input=>{
    input.addEventListener('change',()=>{
      if(input.value==='all' && input.checked){
        picker.querySelectorAll('input[type="checkbox"]').forEach(item=>{ if(item.value!=='all') item.checked=true; });
      }else if(input.value!=='all' && !input.checked){
        const all=picker.querySelector('input[value="all"]');
        if(all) all.checked=false;
      }
      updateMediaLibrarySelectedText();
    });
  });
  updateMediaLibrarySelectedText();
}

function updateMediaLibrarySelectedText(){
  const text=$('mediaLibrarySelectedText');
  const picker=$('mediaLibraryPicker');
  if(!text || !picker) return;
  const checked=[...picker.querySelectorAll('input[type="checkbox"]:checked')];
  if(!checked.length || checked.some(item=>item.value==='all')){
    text.textContent='全部';
    return;
  }
  text.textContent=checked.slice(0,2).map(item=>item.parentElement.textContent.trim()).join('、')+(checked.length>2?` 等 ${checked.length} 个`:'');
}

function closeMediaServerModal(){
  $('mediaServerModal')?.classList.add('hidden');
}

window.toggleMediaServerMenu=function(event){
  event.stopPropagation();
  const menu=event.currentTarget.closest('.drive-actions-menu');
  document.querySelectorAll('.media-server-actions.open').forEach(item=>{ if(item!==menu) item.classList.remove('open'); });
  menu?.classList.toggle('open');
};

async function saveMediaServerSettings(closeAfter=true){
  const body=collectMediaServerSettings();
  await api('/api/settings',{method:'POST',body});
  settingsCache=Object.assign({},settingsCache,body);
  if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='已保存';
  if($('settingsMsg')) $('settingsMsg').textContent='媒体服务器设置已保存';
  if(closeAfter) closeMediaServerModal();
  await loadMediaServerOverview();
}

window.testCurrentMediaServer=async function(){
  document.querySelectorAll('.media-server-actions.open').forEach(item=>item.classList.remove('open'));
  const box=$('mediaServerOverview');
  if(box) box.innerHTML='<div class="activity-empty">正在测试媒体服务器...</div>';
  try{
    const data=await api('/api/media-servers/test',{method:'POST',body:mediaServerPayload()});
    renderMediaServerOverview(data);
    if(data.ok){
      mediaServerLibraryCache=data.libraries||[];
      renderMediaLibraryPicker(mediaServerLibraryCache,collectMediaLibrarySelection());
    }
    if($('mediaServerModalResult')) $('mediaServerModalResult').textContent=data.ok?'连接成功':'连接失败：'+(data.message||'');
    if($('settingsMsg')) $('settingsMsg').textContent=data.ok?'媒体服务器连接成功':'媒体服务器连接失败：'+(data.message||'');
  }catch(e){
    renderMediaServerOverview({ok:false,message:e.message});
    if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='连接失败：'+e.message;
  }
};

window.toggleCurrentMediaServer=async function(){
  document.querySelectorAll('.media-server-actions.open').forEach(item=>item.classList.remove('open'));
  const enabled=(settingsCache.mediaserver_enabled||'true')==='false';
  settingsCache.mediaserver_enabled=enabled?'true':'false';
  if($('mediaserver_enabled')) $('mediaserver_enabled').checked=enabled;
  await api('/api/settings',{method:'POST',body:{mediaserver_enabled:settingsCache.mediaserver_enabled}});
  await loadMediaServerOverview();
};

window.deleteCurrentMediaServer=async function(){
  document.querySelectorAll('.media-server-actions.open').forEach(item=>item.classList.remove('open'));
  const body={
    mediaserver_enabled:'false',
    mediaserver_name:'',
    mediaserver_type:'trimemedia',
    trimemedia_host:'',
    trimemedia_play_host:'',
    trimemedia_username:'',
    trimemedia_password:'',
    trimemedia_sync_libraries:'all'
  };
  await api('/api/settings',{method:'POST',body});
  settingsCache=Object.assign({},settingsCache,body);
  closeMediaServerModal();
  renderMediaServerOverview({ok:false,message:'未配置媒体服务器'});
};

function $(id){return document.getElementById(id)}
function show(id){$(id).classList.remove('hidden')}
function hide(id){$(id).classList.add('hidden')}
function escapeHtml(s){return String(s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function attrEscape(s){return escapeHtml(s).replace(/'/g,'&#39;')}

async function api(path,opts={}){
  opts.headers=opts.headers||{};
  if(token) opts.headers.Authorization='Bearer '+token;
  if(opts.body&&!(opts.body instanceof FormData)){
    opts.headers['Content-Type']='application/json';
    opts.body=JSON.stringify(opts.body);
  }
  const res=await fetch(path,opts);
  if(!res.ok) throw new Error((await res.text()).slice(0,300));
  return res.json();
}

function setLoggedIn(v){
  document.body.classList.toggle('is-authenticated',!!v);
  document.body.classList.toggle('auth-only',!v);
  document.body.classList.remove('mobile-nav-open');
  if(v){
    hide('loginPage'); show('mainPage'); show('logout');
    initShellInteractions();
    initFilters();
    loadProfile();
    loadSettings();
    loadDashboard();
    loadTasks();
    setTimeout(()=>{ if(typeof loadDriveQuota==='function') loadDriveQuota(); },1000);
  }else{
    show('loginPage'); hide('mainPage'); hide('logout');
  }
}

function initShellInteractions(){
  enhanceSidebarLabels();
  applySidebarState();
  bindSidebarToggle();
  bindMobileNavDismiss();
  bindGlobalSearchModal();
  bindProfile();
  renderSearchLanding();
}

function enhanceSidebarLabels(){
  const iconMap={
    dashboard:'⌂',
    search:'⌕',
    recommend:'☆',
    explore:'◉',
    tasks:'⇩',
    'mp-bridge':'⌘',
    logs:'◷',
    settings:'⚙'
  };
  document.querySelectorAll('.mp-nav button').forEach(btn=>{
    if(btn.dataset.enhanced) return;
    const raw=(btn.textContent||'').trim();
    btn.dataset.icon=iconMap[btn.dataset.tab] || raw.slice(0,1) || '•';
    btn.dataset.label=raw.slice(1).trim()||raw;
    btn.innerHTML=`<span class="nav-icon">${escapeHtml(btn.dataset.icon)}</span><span class="nav-label">${escapeHtml(btn.dataset.label)}</span>`;
    btn.dataset.enhanced='1';
  });
}

function applySidebarState(){
  const collapsed=localStorage.getItem('cloudpilot_sidebar_collapsed')==='1';
  document.body.classList.toggle('sidebar-collapsed',collapsed);
  if(isMobileShell()) document.body.classList.remove('sidebar-collapsed');
  const btn=$('sidebarToggle');
  if(btn) btn.title=collapsed?'Expand sidebar':'Collapse sidebar';
}

function isMobileShell(){
  return window.matchMedia && window.matchMedia('(max-width: 900px)').matches;
}

function closeMobileNav(){
  document.body.classList.remove('mobile-nav-open');
}

function bindSidebarToggle(){
  const btn=$('sidebarToggle');
  if(!btn || btn.dataset.ready) return;
  btn.onclick=()=>{
    if(isMobileShell()){
      document.body.classList.toggle('mobile-nav-open');
      btn.title=document.body.classList.contains('mobile-nav-open')?'Close menu':'Open menu';
      return;
    }
    const next=!document.body.classList.contains('sidebar-collapsed');
    document.body.classList.toggle('sidebar-collapsed',next);
    localStorage.setItem('cloudpilot_sidebar_collapsed',next?'1':'0');
    btn.title=next?'Expand sidebar':'Collapse sidebar';
  };
  btn.dataset.ready='1';
}

function bindMobileNavDismiss(){
  if(document.body.dataset.mobileNavReady) return;
  const backdrop=document.createElement('button');
  backdrop.type='button';
  backdrop.className='mobile-nav-backdrop';
  backdrop.setAttribute('aria-label','Close menu');
  backdrop.onclick=closeMobileNav;
  document.body.appendChild(backdrop);
  document.querySelectorAll('.mp-nav button').forEach(btn=>{
    btn.addEventListener('click',()=>{ if(isMobileShell()) closeMobileNav(); });
  });
  window.addEventListener('resize',()=>{
    if(!isMobileShell()) closeMobileNav();
    applySidebarState();
  });
  document.body.dataset.mobileNavReady='1';
}

function bindGlobalSearchModal(){
  const openBtn=$('openGlobalSearch');
  const overlay=$('globalSearchOverlay');
  const input=$('modalSearchInput');
  const submit=$('modalSearchSubmit');
  if(!openBtn || !overlay || openBtn.dataset.ready) return;

  openBtn.onclick=()=>openSearchModal();
  overlay.onclick=e=>{ if(e.target===overlay) closeSearchModal(); };
  submit.onclick=()=>submitModalSearch();
  input.onkeydown=e=>{
    if(e.key==='Enter') submitModalSearch();
    if(e.key==='Escape') closeSearchModal();
  };
  document.addEventListener('keydown',e=>{
    if((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==='k'){
      e.preventDefault();
      openSearchModal();
    }else if(e.key==='Escape' && modalSearchOpen){
      closeSearchModal();
    }
  });
  openBtn.dataset.ready='1';
}

function openSearchModal(){
  const overlay=$('globalSearchOverlay');
  const input=$('modalSearchInput');
  if(!overlay || !input) return;
  modalSearchOpen=true;
  renderRecentSearches();
  overlay.classList.remove('hidden');
  document.body.classList.add('search-modal-open');
  input.value=($('keyword')?.value||'').trim();
  setTimeout(()=>input.focus(),40);
}

function closeSearchModal(){
  $('globalSearchOverlay')?.classList.add('hidden');
  document.body.classList.remove('search-modal-open');
  modalSearchOpen=false;
}

function startCandidateSearch(q){
  const value=String(q||'').trim();
  if(!value) return false;
  rememberSearch(value);
  closeSearchModal();
  selectedMediaMeta=null;
  resourceSearchPending=false;
  document.querySelector('[data-tab="search"]')?.click();
  if($('keyword')) $('keyword').value=value;
  hideSearchLanding();
  runSearch();
  return false;
}

function submitModalSearch(q=null){
  const value=String(q ?? $('modalSearchInput')?.value ?? '').trim();
  if(!value) return;
  startCandidateSearch(value);
}

function recentSearches(){
  try{return JSON.parse(localStorage.getItem('cloudpilot_recent_searches')||'[]').slice(0,8)}
  catch(e){return []}
}

function rememberSearch(q){
  const next=[q,...recentSearches().filter(x=>x!==q)].slice(0,8);
  localStorage.setItem('cloudpilot_recent_searches',JSON.stringify(next));
  renderSearchLanding();
}

function renderRecentSearches(){
  const box=$('modalRecentSearches');
  if(!box) return;
  const list=recentSearches();
  box.innerHTML=list.length
    ? list.map(q=>`<button type="button" data-query="${attrEscape(q)}">⌕ ${escapeHtml(q)}</button>`).join('')
    : '<span class="modal-empty">暂无最近搜索</span>';
  box.querySelectorAll('[data-query]').forEach(btn=>{
    btn.onclick=()=>submitModalSearch(btn.dataset.query);
  });
}

function renderSearchLanding(){
  if(!$('searchLanding')) return;
  const quick=['流浪地球','加勒比海盗','阿凡达','钢铁侠','庆余年','凡人修仙传'];
  const quickBox=$('searchQuickChips');
  if(quickBox){
    quickBox.innerHTML=quick.map(q=>`<button type="button" data-query="${attrEscape(q)}">⌕ ${escapeHtml(q)}</button>`).join('');
  }

  const recentBox=$('searchLandingRecent');
  if(recentBox){
    const list=recentSearches();
    recentBox.innerHTML=list.length
      ? list.slice(0,5).map(q=>`<button type="button" data-query="${attrEscape(q)}"><span>⌕</span><strong>${escapeHtml(q)}</strong></button>`).join('')
      : '<div class="landing-empty">暂无最近搜索</div>';
  }

  document.querySelectorAll('#searchLanding [data-query]').forEach(btn=>{
    btn.onclick=()=>submitModalSearch(btn.dataset.query);
  });

  const drives=configuredDrives();
  if($('searchDriveSummary')) $('searchDriveSummary').textContent=drives.length ? `已配置 ${drives.length} 个网盘` : '未配置网盘';
  if($('searchDriveChips')){
    $('searchDriveChips').innerHTML=drives.length
      ? drives.map(d=>`<span>${diskLogoHtml(d)}${escapeHtml(driveNames[d]||d)}</span>`).join('')
      : '<button type="button" id="searchConfigureDrives">去配置网盘</button>';
    $('searchConfigureDrives')?.addEventListener('click',()=>{
      document.querySelector('[data-tab="settings"]')?.click();
      if(typeof switchSettingsTab==='function') switchSettingsTab('drives');
    });
  }
}

function showSearchLanding(){
  setSearchBackdrop('');
  $('searchLanding')?.classList.remove('hidden');
  renderSearchLanding();
}

function hideSearchLanding(){
  $('searchLanding')?.classList.add('hidden');
}

function setSearchBackdrop(src){
  const page=$('tab-search');
  if(!page) return;
  if(src){
    page.style.setProperty('--search-bg',`url("${String(src).replace(/"/g,'%22')}")`);
    page.classList.add('search-has-bg');
  }else{
    page.style.removeProperty('--search-bg');
    page.classList.remove('search-has-bg');
  }
}

$('loginBtn').onclick=async()=>{
  const fd=new FormData();
  fd.append('username',$('username').value);
  fd.append('password',$('password').value);
  $('loginBtn').disabled=true;
  $('loginMsg').textContent='';
  try{
    const data=await api('/api/auth/login',{method:'POST',body:fd});
    token=data.access_token;
    const remember=$('rememberLogin')?.checked !== false;
    localStorage.removeItem('cloudpilot_token');
    sessionStorage.removeItem('cloudpilot_token');
    if(remember) localStorage.setItem('cloudpilot_token',token);
    else sessionStorage.setItem('cloudpilot_token',token);
    if($('password')) $('password').value='';
    setLoggedIn(true);
  }catch(e){
    $('loginMsg').textContent='登录失败：'+e.message;
  }finally{
    $('loginBtn').disabled=false;
  }
};

$('logout').onclick=()=>{
  token='';
  localStorage.removeItem('cloudpilot_token');
  sessionStorage.removeItem('cloudpilot_token');
  currentUser=null;
  setLoggedIn(false);
};

function avatarMarkup(user, cls='profile-avatar'){
  const name=(user?.username||'C').slice(0,1).toUpperCase();
  if(user?.avatar) return `<img src="${user.avatar}" alt="${escapeHtml(user.username||'avatar')}"/>`;
  return escapeHtml(name);
}

function applyProfile(user){
  currentUser=user||currentUser;
  if(!currentUser) return;
  if($('profileName')) $('profileName').textContent=currentUser.username||'admin';
  if($('dropUserName')) $('dropUserName').textContent=currentUser.username||'admin';
  if($('profileAvatar')) $('profileAvatar').innerHTML=avatarMarkup(currentUser);
  if($('profilePreviewAvatar')) $('profilePreviewAvatar').innerHTML=avatarMarkup(currentUser,'profile-preview-avatar');
  if($('profileUsername')) $('profileUsername').value=currentUser.username||'';
}

async function loadProfile(){
  try{
    const user=await api('/api/profile');
    applyProfile(user);
  }catch(e){}
}

function openProfile(){
  applyProfile(currentUser);
  $('profileOverlay')?.classList.remove('hidden');
  document.body.classList.add('profile-open');
}

function closeProfile(){
  $('profileOverlay')?.classList.add('hidden');
  document.body.classList.remove('profile-open');
  if($('profileMsg')) $('profileMsg').textContent='';
}

function bindProfile(){
  const btn=$('profileButton');
  if(!btn || btn.dataset.ready) return;
  btn.onclick=e=>{
    e.stopPropagation();
    $('userDropdown')?.classList.toggle('show');
  };
  document.addEventListener('click',e=>{
    if(!e.target.closest('#profileButton') && !e.target.closest('#userDropdown')){
      $('userDropdown')?.classList.remove('show');
    }
  });
  document.querySelectorAll('[data-profile-action="open"]').forEach(item=>{
    item.addEventListener('click',()=>{
      $('userDropdown')?.classList.remove('show');
      openProfile();
    });
  });
  document.querySelectorAll('[data-tab-shortcut]').forEach(item=>{
    item.addEventListener('click',()=>{
      const target=item.dataset.tabShortcut;
      $('userDropdown')?.classList.remove('show');
      document.querySelector(`.side-nav button[data-tab="${target}"]`)?.click();
    });
  });
  $('dropdownLogout')?.addEventListener('click',()=>{
    $('logout')?.click();
  });
  $('closeProfile')?.addEventListener('click',closeProfile);
  $('profileOverlay')?.addEventListener('click',e=>{ if(e.target===$('profileOverlay')) closeProfile(); });
  $('avatarUpload')?.addEventListener('change',async e=>{
    const file=e.target.files?.[0];
    if(!file) return;
    const fd=new FormData();
    fd.append('file',file);
    try{
      const data=await api('/api/profile/avatar',{method:'POST',body:fd});
      applyProfile(data.user);
      $('profileMsg').textContent='头像已更新';
    }catch(err){ $('profileMsg').textContent='头像更新失败：'+err.message; }
  });
  $('saveProfile')?.addEventListener('click',async()=>{
    try{
      const data=await api('/api/profile',{method:'POST',body:{username:$('profileUsername')?.value||''}});
      if(data.access_token){
        token=data.access_token;
        if(localStorage.getItem('cloudpilot_token')) localStorage.setItem('cloudpilot_token',token);
        else sessionStorage.setItem('cloudpilot_token',token);
      }
      applyProfile(data.user);
      $('profileMsg').textContent='个人信息已保存';
    }catch(err){ $('profileMsg').textContent='保存失败：'+err.message; }
  });
  $('savePassword')?.addEventListener('click',async()=>{
    try{
      await api('/api/profile/password',{method:'POST',body:{
        old_password:$('oldPassword')?.value||'',
        new_password:$('newPassword')?.value||''
      }});
      if($('oldPassword')) $('oldPassword').value='';
      if($('newPassword')) $('newPassword').value='';
      $('profileMsg').textContent='密码已更新';
    }catch(err){ $('profileMsg').textContent='密码更新失败：'+err.message; }
  });
  btn.dataset.ready='1';
}

if($('togglePassword')){
  $('togglePassword').onclick=()=>{
    const input=$('password');
    if(!input) return;
    input.type=input.type==='password'?'text':'password';
  };
}

['username','password'].forEach(id=>{
  const input=$(id);
  if(input) input.addEventListener('keydown',e=>{
    if(e.key==='Enter') $('loginBtn')?.click();
  });
});

document.querySelectorAll('.side-nav button').forEach(btn=>{
  btn.onclick=()=>{
    const tab=btn.dataset.tab;
    const settingTarget=btn.dataset.settingTarget;
    document.querySelectorAll('.side-nav button').forEach(b=>b.classList.remove('active'));
    btn.classList.add('active');
    document.querySelectorAll('.tab').forEach(t=>t.classList.add('hidden'));
    show('tab-'+tab);
    setCp2PageTitle(tab, settingTarget==='drives'?'资源资产中心':undefined);

    if(tab==='recommend' && typeof loadRecommend==='function'){
      bindRecommendExplore();
      loadRecommend();
    }
    if(tab==='explore' && typeof loadDiscover==='function'){
      bindRecommendExplore();
      loadGenres();
      loadDiscover();
    }
    if(tab==='dashboard' && typeof loadDashboard==='function') loadDashboard();
    if(tab==='tasks' && typeof loadTasks==='function') loadTasks();
    if(tab==='settings'){
      bindSettingsTabs();
      bindSettingsV2Buttons();
      if(settingTarget && typeof switchSettingsTab==='function') switchSettingsTab(settingTarget);
      if(settingTarget==='drives' && typeof loadDriveQuota==='function') loadDriveQuota();
      if(settingTarget==='plugin' && typeof loadMpBridgeLogs==='function'){
        bindMpLogButtons();
        loadMpBridgeLogs();
      }
    }
    if(tab==='logs' && typeof loadGlobalLogs==='function') loadGlobalLogs();
  };
});

function configuredDrives(){
  return configDrives.filter(d=>!!(
    settingsCache[d+'_cookie'] ||
    settingsCache[d+'_token'] ||
    settingsCache[d+'_target_dir']
  ));
}

function isDriveConfigured(disk){
  return configuredDrives().includes((disk||'').toLowerCase());
}

function initFilters(){
  if(!$('filterDisk') || $('filterDisk').dataset.ready) return;

  $('filterDisk').innerHTML=drives.map(d=>`<option value="${d}">${driveNames[d]||d}</option>`).join('');
  $('filterQuality').innerHTML=qualityFilters.map(q=>`<option value="${q}">${q||'全部质量'}</option>`).join('');
  $('filterSort').innerHTML=`
    <option value="default">默认排序</option>
    <option value="newest">最新优先</option>
    <option value="oldest">最早优先</option>
    <option value="disk">按网盘类型</option>
    <option value="title">按标题</option>
    <option value="password">有提取码优先</option>
  `;

  ['filterDisk','filterQuality','filterSort','filterInclude','filterExclude'].forEach(id=>{
    $(id).oninput=applyFilters;
    $(id).onchange=applyFilters;
  });

  const activateResultTab=(activeBtn, activeWrap)=>{
    ['configuredTabBtn','unconfiguredTabBtn'].forEach(id=>$(id)?.classList.remove('active'));
    ['resultsConfiguredWrap','resultsUnconfiguredWrap'].forEach(id=>hide(id));
    $(activeBtn)?.classList.add('active');
    show(activeWrap);
  };

  $('configuredTabBtn').onclick=()=>activateResultTab('configuredTabBtn','resultsConfiguredWrap');
  $('unconfiguredTabBtn').onclick=()=>activateResultTab('unconfiguredTabBtn','resultsUnconfiguredWrap');

  $('filterDisk').dataset.ready='1';
}

function itemText(x){
  const raw=x.raw||{};
  return [
    x.title,x.note,x.url,x.password,
    raw.note,raw.title,raw.url,raw.source
  ].filter(v=>v!==undefined&&v!==null).join(' ').toLowerCase();
}

function itemTime(x){
  const t=x.datetime||x.raw?.datetime||'';
  const ms=Date.parse(t);
  return Number.isFinite(ms)?ms:0;
}



function cleanGroupTitle(text){
  let s=String(text||'').toLowerCase();

  s=s.replace(/https?:\/\/\S+/g,' ');
  s=s.replace(/[《》“”"']/g,' ');
  s=s.replace(/【[^】]+】|\[[^\]]+\]|\([^\)]*\)/g,' ');
  s=s.replace(/简介[:：].*$/g,' ');
  s=s.replace(/描述[:：].*$/g,' ');
  s=s.replace(/标签[:：].*$/g,' ');
  s=s.replace(/文件大小.*$/g,' ');
  s=s.replace(/大小[:：]?\s*\d+(?:\.\d+)?\s*(tb|gb|g|mb)/ig,' ');

  s=s.replace(/全\s*\d+\s*部/g,' ');
  s=s.replace(/第\s*\d+\s*季/g,' ');
  s=s.replace(/s\d{1,2}e?\d{0,3}/ig,' ');
  s=s.replace(/\d+(?:\.\d+)?\s*(tb|gb|g|mb)/ig,' ');

  s=s.replace(/\b(4k|8k|uhd|2160p|1080p|720p|hdr10\+?|hdr|dv|remux|bluray|bdrip|web-dl|webrip|x265|h265|h264|imax|web|hq|sdr|atmos|dts|truehd|aac)\b/ig,' ');
  s=s.replace(/蓝光|原盘|高码率|中字|字幕|国英双语|内封|合集|系列|珍藏|收藏|版本|帧|120帧|60帧|枪版|抢先|国语|粤语|英语|双语|简繁|简中|繁中/g,' ');

  s=s.replace(/[^\u4e00-\u9fa5a-z0-9]+/g,' ');
  s=s.replace(/\s+/g,' ').trim();

  if(s.includes('流浪地球2')) return '流浪地球2';
  if(s.includes('流浪地球')) return '流浪地球';

  return s.slice(0,40);
}


function isInvalidResource(item){
  const raw=item.raw||{};
  const title=String(item.title||raw.note||raw.title||'').trim();
  const url=String(item.url||item.share_url||raw.url||'').trim();
  const text=[title,url].filter(Boolean).join(' ');

  if(!url) return true;
  if(title.length < 2) return true;
  if(/^https?:\/\//.test(title)) return true;

  return /失效|已取消|分享不存在|链接不存在|资源不存在|已删除|违规|无法访问|not found|expired|error 404|404/i.test(text);
}

function mediaMergeKey(text){
  const t=String(text||'').toLowerCase();

  if(/流浪地球\s*2|流浪地球2|the wandering earth 2/i.test(t)) return '流浪地球2';
  if(/流浪地球|the wandering earth/i.test(t)) return '流浪地球';

  const kw=($('keyword')?.value||'').trim().toLowerCase();
  if(kw && t.includes(kw)) return kw;

  let c=cleanGroupTitle(t);
  c=c.replace(/剧情简介|简介|描述|标签|电影|电视剧|资源名称|名称/g,' ');
  c=c.replace(/\s+/g,' ').trim();
  return c;
}


function groupResults(items){
  items=items.filter(x=>!isInvalidResource(x));

  const kw=($('keyword')?.value||'').trim();
  const mainKey=kw ? `search:${kw}` : 'search:all';

  let bestTmdb=null;
  for(const item of items){
    const tmdb=item.tmdb||{};
    if(tmdb.tmdb_id){
      bestTmdb=item;
      break;
    }
  }

  const base=bestTmdb||items[0]||{};
  const tmdb=base.tmdb||{};

  const group={
    key:mainKey,
    alias:kw,
    title:base.tmdb_title||tmdb.tmdb_title||kw||base.title||'搜索结果',
    year:base.year||tmdb.tmdb_year||'',
    poster:base.poster||tmdb.tmdb_poster||'',
    overview:base.overview||tmdb.tmdb_overview||'',
    rating:base.rating||tmdb.tmdb_rating||'',
    media_type:base.media_type||'电影',
    category:base.category||'未分类',
    sources:[]
  };

  // 海报、简介、评分共享：任意资源匹配到就补上
  for(const item of items){
    const t=item.tmdb||{};
    if(!group.poster && (item.poster||t.tmdb_poster)) group.poster=item.poster||t.tmdb_poster;
    if(!group.overview && (item.overview||t.tmdb_overview)) group.overview=item.overview||t.tmdb_overview;
    if(!group.rating && (item.rating||t.tmdb_rating)) group.rating=item.rating||t.tmdb_rating;
    if(!group.year && (item.year||t.tmdb_year)) group.year=item.year||t.tmdb_year;
    if((!group.title || group.title===kw) && (item.tmdb_title||t.tmdb_title)) group.title=item.tmdb_title||t.tmdb_title;
    if(group.category==='未分类' && item.category) group.category=item.category;
    if(group.media_type==='电影' && item.media_type) group.media_type=item.media_type;

    group.sources.push(item);
  }

  group.sources.sort((a,b)=>{
    const qa=qualityScore(a);
    const qb=qualityScore(b);
    if(qb!==qa) return qb-qa;
    return itemTime(b)-itemTime(a);
  });

  return group.sources.length ? [group] : [];
}

function parseQuality(item){
  const raw=item.raw||{};
  const text=[
    item.title,
    raw.note,
    raw.title
  ].filter(Boolean).join(' ');

  const tags=[];

  if(/(2160p|4k|uhd)/i.test(text)) tags.push('4K');
  else if(/1080p/i.test(text)) tags.push('1080P');
  else if(/720p/i.test(text)) tags.push('720P');

  if(/remux/i.test(text)) tags.push('REMUX');
  else if(/原盘|bdiso|bdmv/i.test(text)) tags.push('原盘');
  else if(/web[-\s]?dl/i.test(text)) tags.push('WEB-DL');
  else if(/bdrip|bluray|蓝光/i.test(text)) tags.push('蓝光');
  else if(/hdtv/i.test(text)) tags.push('HDTV');

  if(/dolby vision|杜比视界|\bdv\b/i.test(text)) tags.push('DV');
  if(/\bhdr10\+?\b|hdr/i.test(text)) tags.push('HDR');
  if(/imax/i.test(text)) tags.push('IMAX');

  if(/atmos|杜比全景声/i.test(text)) tags.push('Atmos');
  if(/\bdts\b|dts[-\s]?hd|dts[-\s]?x/i.test(text)) tags.push('DTS');

  const sizeMatch=text.match(/(?:大小|size|文件大小)?[:：]?\s*(\d+(?:\.\d+)?)\s*(TB|GB|G|MB)\b/i);
  let size='';
  if(sizeMatch){
    let unit=sizeMatch[2].toUpperCase();
    if(unit==='G') unit='GB';
    size=`${sizeMatch[1]}${unit}`;
  }

  const episodeMatch=text.match(/(全\s*\d+\s*集|第\s*\d+\s*季|S\d{1,2})/i);
  const episode=episodeMatch ? episodeMatch[1].replace(/\s+/g,'') : '';

  return {tags:[...new Set(tags)], size, episode};
}





function qualityScore(item){
  const q=parseQuality(item);
  let score=0;

  const add=(key,hit)=>{
    if(hit) score += getWeight(key);
  };

  add('configured', isDriveConfigured(item.disk_type));

  add('disc', q.tags.includes('原盘'));
  add('remux', q.tags.includes('REMUX'));
  add('dv', q.tags.includes('DV'));
  add('hdr', q.tags.includes('HDR'));
  add('atmos', q.tags.includes('Atmos'));
  add('dts', q.tags.includes('DTS'));
  add('k4', q.tags.includes('4K'));
  add('p1080', q.tags.includes('1080P'));

  if(q.size){
    const m=q.size.match(/(\d+(?:\.\d+)?)(TB|GB|MB)/i);
    if(m){
      let n=parseFloat(m[1]);
      const u=m[2].toUpperCase();
      if(u==='TB') n*=1024;
      if(u==='MB') n/=1024;

      // 文件大小只在“文件大小”优先级位置参与排序，不再无限放大
      score += getWeight('size') * Math.min(n,300) / 300;
    }
  }

  return score;
}

function diskLogoHtml(disk){
  const src=driveLogo[(disk||'').toLowerCase()];
  if(src) return `<img class="disk-logo" src="${src}" onerror="this.style.display='none'"/>`;
  return `<span class="disk-logo-fallback">${escapeHtml(driveNames[disk]||disk||'?')}</span>`;
}



function resourceDedupeKey(item){
  const q=parseQuality(item);
  const disk=(item.disk_type||'').toLowerCase();
  const code=(item.password||item.share_code||'').toLowerCase();
  const title=cleanGroupTitle(sourceTitle(item)).toLowerCase();
  const size=(q.size||'').toLowerCase();
  const tags=q.tags.join('-').toLowerCase();
  return [disk,size,code,title.slice(0,28),tags].join('|');
}

function dedupeSources(items){
  const map=new Map();

  for(const item of items){
    const key=resourceDedupeKey(item);
    if(!map.has(key)){
      map.set(key,item);
    }else{
      const old=map.get(key);
      if(qualityScore(item)>qualityScore(old)) map.set(key,item);
    }
  }

  return Array.from(map.values());
}

function sourceTitle(item){
  const raw = item.raw || {};
  let t = raw.note || raw.title || item.title || '未命名资源';

  t = String(t)
    .replace(/简介[:：].*$/,'')
    .replace(/描述[:：].*$/,'')
    .replace(/标签[:：].*$/,'')
    .replace(/资源名称[:：]/g,'')
    .replace(/名称[:：]/g,'')
    .replace(/\s+/g,' ')
    .trim();

  return t;
}



function normalizeMediaName(text){
  return String(text||'')
    .toLowerCase()
    .replace(/the wandering earth/ig,'\u6d41\u6d6a\u5730\u7403')
    .replace(/[\u300a\u300b\u201c\u201d\"'\u3010\u3011\[\]\uff08\uff09()]/g,' ')
    .replace(/\u4e00/g,'1').replace(/\u4e8c/g,'2').replace(/\u4e09/g,'3')
    .replace(/\u56db/g,'4').replace(/\u4e94/g,'5').replace(/\u516d/g,'6')
    .replace(/\u4e03/g,'7').replace(/\u516b/g,'8').replace(/\u4e5d/g,'9')
    .replace(/\u5341/g,'10')
    .replace(/[^\u4e00-\u9fa5a-z0-9]+/g,'')
    .trim();
}
function queryBaseName(query){
  return normalizeMediaName(query).replace(/[0-9]+$/,'');
}

function sourceMediaName(item){
  const base=queryBaseName($('keyword')?.value||'');
  const normalized=normalizeMediaName(sourceTitle(item));
  if(base){
    const m=normalized.match(new RegExp(base+'[0-9]*'));
    if(m) return m[0];
  }
  return normalized.slice(0,40);
}

function isExactSearchMatch(item){
  const query=normalizeMediaName($('keyword')?.value||'');
  if(!query) return true;
  return sourceMediaName(item)===query;
}

function isExactSimilarMedia(item){
  const query=normalizeMediaName($('keyword')?.value||'');
  const title=normalizeMediaName(item.title||item.tmdb_title||'');
  const original=normalizeMediaName(item.original_title||'');
  if(!query) return false;
  if(title===query || original===query) return true;
  if(/[1]$/.test(String($('keyword')?.value||'')) && title===queryBaseName(query)) return true;
  return false;
}

function renderMediaCandidates(items){
  const seen=new Set();
  const list=[];
  for(const item of items||[]){
    if(!item.poster) continue;
    const key=`${item.media_type||''}:${item.tmdb_id||item.title||''}`;
    if(seen.has(key)) continue;
    seen.add(key);
    list.push(item);
  }

  setSearchBackdrop((selectedMediaMeta && selectedMediaMeta.poster) || list[0]?.poster || '');
  $('mediaCandidatesCount').textContent='\u66f4\u591a \u203a';
  $('mediaCandidatesCount').title=`${list.length} \u4e2a`;
  $('mediaCandidatesGrid').innerHTML=list.map((item,index)=>{
    const title=attrEscape(item.title||'');
    const hrefTitle=encodeURIComponent(item.title||'');
    const displayTitle=escapeHtml(item.title||'\u672a\u77e5\u5a92\u4f53');
    const year=item.year?`<span>${escapeHtml(item.year)}</span>`:'';
    const rating=item.rating?`<span class="candidate-rating">${escapeHtml(String(item.rating).slice(0,3))}</span>`:'';
    return `
      <a class="media-candidate-card" href="#resource-search=${hrefTitle}&candidate=${index}" data-search-title="${title}" data-candidate-index="${index}">
        <span class="candidate-type">${mediaTypeLabel(item.media_type)}</span>
        ${rating}
        <img src="${escapeHtml(item.poster)}" alt="${displayTitle}" loading="lazy"/>
        <span class="candidate-title">${displayTitle}</span>
        <span class="candidate-meta">${year}</span>
      </a>
    `;
  }).join('') || '<div class="list-card">\u6ca1\u6709\u627e\u5230\u53ef\u9009\u7684\u76f8\u4f3c\u8d44\u6e90</div>';

  return list.length;
}

function hideSearchResults(){
  hide('filterCard');
  hide('resultsConfiguredWrap');
  hide('resultsUnconfiguredWrap');
}

function showCandidatePicker(count){
  show('mediaCandidatesWrap');
  hideSearchResults();
  if($('searchMsg')) $('searchMsg').textContent=count
      ? `\u627e\u5230 ${count} \u4e2a\u76f8\u4f3c\u8d44\u6e90\uff0c\u70b9\u4e00\u4e2a\u6d77\u62a5\u540e\u518d\u641c\u7d22\u53ef\u8f6c\u5b58\u8d44\u6e90`
      : '\u6ca1\u6709\u627e\u5230\u76f8\u4f3c\u5a92\u4f53\uff0c\u5df2\u76f4\u63a5\u5c55\u793a\u8d44\u6e90\u7ed3\u679c';
}

function showResourceResults(){
  hide('mediaCandidatesWrap');
  show('filterCard');
  $('configuredTabBtn')?.classList.add('active');
  $('unconfiguredTabBtn')?.classList.remove('active');
  applyFilters();
}



document.addEventListener('click', function(e){
  const candidate=e.target.closest('.media-candidate-card');
  if(!candidate) return;
});

document.addEventListener('keydown', function(e){
  const candidate=e.target.closest('.media-candidate-card');
  if(!candidate) return;
  if(e.key==='Enter' || e.key===' '){
    e.preventDefault();
    const title=candidate.dataset.searchTitle || '';
    const index=candidate.dataset.candidateIndex || '';
    if(title) window.location.hash='resource-search='+encodeURIComponent(title)+'&candidate='+encodeURIComponent(index);
  }
});

function legacySimilarMediaClick(e){
  const similar=e.target.closest('.similar-media-section');
  if(!similar) return;
  const title=similar.dataset.searchTitle || '';
  if(title) searchFromMedia(title);
}

document.addEventListener('click', legacySimilarMediaClick);

document.addEventListener('keydown', function(e){
  const similar=e.target.closest('.similar-media-section');
  if(!similar) return;
  if(e.key==='Enter' || e.key===' '){
    e.preventDefault();
    const title=similar.dataset.searchTitle || '';
    if(title) searchFromMedia(title);
  }
});

function applyFilters(){
  initFilters();

  const disk=$('filterDisk').value;
  const quality=$('filterQuality').value;
  const sort=$('filterSort').value;
  const include=$('filterInclude').value.trim().toLowerCase();
  const exclude=$('filterExclude').value.trim().toLowerCase();

  let items=[...allResults];

  if(disk && disk!=='all') items=items.filter(x=>(x.disk_type||'').toLowerCase()===disk);
  if(quality) items=items.filter(x=>itemText(x).includes(quality.toLowerCase()));

  if(include){
    const words=include.split(/\s+/).filter(Boolean);
    items=items.filter(x=>words.every(w=>itemText(x).includes(w)));
  }

  if(exclude){
    const words=exclude.split(/\s+/).filter(Boolean);
    items=items.filter(x=>words.every(w=>!itemText(x).includes(w)));
  }

  if(sort==='newest') items.sort((a,b)=>itemTime(b)-itemTime(a));
  if(sort==='oldest') items.sort((a,b)=>itemTime(a)-itemTime(b));
  if(sort==='disk') items.sort((a,b)=>(a.disk_type||'').localeCompare(b.disk_type||''));
  if(sort==='title') items.sort((a,b)=>(a.title||'').localeCompare(b.title||''));
  if(sort==='password') items.sort((a,b)=>(b.password?1:0)-(a.password?1:0));

  const exactItems=items.filter(isExactSearchMatch);
  const configured=exactItems.filter(x=>isDriveConfigured(x.disk_type));
  const unconfigured=exactItems.filter(x=>!isDriveConfigured(x.disk_type));

  $('configuredCount').textContent=configured.length;
  $('unconfiguredCount').textContent=unconfigured.length;

  sharePreviewQueue=[];
  renderResults(configured,'resultsConfigured',true);
  renderResults(unconfigured,'resultsUnconfigured',false);
  setTimeout(loadSharePreviews,0);

  if($('unconfiguredTabBtn').classList.contains('active')){
    hide('resultsConfiguredWrap');
    show('resultsUnconfiguredWrap');
  }else{
    show('resultsConfiguredWrap');
    hide('resultsUnconfiguredWrap');
  }

  if($('searchMsg')) $('searchMsg').textContent=`\u5171 ${allResults.length} \u6761\uff0c\u7cbe\u786e\u5339\u914d ${exactItems.length} \u6761\uff0c\u53ef\u4ee5\u8f6c\u5b58 ${configured.length} \u6761\uff0c\u4e0d\u53ef\u8f6c\u5b58 ${unconfigured.length} \u6761`;
}

function getSharedMediaMeta(){
  const kw=($('keyword')?.value||'').trim();
  if(selectedMediaMeta && normalizeMediaName(selectedMediaMeta.title)===normalizeMediaName(kw)){
    return {
      title:selectedMediaMeta.title||kw||'\u641c\u7d22\u7ed3\u679c',
      year:selectedMediaMeta.year||'',
      poster:selectedMediaMeta.poster||'',
      overview:selectedMediaMeta.overview||'',
      rating:selectedMediaMeta.rating||'',
      media_type:selectedMediaMeta.media_type||'movie',
      category:selectedMediaMeta.category||'\u672a\u5206\u7c7b'
    };
  }

  const best=allResults.find(x=>x.tmdb?.tmdb_id && (x.poster||x.tmdb?.tmdb_poster))
    || allResults.find(x=>x.tmdb?.tmdb_id)
    || allResults.find(x=>x.poster||x.tmdb?.tmdb_poster)
    || allResults[0]
    || {};

  const tmdb=best.tmdb||{};

  return {
    title:best.tmdb_title||tmdb.tmdb_title||kw||best.title||'搜索结果',
    year:best.year||tmdb.tmdb_year||'',
    poster:best.poster||tmdb.tmdb_poster||'',
    overview:best.overview||tmdb.tmdb_overview||'',
    rating:best.rating||tmdb.tmdb_rating||'',
    media_type:best.media_type||'电影',
    category:best.category||'未分类'
  };
}

function currentMatchTitle(){
  return (selectedMediaMeta && selectedMediaMeta.title) || ($('keyword')?.value||'').trim();
}

function sharePreviewKey(item){
  return [
    (item.disk_type||'').toLowerCase(),
    item.url||item.share_url||'',
    item.password||item.share_code||'',
    currentMatchTitle()
  ].join('|');
}

async function loadSharePreviews(){
  const nodes=[...document.querySelectorAll('.share-preview[data-preview-index]')];
  for(const node of nodes){
    const item=sharePreviewQueue[Number(node.dataset.previewIndex)];
    if(!item) continue;
    const disk=(item.disk_type||'').toLowerCase();
    const shareUrl=item.url||item.share_url||'';
    if(disk!=='quark' || !shareUrl || !isDriveConfigured(disk)){
      node.textContent='';
      continue;
    }
    const key=sharePreviewKey(item);
    try{
      let data=sharePreviewCache.get(key);
      if(!data){
        node.textContent='\u8bfb\u53d6\u4e2d...';
        data=await api('/api/share/preview',{method:'POST',body:{
          disk_type:item.disk_type,
          share_url:shareUrl,
          share_code:item.password||item.share_code||'',
          match_title:currentMatchTitle()
        }});
        sharePreviewCache.set(key,data);
      }
      if(data.ok){
        node.textContent=`\u5185\u542b ${data.total_count||0} \u9879 · \u5c06\u8f6c 1 \u9879`;
        if(data.match_name) node.title='\u5c06\u8f6c\u5b58\uff1a'+data.match_name;
      }else if(data.invalid){
        removeInvalidResourceCard(node);
      }else{
        node.textContent='\u672a\u80fd\u8bfb\u53d6\u5206\u4eab\u5185\u5bb9';
        node.title=data.message||'';
      }
    }catch(e){
      node.textContent='\u8bfb\u53d6\u5931\u8d25';
      node.title=e.message||'';
    }
  }
}

function removeInvalidResourceCard(node){
  const card=node.closest('.resource-card');
  const section=node.closest('.media-section');
  if(card) card.remove();
  if(section && !section.querySelector('.resource-card')) section.remove();
}

function renderResults(items,targetId,allowSave){
  const groups=groupResults(items);
  const shared=getSharedMediaMeta();
  setSearchBackdrop(shared.poster || '');
  groups.forEach(g=>{
    g.title=shared.title;
    g.year=shared.year;
    g.poster=shared.poster;
    g.overview=shared.overview;
    g.rating=shared.rating;
    g.media_type=shared.media_type;
    g.category=shared.category;
  });

  $(targetId).innerHTML=groups.map(group=>{
    return `
      <section class="media-section">
        <div class="media-hero-card">
          ${group.poster?`<img class="media-poster-large" src="${escapeHtml(group.poster)}" loading="lazy"/>`:''}
          <div class="media-info">
            <div class="media-title-large">${escapeHtml(group.title)} ${group.year?`(${escapeHtml(group.year)})`:''}</div>
            <div class="media-sub-large">
              ${escapeHtml(group.media_type)} · ${escapeHtml(group.category)}
              ${group.rating?` · ⭐ ${escapeHtml(String(group.rating).slice(0,3))}`:''}
            </div>
            ${group.overview?`<div class="media-overview-large">${escapeHtml(group.overview)}</div>`:''}
          </div>
        </div>

        <div class="resource-grid">
          ${group.sources.map(item=>{
            const link=item.url||item.share_url||'';
            const canSave=allowSave && isDriveConfigured(item.disk_type);
            const q=parseQuality(item);
            const previewIndex=sharePreviewQueue.push(item)-1;
            return `
              <article class="resource-card">
                <div class="resource-head compact">
                  <div class="disk-line">
                    ${diskLogoHtml(item.disk_type)}
                    <strong>${escapeHtml(driveNames[item.disk_type]||item.disk_type)}</strong>
                  </div>
                  ${q.size?`<div class="size-badge">${escapeHtml(q.size)}</div>`:''}
                </div>

                <div class="resource-name">${escapeHtml(sourceTitle(item))}</div>
                <div class="share-preview" data-preview-index="${previewIndex}"></div>

                <div class="quality-tags">
                  ${q.tags.map(t=>`<span>${escapeHtml(t)}</span>`).join('')}
                  ${q.episode?`<span>${escapeHtml(q.episode)}</span>`:''}
                </div>

                <div class="resource-actions">
                  ${canSave?`<button class="primary mini" onclick='saveCloud(${JSON.stringify(item).replaceAll("'","&#39;")})'>立即转存</button>`:''}
                  <button class="secondary mini" onclick="window.open('${escapeHtml(link)}','_blank')">打开链接</button>
                  ${(item.password||item.share_code)?`<span class="share-code">提取码 ${escapeHtml(item.password||item.share_code)}</span>`:''}
                </div>
              </article>            `;
          }).join('')}
        </div>
      </section>
    `;
  }).join('')||'<div class="list-card">没有资源</div>';
}

window.saveCloud=async(item)=>{
  try{
    const recognized=item.media_object || item.raw?.media_object || null;
    const mediaObject=recognized || {
      tmdb_id:item.tmdb_id || item.tmdb?.tmdb_id || null,
      title:item.tmdb_title || item.tmdb?.tmdb_title || item.title || '',
      original_title:item.tmdb?.tmdb_original_title || item.original_title || '',
      year:item.year || item.tmdb?.tmdb_year || '',
      media_type:item.media_type || item.tmdb?.media_type || '',
      season:item.season || null,
      episode:item.episode || null,
      category:item.category || item.tmdb?.category || '未分类',
      confidence:item.confidence || item.tmdb?.confidence || 0
    };
    const task=await api('/api/save',{method:'POST',body:{
      title:item.title,
      disk_type:item.disk_type,
      share_url:item.url||item.share_url,
      share_code:item.password||item.share_code||'',
      media_type:item.media_type||'',
      category:mediaObject.category||'',
      match_title:currentMatchTitle(),
      media_object:mediaObject,
      raw:Object.assign({},item.raw||{},{category:mediaObject.category||'',media_type:mediaObject.media_type||'',match_title:currentMatchTitle(),media_object:mediaObject})
    }});
    alert('转存结果：'+task.status+'\n'+task.message);
    loadTasks();
  }catch(e){alert('转存失败：'+e.message)}
};

async function runSearch(){
  const keywordEl=$('keyword');
  const keyword=(keywordEl?.value||'').trim();
  if($('searchMsg')) $('searchMsg').textContent='\u641c\u7d22\u4e2d...';
  const showResources=resourceSearchPending;
  resourceSearchPending=false;
  rememberSearch(keyword);
  if(!showResources) selectedMediaMeta=null;
  hideSearchLanding();
  hideSearchResults();
  hide('mediaCandidatesWrap');
  try{
    const data=await api('/api/search?keyword='+encodeURIComponent(keyword));
    allResults=data.items||[];
    similarMedia=data.similar_media||[];
    const candidateCount=renderMediaCandidates(similarMedia);
    if(showResources || candidateCount===0){
      showResourceResults();
      if(!showResources && candidateCount===0){
        if($('searchMsg')) $('searchMsg').textContent+='\uff0c\u672a\u627e\u5230\u53ef\u9009\u7684\u76f8\u4f3c\u5a92\u4f53';
      }
    }else{
      showCandidatePicker(candidateCount);
    }
  }catch(e){
    if($('searchMsg')) $('searchMsg').textContent='\u641c\u7d22\u5931\u8d25\uff1a'+e.message;
  }
}

if($('searchBtn')) $('searchBtn').onclick=runSearch;

function driveCardHtml(d){
  return `
    <div class="drive-card" data-drive-card="${d}">
      <div class="drive-head">
        <strong>${escapeHtml(driveNames[d]||d)}</strong>
        <button class="plain" onclick="removeDrive('${d}')">移除</button>
      </div>
      <label>Cookie<input id="${d}_cookie" placeholder="${driveNames[d]||d} Cookie"/></label>
      <label>Token<input id="${d}_token" placeholder="可留空"/></label>
      <label>目标目录<input id="${d}_target_dir" placeholder="目录ID/FID"/></label>
    </div>
  `;
}


function driveUsageMock(d){
  return driveQuotaCache[d] || {ok:false, message:'容量未同步', used:'--', total:'--', percent:0};
}

function driveFieldState(d, field){
  const value=(settingsCache[`${d}_${field}`] || '').trim();
  return {
    ok: !!value,
    label: field === 'target_dir' ? '目标目录' : field === 'cookie' ? 'Cookie' : 'Token'
  };
}

function driveConfigState(d){
  const cookie=driveFieldState(d,'cookie');
  const token=driveFieldState(d,'token');
  const target=driveFieldState(d,'target_dir');
  const credentialOk=cookie.ok || token.ok;
  const transferOk=target.ok;
  const done=[credentialOk,target.ok].filter(Boolean).length;
  return {
    cookie,
    token,
    target,
    credentialOk,
    transferOk,
    ready: credentialOk && transferOk,
    summary: credentialOk && transferOk ? '可转存' : credentialOk ? '缺少目标目录' : transferOk ? '缺少凭据' : '待配置',
    score: done
  };
}

function driveStatusClass(usage, config){
  if(!config.ready) return 'warning';
  if(usage.ok) return 'ok';
  return 'muted';
}

window.toggleDriveMenu=function(d,event){
  if(event) event.stopPropagation();
  document.querySelectorAll('.drive-actions-menu.open').forEach(menu=>{
    if(menu.dataset.driveMenu !== d) menu.classList.remove('open');
  });
  const menu=document.querySelector(`[data-drive-menu="${d}"]`);
  if(menu) menu.classList.toggle('open');
};

document.addEventListener('click',()=>{
  document.querySelectorAll('.drive-actions-menu.open').forEach(menu=>menu.classList.remove('open'));
});

async function loadDriveQuota(){
  try{
    console.log('loading drive quota...');
    driveQuotaCache=await api('/api/cloud-drives/quota');
    console.log('drive quota result',driveQuotaCache);
    renderDriveSettings();
  }catch(e){
    console.error('drive quota load failed',e);
  }
}

function renderDriveSettings(){
  const wrap=$('driveCards') || $('driveSettings');
  if(!wrap) return;

  const existing=configuredDrives();

  wrap.className='drive-cards';

  wrap.innerHTML=existing.map((d,i)=>{
    const usage=driveUsageMock(d);
    const logo=driveLogo?.[d] || '';
    const percent=Math.max(0,Math.min(100,Number(usage.percent || 0)));
    const config=driveConfigState(d);
    const statusClass=driveStatusClass(usage,config);
    const quotaStatus=usage.ok ? '' : (usage.message || '容量未同步');
    const statusText=config.ready ? quotaStatus : config.summary;
    const usedText=usage.ok ? (usage.used || '--') : '--';
    const totalText=usage.ok ? (usage.total || '--') : '--';
    const percentText=usage.ok ? `${percent}%` : '--';
    const subtitle=usage.account_name || (config.credentialOk ? '已配置凭据' : '未配置凭据');
    const detailText=statusText || (config.target.ok ? '目录已配置' : '缺少目录');
    const vipText=usage.vip_label || ((d === 'quark' || d === 'aliyun' || d === 'baidu') ? 'SVIP' : '');

    return `
      <div class="drive-card-v2 ${statusClass}">
        <div class="drive-actions-menu" data-drive-menu="${d}" onclick="event.stopPropagation()">
          <button class="drive-more-button" onclick="toggleDriveMenu('${d}',event)" aria-label="更多操作">•••</button>
          <div class="drive-dropdown">
            <button onclick="editDrive('${d}')">编辑配置</button>
            <button onclick="removeDrive('${d}')">删除网盘</button>
          </div>
        </div>

        <div class="drive-card-head">
          <div class="drive-logo-box">
            ${logo?`<img src="${escapeHtml(logo)}" onerror="this.style.display='none'"/>`:''}
          </div>
          <div class="drive-card-title">
            <div class="drive-card-name">${escapeHtml(driveNames[d]||d)}</div>
            <div class="drive-card-sub">
              <span>${escapeHtml(subtitle)}</span>
              ${vipText?`<em>${escapeHtml(vipText)}</em>`:''}
            </div>
          </div>
        </div>

        <div class="drive-space">
          <div class="drive-progress-v2">
            <div style="width:${percent}%"></div>
          </div>
          <div class="drive-space-line">
            <span>${escapeHtml(usedText)} / ${escapeHtml(totalText)}</span>
            <strong>${escapeHtml(percentText)}</strong>
          </div>
          <div class="drive-card-hint">${escapeHtml(detailText)}</div>
        </div>
      </div>
    `;
  }).join('') || '<div class="list-card">还没有添加网盘配置</div>';
}

function ensureDriveModal(){
  if($('driveEditModal')) return;

  const div=document.createElement('div');
  div.id='driveEditModal';
  div.className='modal-mask hidden';
  div.innerHTML=`
    <div class="modal-card">
      <div class="modal-head">
        <h3 id="driveEditTitle">编辑网盘</h3>
        <button class="plain" onclick="closeDriveModal()">×</button>
      </div>

      <input type="hidden" id="edit_drive_type"/>

      <label>Cookie
        <textarea id="edit_drive_cookie" placeholder="Cookie"></textarea>
      </label>

      <label>Token
        <input id="edit_drive_token" placeholder="可留空"/>
      </label>

      <label>目标目录 ID / FID
        <input id="edit_drive_target_dir" placeholder="目录ID/FID"/>
      </label>

      <div class="modal-actions">
        <button class="secondary" onclick="closeDriveModal()">取消</button>
        <button class="primary" onclick="saveDriveModal()">保存</button>
      </div>
    </div>
  `;
  document.body.appendChild(div);
}

window.editDrive=function(d){
  ensureDriveModal();

  $('edit_drive_type').value=d;
  $('driveEditTitle').textContent='编辑 '+(driveNames[d]||d);
  $('edit_drive_cookie').value=settingsCache[d+'_cookie']||'';
  $('edit_drive_token').value=settingsCache[d+'_token']||'';
  $('edit_drive_target_dir').value=(settingsCache[d+'_target_dir']||'').trim();

  $('driveEditModal').classList.remove('hidden');
};

window.closeDriveModal=function(){
  if($('driveEditModal')) $('driveEditModal').classList.add('hidden');
};

window.saveDriveModal=function(){
  const d=$('edit_drive_type').value;
  settingsCache[d+'_cookie']=$('edit_drive_cookie').value;
  settingsCache[d+'_token']=$('edit_drive_token').value;
  settingsCache[d+'_target_dir']=$('edit_drive_target_dir').value;

  closeDriveModal();
  renderDriveSettings();
  saveAllSettings();
  setTimeout(()=>{ if(typeof loadDriveQuota==='function') loadDriveQuota(); },800);
};

window.removeDrive=(d)=>{
  settingsCache[d+'_cookie']='';
  settingsCache[d+'_token']='';
  settingsCache[d+'_target_dir']='';
  renderDriveSettings();
  saveAllSettings();
};

$('addDriveBtn').onclick=()=>{
  const d=$('addDriveType').value;
  if(!configuredDrives().includes(d)){
    settingsCache[d+'_target_dir']=' ';
  }
  renderDriveSettings();
};

async function loadSettings(){
  try{
    const s=await api('/api/settings');
    settingsCache=s||{};
    $('pansou_base_url').value=s.pansou_base_url||'';
    fillNotifySettings(s);
    fillMediaServerSettings(s);
    $('tmdb_api_key').value=s.tmdb_api_key||'';
    const useMp=(s.use_moviepilot_recognition==='true'||s.recognition_provider==='moviepilot');
    if($('use_moviepilot_recognition')) $('use_moviepilot_recognition').checked=useMp;
    if($('recognition_provider')) $('recognition_provider').value=useMp?'moviepilot':'tmdb';
    if($('moviepilot_base_url')) $('moviepilot_base_url').value=s.moviepilot_base_url||'';
    if($('moviepilot_api_token')) $('moviepilot_api_token').value=s.moviepilot_api_token||'';
    if($('mp_api_key')) $('mp_api_key').value=s.mp_api_key||'';
    syncRecognitionSourceUi();

    renderWeightOrder();
    renderDriveSettings();
    renderSearchLanding();
    setTimeout(()=>{ if(typeof loadDriveQuota==='function') loadDriveQuota(); },500);
    setTimeout(()=>{ if(typeof loadMediaServerOverview==='function') loadMediaServerOverview(); },700);
  }catch(e){}
}

if($('saveSettings')) $('saveSettings').onclick=async()=>{
  saveWeightOrderToCache();
  if(!validateRecognitionSettings()) return;
  const useMp=!!$('use_moviepilot_recognition')?.checked;

  const body={
    pansou_base_url:$('pansou_base_url').value,
    tmdb_api_key:$('tmdb_api_key').value,
    use_moviepilot_recognition:useMp?'true':'false',
    recognition_provider:useMp?'moviepilot':'tmdb',
    moviepilot_base_url:$('moviepilot_base_url')?.value || '',
    moviepilot_api_token:$('moviepilot_api_token')?.value || '',
    mp_api_key:$('mp_api_key')?.value || '',
    weight_order:settingsCache.weight_order || defaultWeightOrder.join(','),
    ...collectMediaServerSettings(),
    ...collectNotifySettings()
  };

  configDrives.forEach(d=>{
    const c=$(d+'_cookie');
    const t=$(d+'_token');
    const f=$(d+'_target_dir');
    body[d+'_cookie']=c?c.value:(settingsCache[d+'_cookie']||'');
    body[d+'_token']=t?t.value:(settingsCache[d+'_token']||'');
    body[d+'_target_dir']=f?f.value.trim():(settingsCache[d+'_target_dir']||'');
  });

  try{
    await api('/api/settings',{method:'POST',body});
    settingsCache=Object.assign({},settingsCache,body);
    renderDriveSettings();
    $('settingsMsg').textContent='已保存';
  }catch(e){
    $('settingsMsg').textContent='保存失败：'+e.message;
  }
};

function syncRecognitionSourceUi(){
  const useMp=!!$('use_moviepilot_recognition')?.checked;
  if($('recognition_provider')) $('recognition_provider').value=useMp?'moviepilot':'tmdb';
  document.querySelectorAll('.mp-recognition-field').forEach(row=>{
    row.classList.toggle('hidden',!useMp);
  });
  const label=document.querySelector('[data-source-label]');
  const desc=document.querySelector('[data-source-desc]');
  if(label) label.textContent=useMp?'MoviePilot 数据':'TMDB API';
  if(desc) desc.textContent=useMp?'推荐、探索、详情和识别都调用 MP':'推荐、探索、详情和识别都直连 TMDB';
}

function validateRecognitionSettings(){
  const useMp=!!$('use_moviepilot_recognition')?.checked;
  if(!useMp){
    const tmdbKey=($('tmdb_api_key')?.value||'').trim();
    if(!tmdbKey){
      if($('settingsMsg')) $('settingsMsg').textContent='选择 TMDB API 作为媒体数据源时，需要填写 TMDB API Key';
      return false;
    }
    return true;
  }
  const base=($('moviepilot_base_url')?.value||'').trim();
  const token=($('moviepilot_api_token')?.value||'').trim();
  if(!base || !token){
    if($('settingsMsg')) $('settingsMsg').textContent='选择 MoviePilot 作为媒体数据源时，需要填写 MoviePilot 地址和 API Token';
    return false;
  }
  return true;
}

if($('use_moviepilot_recognition')){
  $('use_moviepilot_recognition').onchange=syncRecognitionSourceUi;
  syncRecognitionSourceUi();
}

$('testNotify').onclick=async()=>{
  try{
    const r=await api('/api/notify/test',{method:'POST',body:collectNotifySettings()});
    $('settingsMsg').textContent=(r.ok?'发送成功：':'发送失败：')+(r.message||'');
  }catch(e){$('settingsMsg').textContent=e.message}
};

if($('addMediaServerBtn')){
  $('addMediaServerBtn').onclick=e=>{
    e.stopPropagation();
    $('mediaServerTypeMenu')?.classList.toggle('hidden');
  };
}
document.querySelectorAll('#mediaServerTypeMenu button').forEach(btn=>{
  btn.addEventListener('click',()=>{
    if(btn.disabled) return;
    syncMediaServerTypeUi(btn.dataset.mediaServerType||'trimemedia');
    $('mediaServerTypeMenu')?.classList.add('hidden');
    openMediaServerModal('add');
  });
});
if($('closeMediaServerModal')) $('closeMediaServerModal').onclick=closeMediaServerModal;
if($('mediaServerModal')){
  $('mediaServerModal').addEventListener('click',e=>{
    if(e.target===$('mediaServerModal')) closeMediaServerModal();
  });
}
document.addEventListener('click',e=>{
  if(!e.target.closest('.media-server-actions')) document.querySelectorAll('.media-server-actions.open').forEach(item=>item.classList.remove('open'));
  if(!e.target.closest('.media-add-menu')) $('mediaServerTypeMenu')?.classList.add('hidden');
});
if($('toggleMediaLibraryPicker')) $('toggleMediaLibraryPicker').onclick=()=>$('mediaLibraryPicker')?.classList.toggle('hidden');
if($('refreshMediaLibraries')){
  $('refreshMediaLibraries').onclick=async()=>{
    if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='正在刷新媒体库...';
    try{
      const data=await api('/api/media-servers/test',{method:'POST',body:mediaServerPayload()});
      if(data.ok){
        mediaServerLibraryCache=data.libraries||[];
        renderMediaLibraryPicker(mediaServerLibraryCache,collectMediaLibrarySelection());
        if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='媒体库已刷新';
      }else{
        if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='刷新失败：'+(data.message||'');
      }
    }catch(e){
      if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='刷新失败：'+e.message;
    }
  };
}
if($('testMediaServer')) $('testMediaServer').onclick=testCurrentMediaServer;
if($('saveMediaServerList')){
  $('saveMediaServerList').onclick=async()=>{
    try{
      await saveMediaServerSettings(false);
    }catch(e){
      if($('settingsMsg')) $('settingsMsg').textContent='媒体服务器保存失败：'+e.message;
    }
  };
}
if($('saveMediaServerSettings')){
  $('saveMediaServerSettings').onclick=async()=>{
    try{
      if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='正在保存...';
      await saveMediaServerSettings(true);
    }catch(e){
      if($('mediaServerModalResult')) $('mediaServerModalResult').textContent='保存失败：'+e.message;
      if($('settingsMsg')) $('settingsMsg').textContent='媒体服务器保存失败：'+e.message;
    }
  };
}
if($('deleteMediaServer')) $('deleteMediaServer').onclick=deleteCurrentMediaServer;

$('reloadTasks').onclick=loadTasks;

async function loadTasks(){
  try{
    const data=await api('/api/tasks');
    const items=Array.isArray(data)?data:(data.items||[]);
    renderTaskSummary(data.summary||{});
    $('tasks').innerHTML=items.map(renderTaskCard).join('')||`
      <div class="task-empty">
        <div class="task-empty-icon">⇩</div>
        <strong>暂无统一任务</strong>
        <span>CP 接管或放行 MoviePilot 后，这里会显示双状态线。</span>
      </div>
    `;
  }catch(e){
    if($('taskSummary')) $('taskSummary').innerHTML='';
  }
}

function activityIcon(type){
  return {search:'⌕',transfer:'⇩',bridge:'⌘',resource:'⇩'}[type] || '◷';
}

function activityHtml(item){
  const level=item.level || (item.status==='success'?'success':'info');
  return `
    <article class="activity-item ${escapeHtml(level)}">
      <span class="activity-icon">${activityIcon(item.type||item.kind)}</span>
      <div>
        <strong>${escapeHtml(item.title||'未命名')}</strong>
        <p>${escapeHtml(item.message||item.display_status||'')}</p>
        <em>${escapeHtml(formatTaskTime(item.created_at||item.updated_at)||'')}</em>
      </div>
    </article>
  `;
}

async function loadDashboard(){
  const statsBox=$('dashboardStats');
  try{
    const data=await api('/api/dashboard');
    const s=data.stats||{};
    if(statsBox){
      const bridgeTotal=(s.bridge_accepted||0)+(s.bridge_passed||0);
      const acceptedRate=bridgeTotal?`${Math.round((s.bridge_accepted||0)*100/bridgeTotal)}%`:'等待接入';
      const passedRate=bridgeTotal?`${Math.round((s.bridge_passed||0)*100/bridgeTotal)}%`:'兜底放行';
      const avgMs=Number(s.average_decision_ms||0);
      const avgText=avgMs ? (avgMs>=1000 ? `${(avgMs/1000).toFixed(2).replace(/0$/,'').replace(/\.0$/,'')}s` : `${avgMs}ms`) : '--';
      const cards=[
        ['今日请求',s.today_searches||0,'真实搜索记录'],
        ['CP 接管',s.bridge_accepted||0,acceptedRate],
        ['MP 回退',s.bridge_passed||0,passedRate],
        ['平均决策',avgText,avgMs?'正常':'暂无数据']
      ];
      statsBox.innerHTML=cards.map(([label,value,hint])=>`
        <div class="metric-card"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong><em>${escapeHtml(hint)}</em></div>
      `).join('');
    }
    if($('dashboardRecent')){
      $('dashboardRecent').innerHTML=(data.recent||[]).map(activityHtml).join('') || '<div class="activity-empty">暂无活动</div>';
    }
    if($('dashboardSystem')){
      const bridge=data.bridge||{};
      $('dashboardSystem').innerHTML=[
        ['搜索接口','PanSou / 已配置时可用'],
        ['媒体数据源',isTruthySetting(settingsCache.use_moviepilot_recognition)||settingsCache.recognition_provider==='moviepilot'?'MoviePilot':'TMDB API'],
        ['转存目标',`${s.configured_drives||0} 个网盘`],
        ['桥接模式',bridge.mode_label || 'CP 优先模式'],
        ['桥接挂点',bridge.hook || 'ResourceDownload']
      ].map(([k,v])=>`<div class="system-row"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></div>`).join('');
    }
  }catch(e){
    if($('dashboardRecent')) $('dashboardRecent').innerHTML=`<div class="activity-empty">仪表盘读取失败：${escapeHtml(e.message)}</div>`;
  }
}

function renderTaskSummary(summary){
  if(!$('taskSummary')) return;
  const cards=[
    ['全部',summary.total||0],
    ['已接管',summary.accepted||0],
    ['已放行',summary.passed||0],
    ['资源成功',summary.success||0],
    ['异常',summary.failed||0],
  ];
  $('taskSummary').innerHTML=cards.map(([label,value])=>`
    <div class="task-summary-card">
      <strong>${escapeHtml(value)}</strong>
      <span>${escapeHtml(label)}</span>
    </div>
  `).join('');
}

function renderTaskCard(t){
  const raw=parseTaskRaw(t.raw_json || t.raw);
  const media=t.media_object || raw.media_object || {};
  const message=cleanTaskText(t.message||'');
  const title=taskDisplayTitle(t,raw);
  const status=taskStatusMeta(t.resource_status || t.status || t.decision);
  const count=taskSavedCount(t,message);
  const target=taskTargetText(message,raw,t);
  const summary=taskSummaryText(t,raw,message);
  const time=formatTaskTime(t.updated_at||t.created_at);
  const disk=driveNames[t.disk_type]||t.disk_type||'网盘';
  const taskId=t.task_id || t.id || '';
  const resourceLabel=statusFromResource(t.resource_status || t.status);
  const mediaLabel=statusFromMedia(t.media_status);
  const decisionLabel=t.display_status || (t.decision==='passed'?'未接管，已放行 MoviePilot':'');
  const mediaType=media.media_type || raw.media_type || t.media_type || '';
  const category=media.category || raw.category || t.category || '';

  return `
    <article class="task-card ${status.className}">
      <div class="task-accent"></div>
      <div class="task-main">
        <div class="task-topline">
          <div class="task-drive">${diskLogoHtml(t.disk_type)}<span>${escapeHtml(disk)}</span></div>
          <div class="task-side">
            ${time?`<time>${escapeHtml(time)}</time>`:''}
            <span class="task-status">${escapeHtml(status.label)}</span>
          </div>
        </div>
        <h3>${escapeHtml(title)}</h3>
        ${summary?`<p class="task-summary">${escapeHtml(summary)}</p>`:''}
        <div class="task-meta-row">
          ${taskId?`<span>TaskID ${escapeHtml(taskId)}</span>`:''}
          <span>${escapeHtml(count)}</span>
          <span>${escapeHtml(target)}</span>
          ${resourceLabel?`<span>资源线 ${escapeHtml(resourceLabel)}</span>`:''}
          ${mediaLabel?`<span>媒体线 ${escapeHtml(mediaLabel)}</span>`:''}
          ${decisionLabel?`<span>${escapeHtml(decisionLabel)}</span>`:''}
          ${mediaType?`<span>${escapeHtml(mediaType)}</span>`:''}
          ${category?`<span>${escapeHtml(category)}</span>`:''}
          ${t.share_code?`<span>提取码 ${escapeHtml(t.share_code)}</span>`:''}
        </div>
      </div>
    </article>
  `;
}

function parseTaskRaw(raw){
  if(!raw) return {};
  try{return typeof raw==='string'?JSON.parse(raw):(raw||{})}
  catch(e){return {}}
}

function cleanTaskText(text){
  return String(text||'')
    .replace(/\s+/g,' ')
    .replace(/璺/g,'·')
    .trim();
}

function taskDisplayTitle(t,raw){
  const media=t.media_object || raw.media_object || {};
  const rawTitle=media.title||raw.note||raw.title||t.title||'未命名资源';
  return cleanTaskText(rawTitle)
    .replace(/描述[:：].*$/,'')
    .replace(/简介[:：].*$/,'')
    .replace(/夸克[:：]\s*$/,'')
    .replace(/网盘[:：]\s*$/,'')
    .slice(0,72);
}

function taskSummaryText(t,raw,message){
  const media=t.media_object||raw.media_object||{};
  const name=(message.match(/：\s*([^→]+?)\s*→/)||[])[1] || raw.match_title || media.category || raw.category || '';
  const cleaned=cleanTaskText(name);
  if(isLikelyGarbled(cleaned)) return '';
  if(cleaned && !taskDisplayTitle(t,raw).includes(cleaned)) return cleaned.slice(0,88);
  if(message && !/^已转存/.test(message)) return message.slice(0,88);
  return '';
}

function isLikelyGarbled(text){
  const s=String(text||'');
  if(!s) return false;
  const odd=(s.match(/[�ÃÂÅÐÑßÞð]/g)||[]).length;
  const symbolNoise=(s.match(/[\u2100-\u214f\u2460-\u24ff\u2500-\u257f\u3100-\u312f\u0400-\u04ff]/g)||[]).length;
  return odd >= 2 || symbolNoise >= 2 || /[A-Za-z]\s*[βß]\s*[可否]/.test(s);
}

function taskSavedCount(t,message){
  const rs=String(t.resource_status||'').toUpperCase();
  if(rs==='TRANSFER_SUCCESS') return '资源转存成功';
  if(rs==='TRANSFER_FAILED') return '资源转存失败';
  if(rs==='TRANSFERRING') return '资源转存中';
  if(rs==='PASSED_TO_MOVIEPILOT') return '已放行 MP';
  if(t.decision==='accepted') return 'CP 已接管';
  if(t.decision==='passed') return '已放行 MP';
  const m=message.match(/已转存\s*(\d+)\s*项/);
  return m ? `已转存 ${m[1]} 项` : '等待记录';
}

function taskTargetText(message,raw,t){
  const m=message.match(/→\s*([^→]+)\s*$/);
  const media=t.media_object||raw.media_object||{};
  const target=(m&&m[1]) || media.category || raw.category || t.target_dir || '未分类';
  return `归类到 ${cleanTaskText(target).slice(0,28)}`;
}

function taskStatusMeta(status){
  const s=String(status||'').toLowerCase();
  if(s==='transfer_success') return {label:'资源成功',className:'is-success'};
  if(s==='transfer_failed') return {label:'资源失败',className:'is-failed'};
  if(s==='transferring') return {label:'资源转存中',className:'is-saving'};
  if(s==='passed_to_moviepilot'||s==='passed') return {label:'已放行 MP',className:'is-pending'};
  if(s==='accepted') return {label:'CP 已接管',className:'is-saving'};
  if(s==='success') return {label:'完成',className:'is-success'};
  if(s==='failed') return {label:'失败',className:'is-failed'};
  if(s==='saving') return {label:'转存中',className:'is-saving'};
  return {label:status||'等待',className:'is-pending'};
}

function statusFromResource(status){
  const map={
    MATCHING:'匹配中',
    TRANSFERRING:'转存中',
    TRANSFER_SUCCESS:'转存成功',
    TRANSFER_FAILED:'转存失败',
    PASSED_TO_MOVIEPILOT:'已放行 MP',
  };
  return map[String(status||'').toUpperCase()] || '';
}

function statusFromMedia(status){
  const map={
    SCANNING:'扫描中',
    RECOGNIZING:'识别中',
    SCRAPING:'刮削中',
    LIBRARY_SUCCESS:'入库成功',
    LIBRARY_FAILED:'入库失败',
    NOT_STARTED:'未开始',
    WAITING_MOVIEPILOT:'等待 MP 处理',
  };
  return map[String(status||'').toUpperCase()] || '';
}

function formatTaskTime(value){
  if(!value) return '';
  const d=new Date(value);
  if(Number.isNaN(d.getTime())) return '';
  const pad=n=>String(n).padStart(2,'0');
  return `${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

if(token)setLoggedIn(true);else setLoggedIn(false);


/* Recommend / Explore */
let discoverState={
  media:'movie',
  sort:'popularity.desc',
  genre:'',
  lang:'',
  page:1
};

function mediaTypeLabel(t){
  return t==='tv'?'电视剧':'电影';
}


function posterCard(item){
  const title=escapeHtml(item.title);
  const encodedTitle=encodeURIComponent(item.title||'');
  const year=escapeHtml(item.year||'');
  const overview=escapeHtml(item.overview||'暂无简介');
  const rating=Number(item.rating||0);
  const score=rating ? (Number.isInteger(rating) ? String(rating) : rating.toFixed(1).replace(/\.0$/,'')) : '';
  const poster=item.poster ? String(item.poster).replace(/"/g,'%22') : '';
  return `
    <article class="poster-item cp-media-card" data-media-card onclick="searchFromMedia(decodeURIComponent('${encodedTitle}'))">
      <div class="poster-cover"${poster?` style="--poster-bg:url('${escapeHtml(poster)}')"`:''}></div>
      <div class="poster-shadow"></div>
      <div class="poster-type">${mediaTypeLabel(item.media_type)}</div>
      ${score?`<div class="poster-score">${score}</div>`:''}
      <div class="poster-title">${title}</div>
      <div class="poster-desc">${year?`${year} · `:''}${overview}</div>
      <div class="poster-actions">
        <button class="poster-action poster-icon-btn" title="搜索资源" onclick="event.preventDefault();event.stopPropagation();searchFromMedia(decodeURIComponent('${encodedTitle}'))">🔍</button>
      </div>
    </article>
  `;
}

document.addEventListener('click',e=>{
  const card=e.target.closest('[data-media-card]');
  if(!card || e.target.closest('.poster-icon-btn')) return;
  if(card.classList.contains('selected')) return;
  e.preventDefault();
  document.querySelectorAll('[data-media-card].selected').forEach(node=>node.classList.remove('selected'));
  card.classList.add('selected');
});


window.openMediaDetail=async(mediaType,id)=>{
  document.querySelectorAll('.side-nav button').forEach(b=>b.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t=>t.classList.add('hidden'));
  show('tab-media');

  $('mediaDetail').innerHTML='<div class="list-card">正在加载媒体详情...</div>';

  try{
    const data=await api(`/api/tmdb/detail?media_type=${encodeURIComponent(mediaType)}&media_id=${encodeURIComponent(id)}`);
    renderMediaDetail(data);
  }catch(e){
    $('mediaDetail').innerHTML=`<div class="list-card">详情加载失败：${escapeHtml(e.message)}</div>`;
  }
};

function renderPeople(items,roleKey){
  return (items||[]).map(x=>`
    <div class="person-card">
      ${x.avatar?`<img src="${escapeHtml(x.avatar)}" loading="lazy"/>`:`<div class="avatar-empty"></div>`}
      <strong>${escapeHtml(x.name)}</strong>
      <span>${escapeHtml(x[roleKey]||'')}</span>
    </div>
  `).join('');
}

function renderMediaDetail(data){
  const searchTitle=data.title||'';
  const bg=data.backdrop||data.poster||'';
  const detailPage=$('mediaDetail');
  if(bg) detailPage?.style.setProperty('--detail-bg',`url("${String(bg).replace(/"/g,'%22')}")`);
  else detailPage?.style.removeProperty('--detail-bg');

  $('mediaDetail').innerHTML=`
    <div class="detail-hero">
      <div class="detail-poster">
        ${data.poster?`<img src="${escapeHtml(data.poster)}" loading="lazy"/>`:''}
      </div>

      <div class="detail-main">
        <h1>${escapeHtml(data.title)} ${data.year?`(${escapeHtml(data.year)})`:''}</h1>
        <div class="detail-meta">
          ${mediaTypeLabel(data.media_type)} · ${(data.genres||[]).map(escapeHtml).join(' / ')}
          ${data.rating?` · ⭐ ${Number(data.rating).toFixed(1)}`:''}
        </div>
        <p>${escapeHtml(data.overview||'暂无简介')}</p>

        <div class="detail-actions">
          <button class="primary" onclick="searchFromMedia('${escapeHtml(searchTitle)}')">搜索资源</button>
        </div>
      </div>

      <div class="detail-side">
        <div><b>ID</b><span>${escapeHtml(data.id||'')}</span></div>
        <div><b>原始标题</b><span>${escapeHtml(data.original_title||'-')}</span></div>
        <div><b>状态</b><span>${escapeHtml(data.status||'-')}</span></div>
        <div><b>上映日期</b><span>${escapeHtml(data.release_date||'-')}</span></div>
        <div><b>原始语言</b><span>${escapeHtml(data.original_language||'-')}</span></div>
        <div><b>国家</b><span>${escapeHtml((data.countries||[]).join(', ')||'-')}</span></div>
      </div>
    </div>

    <section class="detail-section">
      <h3>主创</h3>
      <div class="people-grid">${renderPeople(data.crew,'job')}</div>
    </section>

    <section class="detail-section">
      <h3>演员阵容</h3>
      <div class="people-grid">${renderPeople(data.cast,'role')}</div>
    </section>

    <section class="detail-section">
      <h3>推荐</h3>
      <div class="poster-scroll">${(data.recommendations||[]).map(posterCard).join('')}</div>
    </section>
  `;
}

function mediaCandidateMeta(index){
  const item=similarMedia[Number(index)];
  if(!item) return null;
  return {
    title:item.title||'',
    year:item.year||'',
    poster:item.poster||'',
    overview:item.overview||'',
    rating:item.rating||'',
    media_type:item.media_type||'movie',
    category:item.category||''
  };
}

window.searchFromMedia=(title,mediaMeta=null)=>{
  title=String(title||'').trim();
  if(!title) return false;
  rememberSearch(title);
  selectedMediaMeta=mediaMeta && mediaMeta.title ? mediaMeta : null;
  document.querySelector('[data-tab="search"]').click();
  if($('keyword')) $('keyword').value=title;
  resourceSearchPending=true;
  runSearch();
  return false;
};

window.openCandidateSearch=(title,event)=>{
  if(event) event.preventDefault();
  return searchFromMedia(title);
};

window.openPosterDetail=(mediaType,id,event)=>{
  if(event) event.preventDefault();
  openMediaDetail(mediaType,id);
  return false;
};

function handleActionHash(){
  const hash=window.location.hash||'';
  if(hash.startsWith('#resource-search=')){
    const raw=hash.slice('#resource-search='.length);
    const parts=raw.split('&candidate=');
    const title=decodeURIComponent(parts[0]||'');
    const mediaMeta=parts.length>1 ? mediaCandidateMeta(decodeURIComponent(parts[1])) : null;
    history.replaceState(null,'',window.location.pathname+window.location.search);
    searchFromMedia(title,mediaMeta);
    return;
  }
  if(hash.startsWith('#media=')){
    const value=hash.slice('#media='.length);
    const idx=value.indexOf(':');
    if(idx>0){
      const mediaType=decodeURIComponent(value.slice(0,idx));
      const id=Number(decodeURIComponent(value.slice(idx+1)));
      history.replaceState(null,'',window.location.pathname+window.location.search);
      if(id) openMediaDetail(mediaType,id);
    }
  }
}

window.addEventListener('hashchange',handleActionHash);
setTimeout(handleActionHash,0);

async function loadRecommend(){
  if(!$('recommendSections')) return;

  try{
    const data=await api('/api/tmdb/recommend');
    $('recommendSections').innerHTML=(data.sections||[]).map(sec=>`
      <section class="recommend-section">
        <div class="section-head">
          <h3>${escapeHtml(sec.title)}</h3>
          <button class="ghost-link">更多 ›</button>
        </div>
        <div class="poster-scroll">
          ${(sec.items||[]).map(posterCard).join('')}
        </div>
      </section>
    `).join('');
  }catch(e){
    $('recommendSections').innerHTML=`<div class="list-card">推荐加载失败：${escapeHtml(e.message)}</div>`;
  }
}

async function loadGenres(){
  if(!$('genreChips')) return;

  try{
    const data=await api('/api/tmdb/genres?media_type='+encodeURIComponent(discoverState.media));
    const genres=data.genres||[];
    $('genreChips').innerHTML=`
      <button class="filter-chip active" data-genre="">全部</button>
      ${genres.map(g=>`<button class="filter-chip" data-genre="${g.id}">${escapeHtml(g.name)}</button>`).join('')}
    `;

    $('genreChips').querySelectorAll('[data-genre]').forEach(btn=>{
      btn.onclick=()=>{
        discoverState.genre=btn.dataset.genre;
        $('genreChips').querySelectorAll('[data-genre]').forEach(b=>b.classList.remove('active'));
        btn.classList.add('active');
        loadDiscover();
      };
    });
  }catch(e){
    $('genreChips').innerHTML='<span class="msg">分类加载失败</span>';
  }
}

async function loadDiscover(){
  if(!$('discoverGrid')) return;

  $('discoverGrid').innerHTML='<div class="list-card">正在加载...</div>';

  const qs=new URLSearchParams({
    media_type:discoverState.media,
    sort_by:discoverState.sort,
    genre:discoverState.genre,
    language:discoverState.lang,
    page:String(discoverState.page)
  });

  try{
    const data=await api('/api/tmdb/discover?'+qs.toString());
    $('discoverGrid').innerHTML=(data.items||[]).map(posterCard).join('') || '<div class="list-card">没有内容</div>';
  }catch(e){
    $('discoverGrid').innerHTML=`<div class="list-card">探索加载失败：${escapeHtml(e.message)}</div>`;
  }
}

function bindRecommendExplore(){
  if($('globalSearchBtn') && !$('globalSearchBtn').dataset.ready){
    $('globalSearchBtn').onclick=()=>{
      const q=$('globalSearchKeyword').value.trim();
      if(!q) return;
      startCandidateSearch(q);
    };
    $('globalSearchBtn').dataset.ready='1';
  }

  if($('exploreSearchBtn') && !$('exploreSearchBtn').dataset.ready){
    $('exploreSearchBtn').onclick=()=>{
      const q=$('exploreSearchKeyword').value.trim();
      if(!q) return;
      startCandidateSearch(q);
    };
    $('exploreSearchBtn').dataset.ready='1';
  }

  document.querySelectorAll('[data-media]').forEach(btn=>{
    if(btn.dataset.ready) return;
    btn.onclick=()=>{
      discoverState.media=btn.dataset.media;
      discoverState.genre='';
      document.querySelectorAll('[data-media]').forEach(b=>b.classList.remove('active'));
      btn.classList.add('active');
      loadGenres();
      loadDiscover();
    };
    btn.dataset.ready='1';
  });

  document.querySelectorAll('[data-sort]').forEach(btn=>{
    if(btn.dataset.ready) return;
    btn.onclick=()=>{
      discoverState.sort=btn.dataset.sort;
      document.querySelectorAll('[data-sort]').forEach(b=>b.classList.remove('active'));
      btn.classList.add('active');
      loadDiscover();
    };
    btn.dataset.ready='1';
  });

  document.querySelectorAll('[data-lang]').forEach(btn=>{
    if(btn.dataset.ready) return;
    btn.onclick=()=>{
      discoverState.lang=btn.dataset.lang;
      document.querySelectorAll('[data-lang]').forEach(b=>b.classList.remove('active'));
      btn.classList.add('active');
      loadDiscover();
    };
    btn.dataset.ready='1';
  });
}

document.querySelectorAll('.side-nav button').forEach(btn=>{
  btn.addEventListener('click',()=>{
    bindRecommendExplore();
    if(btn.dataset.tab==='recommend') loadRecommend();
    if(btn.dataset.tab==='explore'){
      loadGenres();
      loadDiscover();
    }
  });
});


/* Settings v2 tabs */
function bindSettingsTabs(){
  document.querySelectorAll('.settings-tab').forEach(btn=>{
    if(btn.dataset.ready) return;

    btn.onclick=()=>{
      switchSettingsTab(btn.dataset.settingTab);
    };

    btn.dataset.ready='1';
  });
}


function saveAllSettings(){
  if(!validateRecognitionSettings()) return Promise.resolve(false);
  const useMp=!!$('use_moviepilot_recognition')?.checked;
  const body={
    pansou_base_url:$('pansou_base_url')?.value||settingsCache.pansou_base_url||'',
    tmdb_api_key:$('tmdb_api_key')?.value||settingsCache.tmdb_api_key||'',
    use_moviepilot_recognition:useMp?'true':'false',
    recognition_provider:useMp?'moviepilot':'tmdb',
    moviepilot_base_url:$('moviepilot_base_url')?.value||settingsCache.moviepilot_base_url||'',
    moviepilot_api_token:$('moviepilot_api_token')?.value||settingsCache.moviepilot_api_token||'',
    mp_api_key:$('mp_api_key')?.value||settingsCache.mp_api_key||'',
    ...collectMediaServerSettings(),
    ...collectNotifySettings(),
  };

  configDrives.forEach(d=>{
    body[d+'_cookie'] = $(d+'_cookie')?.value ?? settingsCache[d+'_cookie'] ?? '';
    body[d+'_token'] = $(d+'_token')?.value ?? settingsCache[d+'_token'] ?? '';
    body[d+'_target_dir'] = $(d+'_target_dir')?.value ?? settingsCache[d+'_target_dir'] ?? '';
  });

  return api('/api/settings',{method:'POST',body})
    .then(()=>{
      settingsCache=Object.assign({},settingsCache,body);
      if($('settingsMsg')) $('settingsMsg').textContent='已保存';
      renderDriveSettings();
      if(typeof loadDriveQuota==='function') loadDriveQuota();
      if(typeof loadMediaServerOverview==='function') loadMediaServerOverview();
      return true;
    })
    .catch(e=>{
      if($('settingsMsg')) $('settingsMsg').textContent='保存失败：'+e.message;
      throw e;
    });
}

function mpLogActionLabel(action){
  const map={
    'download-handled':'已接管',
    'download-hybrid-handled':'双轨完成',
    'download-passed':'已放行',
    'download-error':'异常',
    'download-mp-first':'MP 原生',
    'download-pass-no-candidate':'未找到资源',
    'download-pass-save-failed':'转存失败',
    'download-pass-missing-share-url':'资源缺链接',
    'download-search-error':'搜索异常',
    'download-skip-empty-title':'标题为空',
    'pre-handled':'已完成转存',
    'pass-no-candidate':'交回 MP',
    'pass-save-failed':'转存失败',
    'pass-missing-share-url':'交回 MP',
    'search-error':'交回 MP',
    'skip-empty-title':'交回 MP'
  };
  return map[action] || action || '记录';
}

function mpLogClass(item){
  if(String(item.action||'').includes('hybrid')) return 'is-handled is-hybrid';
  if(item.handled) return 'is-handled';
  if(String(item.action||'').includes('error') || String(item.action||'').includes('failed')) return 'is-error';
  return 'is-pass';
}

function parseJsonSafe(text){
  if(!text) return {};
  try{return JSON.parse(text)}
  catch(e){return {}}
}

function renderMpBridgeLog(item){
  const req=parseJsonSafe(item.request_json);
  const res=parseJsonSafe(item.response_json);
  const media=res.media_object || {};
  const time=formatTaskTime(item.created_at);
  const title=item.title || req.title || '-';
  const detail=[
    (media.year||req.year) ? `年份 ${media.year||req.year}` : '',
    (media.media_type||req.media_type) ? `类型 ${media.media_type||req.media_type}` : '',
    (media.category) ? `分类 ${media.category}` : '',
    (media.tmdb_id||req.tmdb_id) ? `TMDB ${media.tmdb_id||req.tmdb_id}` : '',
    item.disk_type ? `网盘 ${driveNames[item.disk_type]||item.disk_type}` : '',
    item.task_id ? `任务 ${item.task_id}` : '',
    res.resource_status ? `资源线 ${res.resource_status}` : '',
    item.elapsed_ms ? `${item.elapsed_ms}ms` : ''
  ].filter(Boolean);

  return `
    <article class="mp-log-card ${mpLogClass(item)}">
      <div class="mp-log-status">${escapeHtml(mpLogActionLabel(item.action))}</div>
      <div class="mp-log-main">
        <div class="mp-log-top">
          <h4>${escapeHtml(title)}</h4>
          ${time?`<time>${escapeHtml(time)}</time>`:''}
        </div>
        <p>${escapeHtml(res.display_status || item.message || res.message || '无返回信息')}</p>
        <div class="mp-log-meta">
          ${detail.map(x=>`<span>${escapeHtml(x)}</span>`).join('')}
        </div>
        <div class="mp-log-origin">${escapeHtml(item.origin || req.origin || 'mp')}</div>
      </div>
    </article>
  `;
}

async function loadMpBridgeLogs(){
  const list=$('mpBridgeLogs');
  const summary=$('mpBridgeLogSummary');
  if(!list) return;
  list.innerHTML='<div class="mp-log-empty">正在读取日志...</div>';
  try{
    await loadMpBridgeStatus();
    const data=await api('/api/mp/logs?limit=120');
    mpBridgeItems=data.items || [];
    const items=filteredMpBridgeLogs();
    const handled=items.filter(x=>x.handled).length;
    const passed=items.filter(x=>!x.handled && !String(x.action||'').includes('error') && !String(x.action||'').includes('failed')).length;
    const failed=items.length-handled-passed;
    if(summary){
      summary.innerHTML=`
        <span>共 ${items.length} 条</span>
        <span>已接管 ${handled}</span>
        <span>已放行 ${passed}</span>
        <span>异常 ${failed}</span>
      `;
    }
    renderMpBridgeLogList(items);
  }catch(e){
    list.innerHTML=`<div class="mp-log-empty">读取失败：${escapeHtml(e.message)}</div>`;
  }
}

function filteredMpBridgeLogs(){
  const keyword=($('mpBridgeLogKeyword')?.value||'').trim().toLowerCase();
  const filter=$('mpBridgeLogFilter')?.value || 'all';
  return (mpBridgeItems||[]).filter(item=>{
    const action=String(item.action||'');
    if(filter==='handled' && (!item.handled || action.includes('hybrid'))) return false;
    if(filter==='passed' && (item.handled || action.includes('error') || action.includes('failed'))) return false;
    if(filter==='error' && !(action.includes('error') || action.includes('failed'))) return false;
    if(filter==='hybrid' && !action.includes('hybrid')) return false;
    if(!keyword) return true;
    const hay=[item.title,item.action,item.message,item.origin,item.request_json,item.response_json,item.task_id,item.disk_type].filter(Boolean).join(' ').toLowerCase();
    return hay.includes(keyword);
  });
}

function renderMpBridgeLogList(items=filteredMpBridgeLogs()){
  const list=$('mpBridgeLogs');
  const summary=$('mpBridgeLogSummary');
  if(!list) return;
  const handled=items.filter(x=>x.handled && !String(x.action||'').includes('hybrid')).length;
  const hybrid=items.filter(x=>String(x.action||'').includes('hybrid')).length;
  const passed=items.filter(x=>!x.handled && !String(x.action||'').includes('error') && !String(x.action||'').includes('failed')).length;
  const failed=items.length-handled-hybrid-passed;
  if(summary){
    summary.innerHTML=`
      <span>共 ${items.length} 条</span>
      <span>已接管 ${handled}</span>
      <span>双轨 ${hybrid}</span>
      <span>已放行 ${passed}</span>
      <span>异常 ${failed}</span>
    `;
  }
  list.innerHTML=items.map(renderMpBridgeLog).join('') || '<div class="mp-log-empty">暂无匹配的 MP 桥接日志</div>';
}

function setBridgeModeCard(mode){
  document.querySelectorAll('[data-bridge-mode]').forEach(card=>{
    card.classList.toggle('active',card.dataset.bridgeMode===mode);
  });
}

async function loadMpBridgeStatus(){
  if(!$('mpBridgeConnectionStatus')) return;
  try{
    const data=await api('/api/mp/bridge/status');
    $('mpBridgeConnectionStatus').textContent=`MP 插件控制 · ${data.mode_label || '等待首次请求'} · ${data.hook || 'ResourceDownload'}`;
  }catch(e){
    $('mpBridgeConnectionStatus').textContent='状态读取失败';
  }
}

async function saveMpBridgeSettings(){
  showToast('MP 与 CP 的桥接配置请在 MoviePilot 插件中修改');
  await loadMpBridgeStatus();
}

async function loadGlobalLogs(){
  const list=$('globalLogs');
  if(!list) return;
  list.innerHTML='<div class="activity-empty">正在读取日志...</div>';
  try{
    const data=await api('/api/logs?limit=160');
    const items=data.items||[];
    list.innerHTML=items.map(activityHtml).join('') || '<div class="activity-empty">暂无全局日志</div>';
  }catch(e){
    list.innerHTML=`<div class="activity-empty">读取失败：${escapeHtml(e.message)}</div>`;
  }
}

if($('refreshGlobalLogs')){
  $('refreshGlobalLogs').onclick=()=>loadGlobalLogs();
}

function bindMpLogButtons(){
  document.querySelectorAll('[data-bridge-mode]').forEach(card=>{
    if(card.dataset.ready) return;
    card.onclick=()=>setBridgeModeCard(card.dataset.bridgeMode);
    card.dataset.ready='1';
  });
  const save=$('saveMpBridgeSettings');
  if(save && !save.dataset.ready){
    save.onclick=async()=>{
      save.disabled=true;
      try{ await saveMpBridgeSettings(); }
      catch(e){ alert('保存桥接配置失败：'+e.message); }
      finally{ save.disabled=false; }
    };
    save.dataset.ready='1';
  }
  const test=$('testMpBridge');
  if(test && !test.dataset.ready){
    test.onclick=async()=>{
      showToast('连通测试请在 MoviePilot 的 CloudPilotBridge 插件中执行');
    };
    test.dataset.ready='1';
  }
  ['mpBridgeLogKeyword','mpBridgeLogFilter'].forEach(id=>{
    const el=$(id);
    if(el && !el.dataset.ready){
      el.oninput=()=>renderMpBridgeLogList();
      el.onchange=()=>renderMpBridgeLogList();
      el.dataset.ready='1';
    }
  });
  const reload=$('reloadMpLogs');
  if(reload && !reload.dataset.ready){
    reload.onclick=loadMpBridgeLogs;
    reload.dataset.ready='1';
  }
  const clear=$('clearMpLogs');
  if(clear && !clear.dataset.ready){
    clear.onclick=async()=>{
      if(!confirm('确定清空 MP 桥接日志？')) return;
      await api('/api/mp/logs',{method:'DELETE'});
      loadMpBridgeLogs();
    };
    clear.dataset.ready='1';
  }
}

function bindSettingsV2Buttons(){
  ['saveSystemSettings','saveInterfaceSettings','saveSourceSettings','saveDriveSettings','saveNotifySettings'].forEach(id=>{
    const btn=$(id);
    if(!btn || btn.dataset.ready) return;
    btn.onclick=async()=>{
      try{
        const saved=await saveAllSettings();
        if(saved!==false) showToast('配置已保存');
      }catch(e){
        showToast('保存失败：'+e.message);
      }
    };
    btn.dataset.ready='1';
  });
}

document.querySelectorAll('.side-nav button').forEach(btn=>{
  btn.addEventListener('click',()=>{
    if(btn.dataset.tab==='settings'){
      bindSettingsTabs();
      bindSettingsV2Buttons();
    }
  });
});


/* Settings tab click fix */
document.addEventListener('click', function(e){
  const btn=e.target.closest('.settings-tab');
  if(!btn) return;

  e.preventDefault();

  const tab=btn.dataset.settingTab;
  if(!tab) return;

  document.querySelectorAll('.settings-tab').forEach(b=>b.classList.remove('active'));
  btn.classList.add('active');

  document.querySelectorAll('.settings-panel').forEach(p=>p.classList.add('hidden'));

  const panel=document.getElementById('settings-'+tab);
  if(panel) panel.classList.remove('hidden');
  const descMap={
    system:'系统配置',
    interface:'全局媒体信息源',
    source:'资源搜索 Provider',
    plugin:'MP 与 CP 下载前桥接',
    media:'播放器与媒体服务器',
    drives:'资源资产中心',
    notify:'通知配置',
    logs:'桥接日志'
  };
  if($('pageDesc')) $('pageDesc').textContent=descMap[tab] || cp2PageTitles.settings[1];
  if(tab==='logs' || tab==='plugin'){
    bindMpLogButtons();
    loadMpBridgeLogs();
  }
  if(tab==='drives' && typeof loadDriveQuota==='function') loadDriveQuota();
  if(tab==='media' && typeof loadMediaServerOverview==='function') loadMediaServerOverview();
});

window.switchSettingsTab=function(tab){
  document.querySelectorAll('.settings-tab').forEach(b=>b.classList.remove('active'));

  const btn=document.querySelector(`.settings-tab[data-setting-tab="${tab}"]`);
  if(btn) btn.classList.add('active');

  document.querySelectorAll('.settings-panel').forEach(p=>p.classList.add('hidden'));

  const panel=document.getElementById('settings-'+tab);
  if(panel) panel.classList.remove('hidden');
  const descMap={
    system:'系统配置',
    interface:'全局媒体信息源',
    source:'资源搜索 Provider',
    plugin:'MP 与 CP 下载前桥接',
    media:'播放器与媒体服务器',
    drives:'资源资产中心',
    notify:'通知配置',
    logs:'桥接日志'
  };
  if($('pageDesc')) $('pageDesc').textContent=descMap[tab] || cp2PageTitles.settings[1];
  if(tab==='logs' || tab==='plugin'){
    bindMpLogButtons();
    loadMpBridgeLogs();
  }
  if(tab==='drives' && typeof loadDriveQuota==='function') loadDriveQuota();
  if(tab==='media' && typeof loadMediaServerOverview==='function') loadMediaServerOverview();
};

/* quota force final */
document.addEventListener('click', function(e){
  const btn=e.target.closest('.settings-tab');
  if(btn && btn.dataset.settingTab === 'drives'){
    setTimeout(()=>{
      if(typeof loadDriveQuota === 'function') loadDriveQuota();
      if(typeof renderDriveSettings === 'function') renderDriveSettings();
    },300);
  }
});
