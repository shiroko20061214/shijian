'use strict';
const $ = id => document.getElementById(id);
const rawApi = () => window.pywebview.api;
/* 所有后端调用自动记日志（方法名 + 耗时 + 错误） */
const api = () => new Proxy({}, {
  get(_, name) {
    if (typeof name !== 'string') return undefined;
    return (...args) => {
      const t0 = performance.now();
      if (typeof LOG !== 'undefined') LOG.debug(`开始 ${name}`);
      return (async () => {
        try {
          const r = await rawApi()[name](...args);
          const ms = Math.round(performance.now() - t0);
          if (typeof LOG !== 'undefined') LOG.info(`← ${name} ${ms}ms`);
          return r;
        } catch (e) {
          const ms = Math.round(performance.now() - t0);
          if (typeof LOG !== 'undefined') LOG.error(`${name} 调用失败（${ms} ms）`);
          throw e;
        }
      })();
    };
  }
});
const esc = s => String(s ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const icon = name => '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-'+name+'"></use></svg>';
const archiveEdition = document.documentElement.dataset.reader === 'archive';
const plusEdition = document.documentElement.dataset.reader === 'plus';
let onlineAvatars = true;
/* 头像尺寸：0=原图，40/100/140/640（实测这些档位都可用） */
let avatarSize = 100;
/* 已知无真实头像的号码（腾讯返回默认占位图），回退到首字色块 */
const noAvatar = new Set();
const folded = s => String(s || '').normalize('NFKC').toLocaleLowerCase();
function avatar(data, qq, group, fallback) {
  const numeric = /^[1-9][0-9]{4,11}$/.test(String(qq));
  const local = typeof data === 'string' && /^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(data) && data.length < 263000;
  let url = local ? data : '';
  if (!url && onlineAvatars && numeric && !noAvatar.has((group?'group:':'private:')+qq)) {
    url = group
      ? 'https://p.qlogo.cn/gh/'+qq+'/'+qq+'/'+avatarSize+'/'
      : 'https://q1.qlogo.cn/g?b=qq&nk='+qq+'&s='+avatarSize;
  }
  const tone = plusEdition && qq ? plusUI.tone(qq) : '';
  return '<span class="avatar profile-pic'+tone+'">'+fallback+(url ? '<img alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" src="'+esc(url)+'">' : '')+'</span>';
}
/* 加载失败 = 该号码没有真实头像，记下来避免反复请求同一张默认图 */
document.addEventListener('error', e => {
  if (!e.target.matches?.('.profile-pic img')) return;
  const m = String(e.target.src || '').match(/(?:gh\/(\d+)|nk=(\d+))/);
  if (m) noAvatar.add(m[1]?'group:'+m[1]:'private:'+m[2]);
  e.target.remove();
}, true);
const num = n => Number(n).toLocaleString('zh-CN');
const kindName = {group:'群聊',private:'私聊',unknown:'未分类'};
const roles = {admin:'管理员',owner:'群主',member:'成员'};
const state = {archive:null, conv:'',kind:'',order:'desc',history:[null],next:null,items:[],total:0,request:0,busy:false};
/* 会话选择状态：必须在 nav() 之前声明，否则 nav 里读不到 */
let chooserState={items:[],kind:'',q:'',lastChat:null};
document.querySelectorAll('[data-i]').forEach(el=>el.innerHTML=icon(el.dataset.i));
function modal(title, body){
  $('modalTitle').textContent=title; $('modalBody').innerHTML=body;
  $('displayTools').open=false;
  if(!$('modal').open) $('modal').showModal();
}
function close(){if($('modal').open) $('modal').close();}
function error(e){
  const msg=String(e?.message || e || '操作失败');
  // 取消/停止不算错误：用 toast 说一声，不弹窗打扰
  if(/已停止|取消|Interrupted|interrupted|abort/i.test(msg)){
    if(typeof LOG!=='undefined')LOG.warn('已停止：'+msg);
    toast('已停止');
    return;
  }
  if(typeof LOG!=='undefined')LOG.error('界面操作未完成');
  modal('操作提示','<p class="bodytext">'+esc(msg)+'</p><div class="modalbuttons"><button class="primary" id="ok">知道了</button></div>');
  $('ok').onclick=close;
}
let toastTimer;
function toast(text){
  $('toast').textContent=text;$('toast').hidden=false;clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>$('toast').hidden=true,3500);
}
const bind = (id,fn) => $(id).onclick = async e => {try{await fn(e);}catch(err){error(err);}};
bind('closeModal',close);
function nav(page){
  const settings=page==='settings', chat=page===true, wechat=page==='wechat';
  $('settings').hidden=!settings;$('home').hidden=chat||settings||wechat;$('reader').hidden=!chat;
  if($('wechat'))$('wechat').hidden=!wechat;
  if(settings)refreshRuntimes(true);
  $('navSettings').classList.toggle('active',settings);
  $('navSettings').setAttribute('aria-current',settings?'page':'false');
  $('navHome').classList.toggle('active',!chat&&!settings&&!wechat);$('navChat').classList.toggle('active',chat);if($('navWechat'))$('navWechat').classList.toggle('active',wechat);
  /* 三种状态：已打开档案 / 正在选会话 / 什么都没有 */
  const ready=!!state.archive;
  const choosing=!ready && chooserState.items.length>0;
  $('readerEmpty').hidden=ready||choosing;
  $('workspace').hidden=!(ready||choosing);
  $('readerTools').hidden=!ready;
  $('resume').hidden=!ready;
  $('displayTools').open=false;
  $('contacts').hidden=!ready || typeof rawApi().contacts!=='function';
  $('profileDb').hidden=!ready || typeof rawApi().use_profile_db!=='function';
  $('sizeLabel').hidden=!onlineAvatars;
  $('navHome').setAttribute('aria-current',chat||settings||wechat?'false':'page');
  $('navChat').setAttribute('aria-current',chat?'page':'false');if($('navWechat'))$('navWechat').setAttribute('aria-current',wechat?'page':'false');
  if(plusEdition)plusUI.navigate(wechat);
}
bind('navHome',()=>nav(false));bind('backHome',pickArchive);bind('resume',()=>nav(true));bind('navChat',()=>nav(true));
if($('navWechat'))bind('navWechat',()=>{nav('wechat');if(!plusEdition || $('wxWorkspace').hidden)return wxDetect();});
function darkMode(dark){
  document.documentElement.classList.toggle('dark',dark);
  $('theme').innerHTML=icon(dark?'sun':'moon-stars')+'<span>'+(dark?'浅色外观':'深色外观')+'</span>';
}
darkMode(matchMedia('(prefers-color-scheme: dark)').matches);
bind('theme',()=>darkMode(!document.documentElement.classList.contains('dark')));
bind('about',async()=>{
  const platLabel=(window._shijianPlat&&window._shijianPlat.label)||'桌面版';
  modal('关于拾笺','<p>拾笺 '+(archiveEdition?'档案查看器 1.3':'1.0')+' · '+esc(platLabel)+'</p><p class="muted">以 GPL-3.0 授权（GNU 通用公共许可证第 3 版）。</p><p class="muted">Python、SQLCipher、全文索引和界面资源已内置。消息索引存放于本次会话的临时目录，正常退出后清理。导出的文件由你保存。</p><p class="muted">群身份以记录中明确的发送时身份为准。接口返回的角色可在消息详情中查看。媒体记录展示文字与已有元数据。</p><details><summary>开源组件及许可证</summary><pre id="licenses"></pre></details>');
  $('licenses').textContent=await api().licenses();
});
function loginText(s){
  if(s.login_active)return '<small class="logon">● 登录中</small>';
  if(s.login_age==null)return '<small class="logoff">○ 从未登录</small>';
  const age=s.login_age;
  const t=age<60?age+' 秒':age<3600?Math.floor(age/60)+' 分钟':age<86400?Math.floor(age/3600)+' 小时':Math.floor(age/86400)+' 天';
  return '<small class="logoff">○ '+t+'前</small>';
}
function displayDetection(data){
  if(!data)return;
  $('stores').innerHTML=data.stores.length?data.stores.map((s,i)=>'<div class="entry"><div class="fileicon">'+icon('hdd-stack')+'</div><div class="meta"><strong>'+esc(s.account?'QQ '+s.account:'NTQQ 消息库')+'</strong><small>'+esc(s.path)+'</small><small>'+num(Math.round(s.size/1048576))+' MiB</small>'+loginText(s)+'</div><button class="soft openStore" data-n="'+i+'" title="打开消息库" aria-label="打开 '+esc(s.account)+' 消息库">读取 '+icon('arrow-up-right')+'</button></div>').join(''):'<div class="entry muted">未找到消息库。可选择 Tencent Files 或账号目录。</div>';
  document.querySelectorAll('.openStore').forEach(b=>b.onclick=async()=>{try{await openSource(await api().describe(data.stores[Number(b.dataset.n)].path));}catch(e){error(e);}});
  $('processes').innerHTML=data.processes.length?data.processes.map(p=>'<div class="entry"><span class="dot"></span><div class="meta"><strong>QQ 正在运行 · PID '+esc(p.pid)+'</strong><small>'+esc(p.path || '程序路径不可用')+'</small></div></div>').join(''):'<div class="entry muted">未检测到运行中的 QQ 主进程。</div>';
  if(plusEdition)plusUI.detected(data);
}
async function detect(){displayDetection(await api().detect());await qqRefresh();}

