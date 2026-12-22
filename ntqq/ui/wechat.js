'use strict';
/* 微信 4.x 页面 */
const wxS = {db: '', conv: '', chats: [], items: []};

function wxHint(text) {
  if (plusEdition && !$('wxWorkspace').hidden && !$('wechat').hidden) {
    toast(text);
    return;
  }
  const el = $('wxHint');
  if (el) el.textContent = text || '';
}

function wxPaintAccounts(data) {
  const box = $('wxAccounts');
  if (!box) return;
  const accounts = (data && data.accounts) || [];
  if (!accounts.length) {
    box.innerHTML = '<p class="muted">没有找到微信 4.x 数据目录。请确认微信已登录。</p>';
    return;
  }
  box.innerHTML = accounts.map(a =>
    '<button class="soft wxacct" data-dir="' + esc(a.db_dir) + '">'
    + '<strong>' + esc(a.account) + '</strong><small>db_storage</small></button>').join('');
  box.querySelectorAll('.wxacct').forEach(b => {
    b.onclick = () => {
      box.querySelectorAll('.wxacct').forEach(x => x.classList.remove('on'));
      b.classList.add('on');
      wxS.db = b.dataset.dir;
      wxHint('已选择账号，点“读取微信”开始。');
    };
  });
  if (accounts.length === 1) {
    const only = box.querySelector('.wxacct');
    if (only) { only.classList.add('on'); wxS.db = accounts[0].db_dir; }
  }
}

async function wxDetect() {
  if (plusEdition && !wxPlus.beginDetect()) return;
  try {
    const d = await api().wx_detect();
    if (plusEdition) return wxPlus.accounts(d.accounts || []);
    wxPaintAccounts(d);
    wxHint((d.accounts || []).length ? '检测到微信 4.x，可直接读取。' : '没有检测到微信数据目录。');
  } catch (e) {
    if (plusEdition) wxPlus.accounts([]);
    wxHint('检测失败：' + (e && e.message ? e.message : e));
  } finally {
    if (plusEdition) wxPlus.endDetect();
  }
}

async function wxAutoResume() {
  if (!window.pywebview?.api?.wx_resume) return false;
  try {
    const r = await rawApi().wx_resume('', false);
    if (!r || !r.resumed) return false;
    const chats = await rawApi().wx_chats();
    wxS.db = r.db_dir || wxS.db || '';
    wxS.chats = chats || [];
    if (plusEdition) {
      await wxPlus.opened(r);
    } else {
      wxHint('已自动恢复 ' + num(r.messages) + ' 条消息，' + num(wxS.chats.length) + ' 个会话。');
      $('wxWorkspace').hidden = false;
      wxPaintChats();
      if (wxS.chats.length) { wxS.conv = wxS.chats[0].conv; wxPaintChats(); wxLoadMessages(); }
    }
    // 后台异步增量同步 WAL 新消息，不阻塞界面秒开
    if (r.db_dir && window.pywebview?.api?.wx_sync) {
      window.pywebview.api.wx_sync(r.db_dir, false).then(async sr => {
        if (sr && sr.updated && sr.added > 0 && wxS.db === r.db_dir) {
          wxS.chats = await rawApi().wx_chats();
          if (plusEdition) {
            await wxPlus.refresh(r.db_dir);
          } else {
            wxPaintChats();
          }
          toast('微信已自动同步 ' + num(sr.added) + ' 条新消息');
        }
      }).catch(() => {});
    }
    return true;
  } catch (_) {
    return false;
  }
}

