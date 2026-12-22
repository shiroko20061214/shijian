'use strict';

function historyChooser(data,reason=''){
  const chats=(data.chats||[]).map(c=>{
    const name=String(c.title||c.peer), peer=String(c.peer);
    return {...c,title:name,peer,search:folded(name+' '+peer)};
  });
  const size=40;
  let kind='', text='', page=0, selected=chats.length===1?chats[0]:null;
  modal('选择会话',
    '<div class="online-picker"><p class="account-line">'+icon('person')+'已登录账号 <b>'+esc(data.account)+'</b></p>'+
    (reason?'<p class="muted">'+esc(reason)+'</p>':'')+
    '<label class="searchbox picker-search">'+icon('search')+'<input id="pickSearch" type="search" placeholder="搜索会话名称或号码" aria-label="搜索会话名称或号码"></label>'+
    '<div class="picker-bar"><div id="pickKinds" class="pick-kinds"><button data-kind="">全部</button><button data-kind="group">群聊</button><button data-kind="private">私聊</button></div><span id="pickCount" aria-live="polite"></span></div>'+
    '<div id="pickRows" class="pick-rows scroll" role="radiogroup" aria-label="会话"></div>'+
    '<div id="pickPages" class="pick-pages" hidden><button class="iconbtn" id="pickPrev" aria-label="上页">'+icon('arrow-left')+'</button><span id="pickPage"></span><button class="iconbtn" id="pickNext" aria-label="下页">'+icon('arrow-right')+'</button></div>'+
    '<details class="read-options"><summary>读取选项 <span id="pickScopeLabel">连续读取</span></summary><div class="read-fields"><label>读取范围<select id="gwScope"><option value="continuous">连续读取历史</option><option value="one">仅读取一批</option></select></label><label>每批条数<input id="count" type="number" value="100" min="2" max="100" required></label><label>起始序号 / ID<input id="seq" inputmode="numeric" value="0" title="0 表示从最近消息开始"></label></div></details>'+
    '<div class="pick-foot"><span id="pickSelected" aria-live="polite"></span><button id="readOne" class="primary">读取会话 '+icon('arrow-right')+'</button></div></div>');
  const search=$('pickSearch'),list=$('pickRows');
  let shown=chats;
  function choose(chat){
    selected=chat;
    $('pickSelected').textContent=chat?chat.title:'请选择一个会话';
    $('pickSelected').title=chat?chat.title+' · '+chat.peer:'';
    $('readOne').disabled=!chat;
    const selectedIndex=shown.indexOf(chat)-page*size;
    Array.from(list.querySelectorAll('button')).forEach((btn,i)=>{
      const on=shown[page*size+i]===chat;
      btn.setAttribute('aria-checked',String(on));
      btn.tabIndex=on || ((selectedIndex<0||selectedIndex>=size)&&i===0)?0:-1;
    });
  }
  function paint(focus=-1){
    const pages=Math.max(1,Math.ceil(shown.length/size));
    page=Math.min(Math.max(page,0),pages-1);
    const current=shown.slice(page*size,(page+1)*size);
    list.innerHTML=current.map((c,i)=>{
      const label=kindName[c.kind]||'会话';
      return '<button class="pick-row" data-n="'+i+'" role="radio" aria-checked="false">'+
        '<span class="pick-icon '+(c.kind==='group'?'group':'private')+'">'+icon(c.kind==='group'?'people':'person')+'</span>'+
        '<span class="pick-who"><strong>'+esc(c.title)+'</strong><small>'+esc(label)+' · '+esc(c.peer)+'</small></span>'+
        '<span class="pick-check" aria-hidden="true">'+icon('check2-circle')+'</span></button>';
    }).join('')||'<div class="picker-empty">'+icon('search')+'<strong>'+(chats.length?'没有匹配的会话':'当前账号没有可读取的会话')+'</strong></div>';
    list.scrollTop=0;
    $('pickCount').textContent=shown.length.toLocaleString()+' 个会话';
    $('pickPages').hidden=pages<2;$('pickPage').textContent=(page+1)+' / '+pages;
    $('pickPrev').disabled=page===0;$('pickNext').disabled=page+1===pages;
    document.querySelectorAll('#pickKinds button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.kind===kind)));
    choose(selected);
    if(focus>=0)list.children[focus]?.focus();
  }
  function filter(){
    text=folded(search.value.trim());
    shown=chats.filter(c=>(!kind||kind===c.kind)&&(!text||c.search.includes(text)));
    if(!shown.includes(selected))selected=null;
    page=0;paint();
  }
  $('pickKinds').onclick=e=>{const b=e.target.closest('button');if(b){kind=b.dataset.kind;filter();}};
  search.oninput=filter;
  list.onclick=e=>{const b=e.target.closest('button.pick-row');if(b)choose(shown[page*size+Number(b.dataset.n)]);};
  list.onkeydown=e=>{
    if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;
    const b=e.target.closest('button');if(!b)return;
    e.preventDefault();
    const i=page*size+Number(b.dataset.n);
    const next=e.key==='Home'?0:e.key==='End'?shown.length-1:Math.max(0,Math.min(shown.length-1,i+(e.key==='ArrowDown'?1:-1)));
    page=Math.floor(next/size);selected=shown[next];paint(next%size);
  };
  $('pickPrev').onclick=()=>{page--;paint();};$('pickNext').onclick=()=>{page++;paint();};
  $('gwScope').onchange=()=>{const one=$('gwScope').value==='one';$('pickScopeLabel').textContent=one?'仅读取一批':'连续读取';$('count').min=one?'1':'2';};
  bind('readOne',()=>{
    if(!selected)return;
    const count=$('count'), seq=$('seq'), continuous=$('gwScope').value==='continuous';
    seq.setCustomValidity(/^\d+$/.test(seq.value.trim()||'0')?'':'请输入非负整数。');
    if(!count.validity.valid||!seq.validity.valid){
      $('modal').querySelector('.read-options').open=true;
      (!count.validity.valid?count:seq).reportValidity();return;
    }
    const conv=selected.kind+':'+selected.peer, limit=count.value, anchor=seq.value.trim()||'0';
    return loadArchive(()=>api().gateway_page(conv,limit,anchor,continuous));
  });
  $('seq').oninput=e=>e.target.setCustomValidity('');
  paint();search.focus();
}

const runtimeLabels={node:['Node.js LTS','JavaScript 运行环境，含 npm。','JS'],python:['Python','Python 解释器，含 pip 和 venv。','Py']};
let runtimeTimer, runtimeTicket=0;
function runtimeRow(key){
  const [name,description,abbr]=runtimeLabels[key];
  const row=document.createElement('article');
  row.className='runtime-card panel';row.dataset.key=key;
  row.innerHTML='<div class="runtime-top"><span aria-hidden="true" class="runtime-icon '+key+'">'+abbr+'</span>'+
    '<div class="runtime-title"><h3>'+name+'</h3><p>'+description+'</p></div><span class="runtime-badge"></span></div>'+
    '<div class="runtime-meta"><span class="package-version"></span><small class="system-version"></small></div>'+
    '<div class="runtime-progress" hidden><div><span></span><b></b></div><progress max="100" value="0"></progress></div>'+
    '<p class="runtime-error" role="status" hidden></p><div class="runtime-actions"><button class="soft folder-runtime" hidden>打开目录</button><button class="primary start-runtime">下载并安装</button><button class="soft cancel-runtime" hidden>取消安装</button></div>';
  row.querySelector('.start-runtime').onclick=()=>runtimeChange(()=>api().install_runtime(key));
  row.querySelector('.cancel-runtime').onclick=()=>runtimeChange(async()=>{await api().cancel_runtime();return api().runtime_status();});
  row.querySelector('.folder-runtime').onclick=async()=>{try{await api().open_runtime_folder(key);}catch(e){error(e);}};
  $('runtimeList').append(row);return row;
}
function paintRuntimes(status){
  const active=Object.values(status).some(r=>r.busy);
  for(const key of Object.keys(runtimeLabels)){
    const r=status[key],row=$('runtimeList').querySelector('[data-key="'+key+'"]')||runtimeRow(key);
    const get=s=>row.querySelector(s);
    const badge=get('.runtime-badge');badge.textContent=r.ready?'已安装':r.busy?r.phase:r.system?'系统已有':'可安装';
    badge.dataset.ready=String(r.ready);
    get('.package-version').textContent='安装版本 '+r.version+'  ·  '+(r.size/1048576).toFixed(1)+' MiB';
    const sys=get('.system-version');
    sys.textContent=r.ready?r.path:r.system?'系统环境 '+(r.system.version||'')+' · '+r.system.path:'系统 PATH 中未检测到此环境';
    sys.title=sys.textContent;
    const prog=get('.runtime-progress');prog.hidden=!r.busy;
    prog.querySelector('span').textContent=r.phase;prog.querySelector('b').textContent=r.percent+'%';prog.querySelector('progress').value=r.percent;
    const problem=get('.runtime-error');problem.hidden=!r.error&&r.phase!=='已取消';problem.textContent=r.error||r.phase;
    get('.start-runtime').hidden=r.ready||r.busy;get('.start-runtime').disabled=active;
    get('.start-runtime').textContent=r.error?'重新下载':r.system?'安装独立副本':'下载并安装';
    get('.cancel-runtime').hidden=!r.busy;get('.folder-runtime').hidden=!r.ready;
  }
  clearTimeout(runtimeTimer);
  if(active&&!$('settings').hidden)runtimeTimer=setTimeout(()=>refreshRuntimes(false),400);
}
async function runtimeChange(action){
  clearTimeout(runtimeTimer);const ticket=++runtimeTicket;
  $('runtimeProblem').hidden=true;
  try{const s=await action();if(ticket===runtimeTicket)paintRuntimes(s);}
  catch(e){if(ticket===runtimeTicket){$('runtimeProblem').hidden=false;$('runtimeProblem').textContent=String(e.message||e);}}
}
function refreshRuntimes(refresh){return runtimeChange(()=>rawApi().runtime_status(refresh));}
bind('runtimeRefresh',()=>refreshRuntimes(true));bind('navSettings',()=>nav('settings'));


/* ── 聊天图片偏好 ────────────────────────────── */
async function picturePrefsPaint(){
  let data;
  try { data=await rawApi().picture_prefs(); } catch(_) { return; }
  const p=data.prefs||{};
  $('prefOnline').checked=!!p.online;
  $('prefExportImages').checked=!!p.export_images;
  $('prefMaxBytes').value=String(p.max_bytes||5242880);
  $('prefMaxPerLoad').value=String(p.max_per_load??20);
  pictureStatsPaint();
}

async function pictureStatsPaint(){
  const el=$('picStat');
  if(!el)return;
  let st;
  try { st=await rawApi().picture_stats(); } catch(_) { el.textContent=''; return; }
  if(!st || !st.exists){
    el.textContent='未定位到 QQ 图片缓存目录。';
    return;
  }
  el.textContent='本地缓存：'+st.hashes+' 个图片 · '+st.files+' 个文件'
    +'（普通图片 '+(st.pic_dir?'Pic':'—')+'，表情 '+(st.emoji_dir?'Emoji':'—')+'）';
}

async function picturePrefsSave(patch){
  try {
    await rawApi().set_picture_prefs(patch);
    if(typeof LOG!=='undefined')LOG.info('图片设置已保存: '+JSON.stringify(patch));
  } catch(e) {
    if(typeof LOG!=='undefined')LOG.error('保存图片设置失败: '+(e.message||e));
    error(e);
  }
}

['prefOnline','prefExportImages'].forEach(id=>{
  const el=$(id);
  if(!el)return;
  el.onchange=()=>picturePrefsSave(
    id==='prefOnline'?{online:el.checked}:{export_images:el.checked});
});

const maxBytes=$('prefMaxBytes');
if(maxBytes)maxBytes.onchange=()=>picturePrefsSave({max_bytes:Number(maxBytes.value)});

const maxPerLoad=$('prefMaxPerLoad');
if(maxPerLoad)maxPerLoad.onchange=()=>picturePrefsSave(
  {max_per_load:Math.max(0,Math.min(200,Number(maxPerLoad.value)||0))});

if($('navSettings')){
  const origNav=window.nav;
  // 切换设置页时刷新图片状态
  document.addEventListener('click',e=>{
    if(e.target.closest?.('#navSettings'))setTimeout(picturePrefsPaint,80);
  },true);
}

/* ── AI 接口（HTTP API）────────────────────────── */
async function apiPaint(){
  let st;
  try { st=await rawApi().api_status(); } catch(_) { return; }
  const on=$('prefApiOn'), port=$('prefApiPort'), stat=$('apiStat');
  if(!st)return;
  if(on)on.checked=!!st.running;
  if(port&&st.port)port.value=String(st.port);
  if(stat){
    stat.textContent = st.running
      ? '运行中：'+st.url+'  ·  token '+String(st.token).slice(0,10)+'…'
      : '未开启。勾选上方开关即可启动。';
  }
}

async function apiToggle(on){
  try {
    const st = on ? await rawApi().api_start() : await rawApi().api_stop();
    if(typeof LOG!=='undefined')LOG.info('API '+(on?'已启动':'已停止'));
    await apiPaint();
    return st;
  } catch(e) {
    if(typeof LOG!=='undefined')LOG.error('API 操作失败: '+(e.message||e));
    error(e);
  }
}

const apiOn=$('prefApiOn');
if(apiOn)apiOn.onchange=()=>apiToggle(apiOn.checked);

const apiPortEl=$('prefApiPort');
if(apiPortEl)apiPortEl.onchange=async()=>{
  const p=Math.max(1024,Math.min(65535,Number(apiPortEl.value)||8737));
  await rawApi().api_stop();
  await rawApi().api_start(p);
  await apiPaint();
};

if($('apiCopy'))$('apiCopy').onclick=async()=>{
  const st=await rawApi().api_status();
  const txt=`API: ${st.url}\nToken: ${st.token}\n信息文件: ${st.info_file}`;
  try { await navigator.clipboard.writeText(txt); toast('已复制 API 信息'); }
  catch { toast('复制失败，请手动查看 ' + st.info_file); }
};

if($('apiMcp'))$('apiMcp').onclick=async()=>{
  let info=window._shijianPlat;
  if(!info&&rawApi().platform_info){
    try{info=window._shijianPlat=await rawApi().platform_info();}catch(_){}
  }
  const cmd=(info&&info.mcp_command)||'Shijian-Plus.exe';
  const args=(info&&info.mcp_args)||['--mcp'];
  const isMac=!!(info&&info.is_macos);
  const cfg=JSON.stringify({
    mcpServers:{
      shijian:{command:cmd,args:args}
    }
  },null,2);
  const hint=isMac
    ? '把下面这段直接粘贴到 AI 客户端的 MCP 配置里（Antigravity / Claude Desktop / Cursor 等）即可使用，无需手动启动服务。'
    : '把下面这段加到 AI 客户端的 MCP 配置里（Claude Desktop / Cursor / Continue 等），command 换成 Shijian-Plus.exe 的完整路径。通过 stdio 启动拾笺时，AI 客户端需以管理员身份运行。';
  modal('MCP 配置',
    '<p class="muted">'+hint+'</p>'
    +'<pre style="max-height:280px;overflow:auto">'+esc(cfg)+'</pre>'
    +'<p class="muted">提供的工具：sources / open / chats / search / messages / export / qq_status / qq_groups / qq_key / pictures / wechat_accounts / wechat_open / wechat_chats / wechat_messages / wechat_export</p>'
    +'<div class="modalbuttons"><button class="soft" id="mcpCopy">复制配置</button><button class="primary" id="mcpOk">知道了</button></div>');
  bind('mcpCopy',async()=>{
    try{await navigator.clipboard.writeText(cfg);toast('已复制 MCP 配置');}
    catch{toast('复制失败，请手动选中复制');}
  });
  bind('mcpOk',close);
};

if($('navSettings')){
  document.addEventListener('click',e=>{
    if(e.target.closest?.('#navSettings'))setTimeout(apiPaint,90);
  },true);
}

/* ── 一键交接：开 API + 生成提示词 + 复制 ────────── */
if($('apiHandoff'))$('apiHandoff').onclick=async()=>{
  const btn=$('apiHandoff');
  const was=btn.innerHTML;
  btn.disabled=true;
  btn.textContent='正在开启 API…';
  try {
    const r=await rawApi().api_handoff();
    if(!r||!r.text)throw Error('生成失败');
    let copied=false;
    try {
      await navigator.clipboard.writeText(r.text);
      copied=true;
    } catch {
      // 剪贴板权限被拒时退回 textarea
      const ta=document.createElement('textarea');
      ta.value=r.text;
      ta.style.position='fixed';
      ta.style.opacity='0';
      document.body.append(ta);
      ta.select();
      copied=document.execCommand('copy');
      ta.remove();
    }
    if(copied){
      toast('提示词已复制 · 粘给 AI 即可');
      if(typeof LOG!=='undefined')LOG.info('已复制 AI 提示词，API '+r.url);
    } else {
      // 复制失败就把提示词显示出来让用户手动复制
      modal('提示词（自动复制失败，请手动复制）',
        '<p class="muted">API 已开启：'+esc(r.url)+'</p>'
        +'<textarea rows="16" style="width:100%;font-family:ui-monospace,Consolas,monospace;font-size:12px">'
        +esc(r.text)+'</textarea>'
        +'<div class="modalbuttons"><button class="primary" id="handoffOk">知道了</button></div>');
      bind('handoffOk',close);
      if(typeof LOG!=='undefined')LOG.warn('剪贴板不可用，已显示提示词供手动复制');
    }
    await apiPaint();
  } catch(e) {
    if(typeof LOG!=='undefined')LOG.error('交接失败: '+(e.message||e));
    error(e);
  } finally {
    btn.disabled=false;
    btn.innerHTML=was;
  }
};

/* ── 运行权限（提权）────────────────────────────── */
async function adminPaint(){
  const stat=$('adminStat'), btn=$('elevate');
  if(!stat)return;
  try{
    const st=await rawApi().settings_all();
    const admin=!!(st.runtime&&st.runtime.admin);
    stat.textContent = admin
      ? '当前以管理员身份运行，可以写入受保护目录。'
      : '当前是普通权限。写入被拒（WinError 5）时可点下面按钮重启为管理员。';
    if(btn){
      btn.disabled=admin;
      btn.textContent = admin ? '已是管理员' : '以管理员身份重启';
    }
  }catch(e){
    stat.textContent='权限检测失败：'+(e.message||e);
  }
}
async function viewPrefsPaint(){
  try{
    const st=await rawApi().settings_all();
    const v=(st&&st.view)||{};
    if(typeof onlineAvatars!=='undefined' && v.online_avatars!==undefined){
      onlineAvatars=!!v.online_avatars;
      if($('avatarNet')){
        $('avatarNet').textContent='在线头像：'+(onlineAvatars?'开':'关');
        $('avatarNet').setAttribute('aria-pressed',String(onlineAvatars));
      }
      if($('sizeLabel'))$('sizeLabel').hidden=!onlineAvatars;
      if(!onlineAvatars&&typeof noAvatar!=='undefined')noAvatar.clear();
    }
    if(v.avatar_size){
      avatarSize=Number(v.avatar_size)||100;
      if($('avatarSize'))$('avatarSize').value=String(avatarSize);
    }
  }catch(_){}
}
async function platformAdapt(){
  try{
    if(!rawApi().platform_info)return;
    const info=window._shijianPlat=await rawApi().platform_info();
    if(!info)return;
    if(typeof window._shijianFilterSettingTabs==='function'){
      window._shijianFilterSettingTabs(info.platform||'');
    }else{
      const plat=String(info.platform||'').toLowerCase();
      document.querySelectorAll('.settings-body[data-platform]').forEach(el=>{
        const only=(el.getAttribute('data-platform')||'').toLowerCase();
        el.hidden=Boolean(only&&plat&&only!==plat);
      });
    }
    if(info.app_dir){
      const sep=info.is_macos?'/':'\\';
      document.querySelectorAll('.appdir-path').forEach(el=>{
        const sub=el.getAttribute('data-sub')||'';
        el.textContent=sub?(info.app_dir+sep+sub):info.app_dir;
      });
    }
  }catch(_){}
}
window.addEventListener('pywebviewready',()=>{
  platformAdapt();
  adminPaint();
  viewPrefsPaint();
  document.addEventListener('click',e=>{
    if(e.target.closest?.('#navSettings'))setTimeout(adminPaint,80);
  },true);
});
const elevateBtn=$('elevate');
if(elevateBtn)elevateBtn.onclick=async()=>{
  try{
    const r=await rawApi().elevate();
    if(r&&r.already){toast('已经是管理员权限');return;}
    if(r&&r.ok){modal('正在重启','<p>已请求管理员权限。在系统提示里点「是」，拾笺会自动关闭并以管理员身份重新打开。</p>');return;}
    throw Error((r&&r.error)||'提权失败');
  }catch(e){error(e);}
};

/* ── macOS 应用内更新 ────────────────────────────── */
let _updateOffer=null;
const updateCheckBtn=$('updateCheckBtn');
const updateApplyBtn=$('updateApplyBtn');
if(updateCheckBtn){
  updateCheckBtn.onclick=async()=>{
    const stat=$('updateStat'), notes=$('updateNotes');
    _updateOffer=null;
    if(updateApplyBtn)updateApplyBtn.disabled=true;
    updateCheckBtn.disabled=true;
    if(stat)stat.textContent='正在检查最新版本…';
    if(notes){notes.hidden=true;notes.textContent='';}
    try{
      const r=await rawApi().update_check('');
      if(!r)throw Error('未返回检查结果');
      if(r.notes&&notes){notes.textContent=r.notes;notes.hidden=false;}
      if(!r.has_update){
        if(stat)stat.textContent='当前已是最新版本（'+r.current+' · '+r.arch+'）。';
        return;
      }
      if(r.incompatible_reason){
        if(stat)stat.textContent='发现新版本 '+r.latest+'，但无法自动安装：'+r.incompatible_reason;
        return;
      }
      if(!r.can_self_replace){
        if(stat)stat.textContent='发现新版本 '+r.latest+'（当前为源码运行模式，请前往 Release 页面手动更新）。';
        return;
      }
      _updateOffer={
        repo:r.repo||'',
        tag:r.latest||'',
        dmg_name:r.dmg_name||'',
        sha256:r.expected_sha256||'',
      };
      if(stat)stat.textContent='发现新版本 '+r.latest+'（当前 '+r.current+' · '+r.arch+' · '+r.dmg_name+'），SHA-256 已就绪。';
      if(updateApplyBtn)updateApplyBtn.disabled=false;
    }catch(e){
      if(stat)stat.textContent='检查更新失败：'+(e.message||e);
    }finally{
      updateCheckBtn.disabled=false;
    }
  };
}
if(updateApplyBtn){
  updateApplyBtn.onclick=async()=>{
    if(!_updateOffer)return;
    const stat=$('updateStat');
    updateApplyBtn.disabled=true;
    if(updateCheckBtn)updateCheckBtn.disabled=true;
    if(stat)stat.textContent='正在下载、校验 SHA-256 与代码签名…';
    try{
      const r=await rawApi().update_apply(
        _updateOffer.repo,
        _updateOffer.tag,
        _updateOffer.dmg_name,
        _updateOffer.sha256
      );
      if(stat)stat.textContent=(r&&r.message)||'更新准备完成。';
      if(r&&r.mode==='restarting'){
        modal('正在更新','<p>'+esc(r.message||'正在安装更新并重启…')+'</p>');
      }
    }catch(e){
      _updateOffer=null;
      if(stat)stat.textContent='更新已中止：'+(e.message||e);
      error(e);
    }finally{
      if(updateCheckBtn)updateCheckBtn.disabled=false;
    }
  };
}