/* ── 直连 QQ 状态（纯 Python 管道，不依赖外部服务）─── */
let snowState={available:false,qq_pids:[],attached:false,account:'',protocols:0};
let depState=null;

async function qqRefresh(){
  try{snowState=await api().qq_status();}catch(_){return;}
  try{depState=await api().dep_status();}catch(_){depState=null;}

  const el=$('qqText');
  const btnStart=$('qqStart');
  const btnDep=$('depInstall');
  const depText=$('depText');

  // 依赖缺失时优先显示依赖问题
  if(depState){
    if(!depState.native || !depState.native.found){
      el.textContent='缺少 native 模块（shijian-helper.node / shijian-core.dll）。离线读库不受影响。';
      btnStart.hidden=true;btnDep.hidden=true;
      if(typeof LOG!=='undefined')LOG.warn('native 文件缺失: '+JSON.stringify(depState.native));
      return;
    }
    if(!depState.node_ok){
      el.textContent='需要 Node.js 才能连接 QQ（约 33 MB）。点右侧按钮自动下载，'
        +'不写注册表、不需管理员权限。';
      btnStart.hidden=true;btnDep.hidden=false;
      if(depText){depText.hidden=true;}
      if(typeof LOG!=='undefined')LOG.warn('未找到 node，需要下载');
      return;
    }
    btnDep.hidden=true;
  }

  if(!snowState.qq_pids||!snowState.qq_pids.length){
    el.textContent='未检测到运行中的 QQ。请先启动并登录 QQ。';
    btnStart.hidden=true;return;
  }
  if(snowState.attached){
    el.textContent='已连接 QQ '+snowState.account+' · 可用 '+snowState.protocols+' 个协议';
    btnStart.hidden=true;
  }else{
    el.textContent='QQ 已运行（PID '+(snowState.qq_pids||[]).join(', ')+'）。'
      +'点「连接 QQ」建立连接，之后取密钥只需 0.1 秒。';
    btnStart.hidden=false;
  }
}

bind('qqStart',async()=>{
  if(typeof LOG!=='undefined')LOG.info('用户操作: 连接 QQ（直连模式）');
  const r=await busy(()=>api().qq_attach(),'正在连接 QQ…');
  await qqRefresh();
  toast(r&&r.ok?'已连接 QQ':'连接失败，详见提示');
  if(r&&!r.ok&&r.error)throw Error(r.error);
});