async function wxOpen() {
  if (!wxS.db) { wxHint('先选一个账号。'); return; }
  const btn = $('wxOpen');
  btn.disabled = true;
  if (plusEdition) wxPlus.reading(true);
  wxHint('正在扫描密钥、解密并建索引（约 3~10 秒）…');
  try {
    const r = await api().wx_open(wxS.db);
    const chats = await api().wx_chats();
    wxS.chats = chats;
    if (plusEdition) return wxPlus.opened(r);
    wxHint('已读取 ' + num(r.messages) + ' 条消息，' + num(chats.length) + ' 个会话。');
    $('wxWorkspace').hidden = false;
    wxPaintChats();
    if (wxS.chats.length) { wxS.conv = wxS.chats[0].conv; wxPaintChats(); wxLoadMessages(); }
  } catch (e) {
    wxHint('读取失败：' + (e && e.message ? e.message : e));
  } finally {
    btn.disabled = false;
    if (plusEdition) wxPlus.reading(false);
  }
}

function wxPaintChats() {
  const q = (($('wxFind') && $('wxFind').value) || '').trim().toLowerCase();
  const list = wxS.chats.filter(c => !q ||
    String(c.title || '').toLowerCase().includes(q) ||
    String(c.conv || '').toLowerCase().includes(q));
  $('wxChatCount').textContent = list.length + ' 个';
  $('wxChats').innerHTML = list.map(c =>
    '<button class="chatrow' + (c.conv === wxS.conv ? ' on' : '') + '" data-conv="' + esc(c.conv) + '">'
    + '<span class="chatname">' + esc(c.title || c.conv) + '</span>'
    + '<small>' + num(c.count) + '</small></button>').join('')
    || '<p class="muted" style="padding:12px">没有会话</p>';
  $('wxChats').querySelectorAll('.chatrow').forEach(b => {
    b.onclick = () => { wxS.conv = b.dataset.conv; wxPaintChats(); wxLoadMessages(); };
  });
}

async function wxLoadMessages() {
  if (!wxS.conv) return;
  const q = ($('wxQ').value || '').trim();
  let r = await api().wx_messages(wxS.conv, q, null);
  const all = (r && r.items) ? r.items.slice() : [];
  let cursor = r && r.next;
  for (let i = 0; cursor && i < 12; i++) {
    r = await api().wx_messages(wxS.conv, q, cursor);
    if (!r || !r.items || !r.items.length) break;
    all.push(...r.items);
    cursor = r.next;
  }
  wxS.items = all;
  $('wxTitle').textContent = (wxS.chats.find(c => c.conv === wxS.conv) || {}).title || wxS.conv;
  $('wxOrigin').textContent = wxS.conv;
  $('wxResults').textContent = '共 ' + num((r && r.total) || 0) + ' 条';
  $('wxStream').innerHTML = wxS.items.map(m =>
    '<article class="wxmsg"><div class="wxmeta">' + esc(m.nickname || m.sender_uin || '对方')
    + ' · ' + esc(m.time_iso || '') + '</div><div class="wxbubble">' + esc(m.text) + '</div></article>').join('')
    || '<p class="muted" style="padding:16px">没有消息</p>';
}

async function wxExport() {
  if (!wxS.conv) { wxHint('先选一个会话。'); return; }
  try {
    const r = await api().wx_export(wxS.conv, 'jsonl');
    if (r) wxHint('已导出 ' + num(r.count) + ' 条到 ' + r.out);
  } catch (e) {
    wxHint('导出失败：' + (e && e.message ? e.message : e));
  }
}

async function wxExportTxt() {
  if (!wxS.conv) { wxHint('先选一个会话。'); return; }
  try {
    const r = await api().wx_export(wxS.conv, 'txt');
    if (r) wxHint('已导出 TXT：' + num(r.count) + ' 条到 ' + r.out);
  } catch (e) {
    wxHint('导出失败：' + (e && e.message ? e.message : e));
  }
}

if ($('navWechat')) {
  bind('wxOpen', wxOpen);
  bind('wxExport', wxExport);
  bind('wxExportTxt', wxExportTxt);
  if (!plusEdition) $('wxFind').oninput = wxPaintChats;
  if (!plusEdition) $('wxQ').oninput = (() => {
    let t = 0;
    return () => { clearTimeout(t); t = setTimeout(wxLoadMessages, 300); };
  })();
}