/* 下载 Node（静默安装到 %LOCALAPPDATA%\\Shijian\\node） */
bind('depInstall',async()=>{
  if(typeof LOG!=='undefined')LOG.info('用户操作: 下载 Node.js 便携版');
  const bar=$('depBar'),fill=$('depBarFill'),txt=$('depText');
  if(bar)bar.hidden=false;
  if(txt){txt.hidden=false;txt.textContent='正在准备…';}
  $('depInstall').disabled=true;

  // 轮询进度
  const timer=setInterval(async()=>{
    try{
      const p=await rawApi().dep_node_progress();
      if(!p)return;
      if(fill&&p.pct>=0)fill.style.width=p.pct.toFixed(1)+'%';
      if(txt)txt.textContent=p.msg||'';
    }catch(_){}
  },500);

  try{
    const r=await api().dep_install_node();
    if(fill)fill.style.width='100%';
    if(txt)txt.textContent='已安装：'+(r.path||'');
    toast('Node.js 已就绪');
    if(typeof LOG!=='undefined')LOG.info('Node 安装完成: '+(r.path||''));
  }catch(e){
    if(txt)txt.textContent='下载失败：'+(e.message||e);
    if(typeof LOG!=='undefined')LOG.error('Node 下载失败: '+(e.message||e));
    throw e;
  }finally{
    clearInterval(timer);
    $('depInstall').disabled=false;
    setTimeout(()=>{if(bar)bar.hidden=true;},2500);
    await qqRefresh();
  }
});
bind('refresh',async()=>{await detect();toast('已更新本机检测结果');});
bind('folder',async()=>displayDetection(await api().add_root()));
bind('launch',async()=>{if(await api().launch_qq()){toast('已请求启动 QQ');setTimeout(()=>detect().catch(error),2200);}});
const RING_C = 2*Math.PI*34;
function paintJob(j){
  if(!j||!state.busy)return;
  const ring=$('busyRing'),fg=$('ringFg'),pctEl=$('ringPct'),
        bar=document.querySelector('.jobbar'),fill=$('jobFill'),note=$('jobNote');
  if(j.text)$('busyText').textContent=j.text;
  const has=j.pct!=null&&j.pct>=0&&j.total>0;
  if(has){
    const p=Math.max(0,Math.min(100,Number(j.pct)));
    if(fg){fg.style.strokeDasharray=RING_C.toFixed(1);fg.style.strokeDashoffset=(RING_C*(1-p/100)).toFixed(1);}
    if(ring)ring.classList.remove('indet');
    if(bar)bar.classList.remove('indet');
    if(fill)fill.style.width=p+'%';
    if(pctEl)pctEl.textContent=Math.round(p)+'%';
    if(note)note.textContent='已处理 '+num(j.cur)+' / '+num(j.total);
  }else{
    if(ring)ring.classList.add('indet');
    if(bar)bar.classList.add('indet');
    if(pctEl)pctEl.textContent='';
    if(note)note.textContent=j.cancelling?'正在取消…':'';
  }
}
async function busy(task,title){
  if(state.busy)throw Error('请等待当前操作完成。');
  state.busy=true;close();
  const ring=$('busyRing'),bar=document.querySelector('.jobbar');
  $('busyText').textContent=title;$('busy').hidden=false;$('cancel').disabled=false;
  if($('jobFill'))$('jobFill').style.width='0%';
  if($('jobNote'))$('jobNote').textContent='';
  if($('ringPct'))$('ringPct').textContent='';
  if(ring)ring.classList.add('indet');
  if(bar)bar.classList.add('indet');
  if(typeof LOG!=='undefined')LOG.info('开始后台任务');
  const t0=performance.now();
  const timer=setInterval(async()=>{
    try{paintJob(await rawApi().job());}catch(_){}
  },350);
  try{
    const r=await task();
    if(typeof LOG!=='undefined')LOG.info(`后台任务完成（${Math.round(performance.now()-t0)} ms）`);
    return r;
  }catch(err){
    if(typeof LOG!=='undefined')LOG.warn(`后台任务中断（${Math.round(performance.now()-t0)} ms）`);
    throw err;
  }finally{
    clearInterval(timer);state.busy=false;
    if(ring)ring.classList.remove('indet');
    if(bar)bar.classList.remove('indet');
    $('busy').hidden=true;
  }
}
bind('cancel',async()=>{
  const btn=$('cancel');
  btn.disabled=true;btn.textContent='正在停止…';
  $('busyText').textContent='正在停止…';
  if($('jobNote'))$('jobNote').textContent='已截断，不再下载';
  if($('busyRing'))$('busyRing').classList.add('indet');
  if(typeof LOG!=='undefined')LOG.warn('用户点了停止');
  try{await api().cancel();}catch(_){}
  // 后台可能在收尾，界面立刻恢复，绝不再等它转圈
  state.busy=false;
  $('busy').hidden=true;
  btn.textContent='取消操作';btn.disabled=false;
  toast('已停止');
});
function resetFilters(){$('match').value='literal';['q','sender','type','role','start','end'].forEach(id=>$(id).value='');}
async function loadArchive(task){
  const a=await busy(task,'正在打开档案…');if(!a)return;
  chooserState={items:[],kind:'',q:'',lastChat:null};
  await displayArchive(a);
}
async function displayArchive(a, silent=false){
  loadState={loaded:0,total:0,pending:0,busy:false,source:''};
  state.archive=a;state.conv='';state.kind='';state.order='desc';$('sort').textContent='最新在前';
  $('findChat').value=chooserState.q;resetFilters();$('filters').hidden=true;$('filtersBtn').setAttribute('aria-expanded','false');
  const types=a.types || ['文本','图片','文件','语音','视频','表情','引用','系统','卡片','其他'];
  $('type').innerHTML='<option value="">全部类型</option>'+types.map(t=>'<option>'+esc(t)+'</option>').join('');
  updateOrigin(a);
  drawChats();
  if(!silent){nav(true);}else{$('resume').hidden=false;}
  await query(true);if(a.note&&!silent)toast(a.note);
  if(a.pending>0)startBackgroundLoad();
}

/* ── 后台增量加载 ─────────────────────────────────── */
let loadState={loaded:0,total:0,pending:0,busy:false,source:''};
function updateOrigin(a){
  if(a){
    loadState.loaded=a.loaded??a.messages??0;
    loadState.total=a.total??loadState.loaded;
    loadState.pending=a.pending??0;
    loadState.source=a.source||'';
  }
  const info=loadState.pending
    ? '已载入 '+num(loadState.loaded)+' / '+num(loadState.total)+(loadState.stopped?' · 已暂停':'')
    : num(loadState.loaded)+' 条消息';
  $('origin').textContent=[loadState.source,info].filter(Boolean).join(' · ');
  $('origin').title=$('origin').textContent;
}
async function startBackgroundLoad(){
  const session=loadState;
  if(session.busy)return;
  session.busy=true;
  try{
    while(session===loadState && session.pending>0){
      const r=await api().load_more(5000);
      if(session!==loadState)return;
      if(!r){session.stopped=true;break;}
      session.loaded=r.loaded??session.loaded;
      session.pending=r.pending??session.pending;
      if(r.added>0){
        Object.assign(state.archive,{chats:r.chats,types:r.types,messages:r.messages});
        drawChats();
        if(state.history.length===1 && !debounce)await query(false,true);
      }
      if(r.done || !r.added){session.stopped=session.pending>0;break;}
    }
  }catch(e){
    if(session===loadState){session.stopped=true;toast('后台加载已暂停');}
  }finally{
    session.busy=false;if(session===loadState)updateOrigin();
  }
}
/* 搜索/筛选时提示数据未加载完 */
function warnPartial(){
  if(loadState.pending>0){
    toast('仍有 '+num(loadState.pending)+' 条在后台加载，当前搜索结果可能不全');
    return true;
  }
  return false;
}
async function openSource(s){
  if(!s)return;
  if(typeof LOG!=='undefined')LOG.info('打开数据源');
  if(!s.encrypted){await loadArchive(()=>api().import_file(s.path,''));return;}
  if(archiveEdition){
    modal('打开加密备份','<p class="muted">输入这份离线备份已有的数据库密钥。</p><label class="formfield">备份密钥<input type="password" id="backupPassword" autocomplete="off"></label><div class="modalbuttons"><button id="readBackup" class="primary">打开备份</button></div>');
    bind('readBackup',()=>{const key=$('backupPassword').value;$('backupPassword').value='';return loadArchive(()=>api().import_file(s.path,key));});
    return;
  }
  await automatic(s);
}
async function automatic(source,port=null,token='',confirmed=false,remember=false){
  const r=await busy(()=>api().automatic(source.path,port,token,confirmed,remember),'正在核对账号并自动获取数据库密钥…');
  if(r.step==='choose'){chooseChats(r,source);return;}
  if(r.step==='ready'){await displayArchive(r.archive);return;}
  if(r.step==='history'){historyChooser(r,r.reason);return;}
  if(r.step==='connect'){connectForm(r.reason,source);return;}
  if(r.step==='confirm'){
    modal('确认备份所属账号','<p>当前服务已登录 QQ '+esc(r.account)+'。请确认此备份属于该账号。</p><pre>'+esc(source.path)+'</pre><div class="modalbuttons"><button class="primary" id="confirmBackup">确认并读取</button></div>');
    bind('confirmBackup',()=>automatic(source,null,'',true));return;
  }
  if(r.step==='busy'){
    modal('已自动取得数据库密钥','<p>'+esc(r.reason)+'</p><div class="modalbuttons"><button class="primary" id="retryDb">重试完整库</button></div>');
    bind('retryDb',()=>automatic(source));
    }
}
/* 会话选择：列出群/私聊，用户挑一个再加载 */
function chooseChats(r,source){
  state.request++;clearTimeout(debounce);debounce=null;
  loadState={loaded:0,total:0,pending:0,busy:false,source:''};
  $('stream').replaceChildren();$('results').textContent='';$('queryProblem').hidden=true;
  $('prev').disabled=true;$('next').disabled=true;
  state.source=source||null;
  chooserState.items=r.chats||[];chooserState.kind='';chooserState.q='';chooserState.lastChat=null;
  state.archive=null;                 // 未打开档案 → nav 走"选会话"分支
  $('findChat').value='';
  nav(true);                          // 先切页
  drawChooser();                      // 再渲染列表（顺序不能反，否则被 nav 覆盖）
  if(r.note)toast(r.note);
}
function drawChooser(){
  const list=chooserState.items;
  $('chatCount').textContent=num(list.length)+' 个';
  document.querySelectorAll('#kinds button').forEach(b=>b.classList.toggle('on',b.dataset.kind===chooserState.kind));
  const q=folded(chooserState.q);
  const shown=list.filter(c=>(!chooserState.kind||c.kind===chooserState.kind)
    &&(!q||folded(c.name+' '+c.id).includes(q)));
  const cur=chooserState.lastChat;
  $('chats').innerHTML=shown.length?shown.map((c,i)=>
    '<button class="chat'+(cur&&cur.id===c.id&&cur.kind===c.kind?' active':'')+'" data-n="'+i+'" title="'+esc(c.name+' ('+c.id+')')+'">'
    +avatar(c.avatar_data,c.id,c.kind==='group',esc(c.letter||'?'))
    +'<span><strong>'+esc(c.name)+'</strong><small>'+esc(kindName[c.kind]||'会话')+' · '+esc(c.id)+(c.sub?' · '+esc(c.sub):'')+'</small></span>'
    +'</button>').join(''):'<p class="muted p-2">没有匹配的会话</p>';
  document.querySelectorAll('.chat').forEach(b=>b.onclick=()=>{
    openChooserChat(shown[Number(b.dataset.n)]).catch(error);
  });
  $('title').textContent=cur?cur.name:'选择一个会话';
  if(cur&&state.archive)updateOrigin();
  else $('origin').textContent='共 '+num(list.length)+' 个会话';
}
async function openChooserChat(c){

  const a=await busy(()=>api().load_conversation(c.kind,c.id),'正在读取「'+c.name+'」…');
  chooserState.lastChat=c;
  await displayArchive(a);
}
function connectForm(reason='',source=null){
  const backup=source?'<details><summary>离线备份已有密钥</summary><label class="formfield">仅用于此备份<input id="backupKey" type="password" autocomplete="off"></label><button class="soft" id="useBackup">用已有密钥打开</button></details>':'';
  const credHint=(window._shijianPlat&&window._shijianPlat.is_macos)?'在本地安全配置中记住此服务连接':'在 Windows 凭据管理器中记住此服务连接';
  modal('连接已登录的本机服务',(reason?'<p>'+esc(reason)+'</p>':'')+'<p class="muted">通常直接从本地缓存或 QQ 进程读取密钥，不需要这一步。只有在本机另开了兼容的 OneBot 接口时，才用这里的端口连过去。</p><label class="formfield">127.0.0.1 端口<input id="port" type="number" value="3000" min="1" max="65535"></label><label class="formfield">服务访问令牌（按服务配置）<input type="password" autocomplete="off" id="token"></label><label class="muted"><input type="checkbox" id="remember"> '+credHint+'</label><div class="modalbuttons"><button class="textbtn" id="forgetConn">清除已保存连接</button><button id="connect" class="primary">连接并读取</button></div>'+backup);
  bind('forgetConn',async()=>{await api().forget_connection();toast('已清除拾笺保存的连接');});
  bind('connect',async()=>{
    const port=$('port').value,token=$('token').value,remember=$('remember').checked;$('token').value='';
    if(source){await automatic(source,port,token,false,remember);return;}
    historyChooser(await busy(()=>api().connect_gateway(port,token,remember),'正在连接本机服务…'));
  });
  if(source)bind('useBackup',()=>{const k=$('backupKey').value;$('backupKey').value='';return loadArchive(()=>api().import_file(source.path,k));});
}
async function pickArchive(){await openSource(await api().pick_file());}
bind('open',pickArchive);
function drawChats(){
  /* 从群列表进来的，左侧始终显示群列表，方便随时切换 */
  if(chooserState.items.length){drawChooser();return;}
  const a=state.archive;if(!a)return;
  $('chatCount').textContent=num(a.chats.length)+' 个';
  document.querySelectorAll('#kinds button').forEach(b=>b.classList.toggle('on',b.dataset.kind===state.kind));
  const q=folded($('findChat').value.trim());
  let chats=a.chats.filter(c=>(!state.kind||c.kind===state.kind)&&(!q||folded(c.title+' '+c.peer).includes(q)));
  if(!q && !state.kind)chats=[{conv:'',kind:'all',title:'全部会话',total:a.messages},...chats];
  $('chats').innerHTML=chats.length?chats.map((c,i)=>'<button class="chat '+(state.conv===c.conv?'active':'')+'" data-n="'+i+'" title="'+esc(c.title)+'">'+avatar(c.avatar_data,c.peer,c.kind==='group',icon(({group:'people',private:'person',all:'collection'})[c.kind]||'journal-text'))+'<span><strong>'+esc(c.title)+'</strong><small>'+esc(kindName[c.kind]||'档案')+' · '+num(c.total)+' 条</small></span></button>').join(''):'<p class="muted p-2">没有匹配的会话</p>';
  document.querySelectorAll('.chat').forEach(b=>b.onclick=()=>{state.conv=chats[Number(b.dataset.n)].conv;drawChats();query(true).catch(error);});
  $('title').textContent=a.chats.find(c=>c.conv===state.conv)?.title||'全部会话';
}
/* 搜索框：选群阶段过滤群列表，查看阶段过滤会话 —— 只能绑定一次，否则后者覆盖前者 */
function applySearch(){
  const v=$('findChat').value.trim();
  if(chooserState.items.length){chooserState.q=v;drawChooser();}
  else{drawChats();}
}
$('findChat').oninput=applySearch;
$('findChat').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();applySearch();}};
document.querySelectorAll('#kinds button').forEach(b=>b.onclick=()=>{
  if(chooserState.items.length){chooserState.kind=b.dataset.kind;drawChooser();return;}
  state.kind=b.dataset.kind;drawChats();
});
function filterCount(){
  return ['sender','type','role','start','end'].filter(id=>$(id).value.trim()).length+($('match').value==='words'?1:0);
}
function showFilters(open){
  $('filters').hidden=!open;
  $('filtersBtn').setAttribute('aria-expanded',String(open));
}
function currentFilters(){return Object.fromEntries([['conv',state.conv],['order',state.order],...['q','sender','role','type','start','end','match'].map(k=>[k,$(k).value])]);}
async function query(reset, keepPosition=false){
  if(!state.archive)return;
  clearTimeout(debounce);debounce=null;
  const ticket=++state.request;
  const y=$('stream').scrollTop;
  const count=filterCount();
  $('filterLabel').textContent=count?'筛选 · '+count:'筛选';
  $('queryProblem').hidden=true;
  if(reset)state.history=[null];
  $('prev').disabled=true;$('next').disabled=true;$('export').disabled=true;
  let result;
  try {result=await api().messages(currentFilters(),state.history[state.history.length-1]);}
  catch(e){
    if(ticket!==state.request)return;
    state.items=[];state.next=null;state.total=0;
    $('stream').replaceChildren();$('results').textContent='检索未完成';
    $('queryProblem').textContent=String(e.message||e);$('queryProblem').hidden=false;
    if($('start').value && $('end').value && $('start').value>$('end').value)showFilters(true);
    return;
  }
  if(ticket!==state.request)return;
  $('export').disabled=false;
  if(result.avatars)for(const row of result.items){if(row.avatar_index!=null)row.avatar_data=result.avatars[row.avatar_index];}
  state.items=result.items;state.next=result.next;if(result.total!==null)state.total=result.total;
  const partial=loadState.pending>0?' · ⚠ 未加载完，结果可能不全':'';
  $('results').textContent=num(state.total)+' 条结果 · 第 '+num(state.history.length)+' 页'+partial;
  $('results').removeAttribute('title');if(partial)$('results').title='后台仍在加载 '+num(loadState.pending)+' 条，之后结果会更完整';
  $('prev').disabled=state.history.length<2;$('next').disabled=!state.next;
  const parts=[];let day=null;
  const preview=makePreview($('q').value,$('match').value);

/* 消息里的图片：优先显示缩略图，无缓存显示占位 */

/* 点击图片看大图 */
function showPicture(src){
  const box=document.createElement('div');
  box.className='picview';
  box.innerHTML='<img alt="" src="'+esc(src)+'">';
  box.onclick=()=>box.remove();
  document.body.append(box);
  const esc2=e=>{if(e.key==='Escape')box.remove();};
  document.addEventListener('keydown',esc2,{once:true});
}

document.addEventListener('click',e=>{
  const img=e.target.closest?.('.msgpic img');
  if(!img)return;
  e.stopPropagation();
  showPicture(img.getAttribute('src'));
},true);

document.addEventListener('keydown',e=>{
  if(e.key!=='Enter'&&e.key!==' ')return;
  const img=document.activeElement;
  if(!img||!img.matches?.('.msgpic img'))return;
  e.preventDefault();e.stopPropagation();
  showPicture(img.getAttribute('src'));
},true);

function pictureBlock(r){
  const pics=r.pictures;
  if(!Array.isArray(pics)||!pics.length)return '';
  const html=pics.slice(0,4).map(p=>{
    const label=(p.width&&p.height)?p.width+'×'+p.height:'图片';
    const emo=p.emoji?' emoji':'';
    if(p.data){
      return '<figure class="msgpic'+emo+'"><img src="'+esc(p.data)+'" '
        +'alt="'+esc(label)+'" loading="lazy" decoding="async" '
        +'data-w="'+esc(String(p.width||''))+'" data-h="'+esc(String(p.height||''))+'" '
        +'role="button" tabindex="0"><figcaption>'+esc(label)
        +(p.state==='downloaded'?' · 已下载':'')+'</figcaption></figure>';
    }
    const why=p.state==='missing'?(p.reason||'未缓存'):
      (p.state==='toobig'?'图片过大':(p.reason||'不可用'));
    return '<figure class="msgpic missing'+emo+'"><span class="picph">'
      +icon('image')+'<b>'+esc(label)+'</b><small>'+esc(why)+'</small></span></figure>';
  }).join('');
  return '<div class="msgpics">'+html+'</div>';
}

  result.items.forEach((r,i)=>{
    const d=(r.time_iso||'时间未记录').split(' ')[0];
    if(d!==day){parts.push('<div class="datehead">'+esc(d)+'</div>');day=d;}
    const name=r.nickname||r.sender_uin||r.sender_uid||'发送者未记录';
    const tag=roles[r.role_at_send];
    const id=r.nickname?(r.sender_uin||r.sender_uid):'';
    parts.push('<div class="message" role="button" tabindex="0" data-n="'+i+'">'+avatar(r.avatar_data,r.sender_uin,false,esc(r.nickname?Array.from(r.nickname)[0]:iconFallback(r.kind)))+'<div class="mcontent"><div class="mmeta"><strong>'+esc(name)+'</strong><span>'+esc(id || '')+'</span>'+(tag?'<span class="tag">'+esc(tag)+'</span>':'')+'<time>'+esc((r.time_iso||'').split(' ')[1]||'')+'</time></div><div class="bodytext">'+preview(r.text)+'</div>'+pictureBlock(r)+(!state.conv?'<small>'+esc(r.title)+'</small>':'')+'</div></div>');
  });
  const filtered=!!$('q').value.trim()||count>0;
  $('stream').innerHTML=parts.join('')||'<div class="empty"><span class="svgicon">'+icon(filtered?'search':'journal-text')+'</span><h2>'+(filtered?'没有匹配的消息':'没有消息记录')+'</h2>'+(filtered?'<button id="resetSearch" class="soft">清除搜索与筛选</button>':'')+'</div>';
  if($('resetSearch'))bind('resetSearch',()=>{resetFilters();return query(true);});
  $('stream').scrollTop=keepPosition?y:0;document.querySelectorAll('.message').forEach(b=>{b.onclick=()=>detail(state.items[Number(b.dataset.n)]);b.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();b.click();}};});
}
const textSegments=typeof Intl.Segmenter==='function'?new Intl.Segmenter('zh',{granularity:'grapheme'}):null;
function makePreview(query,mode){
  const fold=s=>folded(s).replace(/ß/g,'ss').replace(/ς/g,'σ');
  const literal=fold(query.trim());
  const terms=literal ? [...new Set(mode==='words'?literal.split(/\s+/):[literal])]:[];
  return raw=>{
    const source=String(raw??'');
    const plain=()=>esc(source.slice(0,1200))+(source.length>1200?'…':'');
    if(!terms.length)return plain();
    const value=fold(source);
    const found=terms.map(term=>value.indexOf(term)).filter(i=>i>=0);
    if(!found.length)return plain();
    const first=found.reduce((earliest,i)=>Math.min(earliest,i));
    const start=first<1000?0:Math.max(0,first-140);
    const end=Math.min(value.length,start+1200);
    const spans=[];
    for(const term of terms){
      for(let i=value.indexOf(term,start);i>=0&&i<end;i=value.indexOf(term,i+term.length)){
        spans.push([i,Math.min(end,i+term.length)]);
      }
    }
    spans.sort((a,b)=>a[0]-b[0]);
    const merged=[];
    for(const hit of spans){
      const last=merged.at(-1);
      if(last&&last[1]>=hit[0])last[1]=Math.max(last[1],hit[1]);
      else merged.push(hit);
    }
    let out=start?'…':'';
    if(source===value || /^[\x00-\x7f\u3400-\u9fff]+$/.test(source)){
      let pos=start;
      for(const [a,b] of merged){out+=esc(source.slice(pos,a))+'<mark>'+esc(source.slice(a,b))+'</mark>';pos=b;}
      out+=esc(source.slice(pos,end));
    }else{
      // Normalization can expand one character or combine several. Paint original graphemes.
      const units=textSegments?textSegments.segment(source):source;
      let pos=0,idx=0,marked=false;
      for(const unit of units){
        const glyph=unit.segment??unit;
        const next=pos+fold(glyph).length;
        if(pos>=end)break;
        if(next>start){
          while(idx<merged.length && merged[idx][1]<=pos)idx++;
          const on=idx<merged.length && merged[idx][0]<next;
          if(on!==marked){out+=on?'<mark>':'</mark>';marked=on;}
          out+=esc(glyph);
        }
        pos=next;
      }
      if(marked)out+='</mark>';
    }
    return out+(end<value.length?'…':'');
  };
}
function iconFallback(k){return k==='group'?'群':'聊';}
let debounce;
['q','sender','type','role','start','end','match'].forEach(id=>$(id).oninput=()=>{
  const partial=warnPartial();          // 数据没加载完就提醒用户
  clearTimeout(debounce);state.request++;$('next').disabled=true;$('prev').disabled=true;$('export').disabled=true;
  debounce=setTimeout(()=>{query(true).catch(error);if(partial)updateOrigin();},250);
});
bind('filtersBtn',()=>showFilters($('filters').hidden));
bind('clear',()=>{resetFilters();return query(true);});
bind('sort',()=>{state.order=state.order==='desc'?'asc':'desc';$('sort').textContent=state.order==='desc'?'最新在前':'最早在前';return query(true);});
bind('next',()=>{if(state.next){state.history.push(state.next);state.next=null;return query(false);}});
bind('prev',()=>{if(state.history.length>1){state.history.pop();return query(false);}});
function detail(r){
  const fields=[['会话',r.title+' · '+r.peer],['发送时间',r.time_iso],['发送者 QQ',r.sender_uin],['发送者 UID',r.sender_uid],['消息中的昵称',r.recorded_nickname ?? r.nickname],['补全昵称',r.recorded_nickname === '' ? r.nickname : '—'],['发送时身份',r.kind==='private'?'私聊不适用':roles[r.role_at_send]||'未记录'],['消息类型',r.type_label],['消息 ID',r.msg_id],['会话序号',r.seq]];
  modal('消息详情','<dl class="detailgrid">'+fields.map(([k,v])=>'<dt>'+k+'</dt><dd>'+esc(v||'未记录')+'</dd>').join('')+'</dl><pre>'+esc(r.text)+'</pre><details><summary>附加字段</summary><pre>'+esc(JSON.stringify(r.extra,null,2))+'</pre></details><div class="modalbuttons"><button class="soft" id="copy">复制正文</button></div>');
  bind('copy',async()=>{const t=document.createElement('textarea');t.value=r.text;$('modalBody').append(t);t.select();const ok=document.execCommand('copy');t.remove();if(ok)toast('已复制正文');else throw Error('剪贴板不可用，可直接选中正文复制。');});
}
bind('export',()=>{
  /* 优先：从会话清单进来的，只导出当前选中的那个 */
  const picked=chooserState.lastChat;
  if(picked&&picked.kind&&picked.id){
    modal('导出这个会话',
      '<p class="muted">只导出 <b>'+esc(picked.name)+'</b>（'+esc(kindName[picked.kind]||'会话')+' · '+esc(picked.id)+'）的记录。</p>'
      +'<label class="formfield">文件格式<select id="format">'
      +'<option value="jsonl">JSONL · 完整字段</option>'
      +'<option value="csv">CSV · 表格</option>'
      +'<option value="txt">TXT · 纯文本</option>'
      +'</select></label>'
      +'<label class="pref-row"><span><strong>同时下载图片</strong><small>默认不勾：联网取图很慢，每张 2~15 秒，几百张可能十几分钟。已缓存的走本地，不会重复下载。勾上后进度条会显示当前张数。</small></span><input type="checkbox" id="withImages"></label>'
      +'<div class="modalbuttons"><button class="primary" id="saveOne">选择保存位置</button></div>');
    bind('saveOne',async()=>{
      const fmt=$('format').value, imgs=$('withImages').checked;
      close();
      if(typeof LOG!=='undefined')LOG.info('导出格式 '+fmt+(imgs?' · 含图片':' · 不含图片'));
      const r=await busy(()=>api().export_conversation(picked.kind,picked.id,fmt,picked.name,imgs),
                         '正在导出「'+picked.name+'」…');
      if(r&&r.saved)toast('已导出 '+num(r.count)+' 条到 '+r.path);
    });
    return;
  }
  const chats=state.archive.chats;
  modal('导出聊天记录','<label class="formfield">导出范围<select id="scope"><option value="filtered">当前筛选结果（'+num(state.total)+' 条）</option><option value="chat">当前会话的全部记录</option><option value="multi">选择多个会话</option><option value="all">整份档案</option></select></label><label class="formfield" id="multibox" hidden>会话（Ctrl / Shift 多选）<select id="multi" multiple size="6">'+chats.map((c,i)=>'<option value="'+i+'">'+esc(kindName[c.kind]+' · '+c.title)+'</option>').join('')+'</select></label><label class="formfield">文件格式<select id="format"><option value="txt">TXT · 纯文本</option><option value="jsonl">JSONL · 完整字段，可重新导入</option><option value="csv">CSV · 表格</option><option value="html">HTML · 离线阅读</option><option value="sjdb">SJDB · 可立即检索的拾笺档案</option></select></label><div class="modalbuttons"><button class="primary" id="save">选择保存位置</button></div>');
  if(!state.conv)$('scope').querySelector('[value="chat"]').disabled=true;
  $('scope').onchange=()=>$('multibox').hidden=$('scope').value!=='multi';
  bind('save',async()=>{const scope=$('scope').value,fmt=$('format').value;let f={order:state.order};
    if(scope==='filtered')f=currentFilters();if(scope==='chat')f.conv=state.conv;
    if(scope==='multi'){f.convs=Array.from($('multi').selectedOptions,o=>chats[Number(o.value)].conv);if(!f.convs.length)throw Error('请至少选择一个会话。');}
    const res=await busy(()=>api().export(f,fmt),'正在准备导出…');if(res)modal('导出完成','<p>已保存 '+num(res.count)+' 条消息。</p><pre>'+esc(res.path)+'</pre>');
  });
});
document.addEventListener('dragover',e=>e.preventDefault());document.addEventListener('drop',e=>e.preventDefault());
document.addEventListener('keydown',e=>{if(e.ctrlKey&&e.key.toLowerCase()==='f'&&!$('modal').open&&!$('reader').hidden&&state.archive){e.preventDefault();$('q').focus();$('q').select();}});
document.addEventListener('click',e=>{if(!$('displayTools').contains(e.target))$('displayTools').open=false;});
document.addEventListener('keydown',e=>{if(e.key==='Escape' && $('displayTools').open){$('displayTools').open=false;$('displayTools').querySelector('summary').focus();}});
bind('profileDb',async()=>{
  const info=await busy(()=>api().use_profile_db(),'正在读取资料库…');
  if(!info||info.ok===false)return;
  state.archive=Object.assign({},state.archive,{chats:info.chats,types:info.types,messages:info.messages});
  drawChats();await query(true);
  toast('已从资料库读入 '+num(info.matched)+' 条昵称，补全 '+num(info.filled)+' 条消息');
});
bind('avatarNet',async()=>{
  onlineAvatars=!onlineAvatars;
  $('avatarNet').textContent='在线头像：'+(onlineAvatars?'开':'关');
  $('avatarNet').setAttribute('aria-pressed',String(onlineAvatars));
  $('sizeLabel').hidden=!onlineAvatars;
  if(onlineAvatars)noAvatar.clear();
  try{await rawApi().save_settings({view:{online_avatars:onlineAvatars}});}catch(_){}
  drawChats();await query(false,true);
});
/* 头像尺寸：/0 是原图（体积大但清晰），其余为缩放档 */
$('avatarSize').onchange=async()=>{try{
  avatarSize=Number($('avatarSize').value);
  noAvatar.clear();          // 换尺寸后重新试一次
  try{await rawApi().save_settings({view:{avatar_size:avatarSize}});}catch(_){}
  drawChats();await query(false,true);
}catch(e){error(e);}};
bind('contacts',()=>{
  modal('补充昵称与头像','<p>选择 UTF-8 编码的 CSV 或 JSON 通讯录。每条资料填写 qq 或 uid，昵称填 nickname。头像填 avatar，可引用通讯录旁的 PNG、JPEG 或 WebP（每张最多 192 KiB）。</p><p class="muted">群名片可填 group_id 和 card。群资料可单独填 group_id、group_name 和 avatar。多账号档案需填写 account。</p><p class="muted">资料应用于当前副本。导出整份 SJDB 即可保留补全结果。</p><div class="modalbuttons"><button class="primary" id="chooseContacts">选择通讯录</button></div>');
  bind('chooseContacts',async()=>{
    const info=await busy(()=>api().contacts(),'正在匹配通讯录…');
    if(info){state.archive=info;drawChats();await query(true);toast('已匹配 '+num(info.matched)+' 条资料');}
  });
});
window.addEventListener('pywebviewready',()=>{
  if(typeof LOG!=='undefined'){
    LOG.info('界面已就绪 · ' + (archiveEdition ? '档案查看器' : plusEdition ? '拾笺 Plus' : 'QQ 聊天记录'));
  }
  // 全局兜底：任何未捕获的异常都进日志
  window.addEventListener('error', ev => {
    if(typeof LOG!=='undefined')
      LOG.error('界面脚本异常，行号 '+ev.lineno);
  });
  window.addEventListener('unhandledrejection', ev => {
    if(typeof LOG!=='undefined')
      LOG.error('异步界面操作未完成');
  });
  if(archiveEdition){
    ['launch','refresh'].forEach(k=>$(k).hidden=true);
    document.querySelector('.hero p').textContent='打开 JSONL、拾笺档案或离线数据库备份，按会话、昵称和关键词查找消息。';
    $('archiveGuide').hidden=false;
    document.querySelector('.sources').hidden=true;
  } else {
    detect().catch(error);
    // 启动时按设置自动秒开已有缓存索引（微信 + QQ）
    (async () => {
      try {
        const st = typeof rawApi().settings_all === 'function' ? await rawApi().settings_all() : {};
        const app = (st && st.app) || {};
        const resumed = [];
        if (app.auto_load_qq !== false && !state.archive && typeof rawApi().qq_resume === 'function') {
          const qr = await rawApi().qq_resume();
          if (qr && qr.resumed && !state.archive) {
            await displayArchive(qr, true);
            resumed.push('QQ');
          }
        }
        if (app.auto_load_wechat !== false && typeof wxAutoResume === 'function') {
          if (await wxAutoResume()) resumed.push('微信');
        }
        if (resumed.length) toast('已自动恢复本地缓存（' + resumed.join(' / ') + '）');
      } catch (_) {}
    })();
  }
  // ── 后端日志轮询：把 Python 侧的进度/诊断拉进面板 ──
  nav(false);
  if(typeof rawApi().ui_log!=='function')return;
  let uiLogCursor = 0;
  let uiLogSeen = new Set();
  setInterval(async () => {
    try {
      const items = await rawApi().ui_log(uiLogCursor);
      if (!items || !items.length) return;
      for (const it of items) {
        uiLogCursor = Math.max(uiLogCursor, it.t);
        const key = it.t + '|' + it.text;
        if (uiLogSeen.has(key)) continue;
        uiLogSeen.add(key);
        (typeof LOG !== 'undefined' ? LOG : null)?.[it.level]?.('[后端] ' + it.text);
      }
      if (uiLogSeen.size > 2000) uiLogSeen = new Set();
    } catch (_) { }
  }, 800);

});

