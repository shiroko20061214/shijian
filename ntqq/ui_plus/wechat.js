'use strict';

// Plus presentation state only. The desktop bridge and account actions live in ui/wechat.js.
const wxPlus = (() => {
  let detecting = false;
  let opening = false;
  let loaded = false;
  let openedDb = '';
  let syncGen = 0;
  let request = 0;
  let delay;
  let total = 0;
  let next = null;
  let history = [null];
  const refreshButtons = [$('wxRefresh'), $('wxRecheck')];

  function showPicker(show) {
    const picking = show || !loaded;
    $('wxPicker').hidden = !picking;
    $('wxWorkspace').hidden = picking;
    $('wxSwitch').hidden = picking;
    $('wxRecheck').hidden = !picking;
    $('wxResume').hidden = !picking || !loaded;
  }

  function updateButtons() {
    refreshButtons.forEach(b => { b.disabled = detecting || opening; });
    $('wxOpen').disabled = detecting || opening || !wxS.db;
    $('wxAccounts').querySelectorAll('button').forEach(b => { b.disabled = detecting || opening; });
  }

  function beginDetect() {
    if (detecting || opening) return false;
    detecting = true;
    updateButtons();
    wxHint('正在检测本机账号…');
    return true;
  }
  function endDetect() {
    detecting = false;
    updateButtons();
  }

  function accounts(list) {
    const box = $('wxAccounts');
    $('wxCount').textContent = num(list.length);
    $('wxCount').hidden = false;
    if (!list.some(a => a.db_dir === wxS.db)) wxS.db = '';
    if (list.length === 1) wxS.db = list[0].db_dir;
    if (!list.length) {
      box.innerHTML = '<div class="source-empty">' + icon('double-chat')
        + '<div><strong>没有找到微信账号</strong><p>请确认已在这台电脑登录微信 4.x，然后重新检测。</p></div></div>';
      wxHint('');
      return;
    }
    box.innerHTML = list.map(a =>
      '<button class="wxacct" aria-pressed="false"><span class="fileicon">' + icon('person') + '</span>'
      + '<span class="wx-account-info"><strong>' + esc(a.account) + '</strong>'
      + '<small title="' + esc(a.db_dir) + '">' + esc(a.db_dir) + '</small></span>'
      + '<i class="radio">' + icon('tick') + '</i></button>').join('');
    const buttons = Array.from(box.children);
    function choose(path) {
      wxS.db = path;
      buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(list[i].db_dir === path)));
      wxHint(path ? '已选账号，读取后可在本机检索会话。' : '请选择要查看的账号。');
      updateButtons();
    }
    buttons.forEach((b, i) => { b.onclick = () => choose(list[i].db_dir); });
    choose(wxS.db);
  }

  function reading(active) {
    opening = active;
    if (active) {
      clearTimeout(delay);
      ++request;
      ++syncGen;
      showPicker(true);
      $('wxOpen').textContent = '正在读取…';
    } else {
      $('wxOpen').innerHTML = '读取微信' + icon('arrow-right');
    }
    updateButtons();
  }

  function opened(data) {
    loaded = true;
    openedDb = (data && data.db_dir) || wxS.db || '';
    ++syncGen;
    wxS.conv = wxS.chats[0]?.conv || '';
    wxS.items = [];
    $('wxFind').value = $('wxQ').value = '';
    $('wxHint').textContent = '已读取 ' + num(data.messages) + ' 条消息，' + num(wxS.chats.length) + ' 个会话。';
    showPicker(false);
    if (!$('wechat').hidden || (!$('home').hidden && !$('wxSource').hidden)) nav('wechat');
    drawChats();
    $('wxChats').scrollTop = 0;
    return loadPage();
  }

  function drawChats() {
    const key = folded($('wxFind').value.trim());
    const list = wxS.chats.filter(c => !key || folded(c.title).includes(key) || folded(c.conv).includes(key));
    $('wxChatCount').textContent = num(list.length) + ' 个';
    $('wxChats').innerHTML = list.map(c => {
      const name = c.title || c.conv;
      return '<button class="wxchat" aria-pressed="' + (c.conv === wxS.conv) + '" title="' + esc(name) + '">'
        + '<span class="avatar' + plusUI.tone(c.peer || c.conv) + '">' + icon(c.kind === 'group' ? 'people' : 'person') + '</span>'
        + '<span><strong>' + esc(name) + '</strong><small>' + esc(kindName[c.kind] || '会话')
        + ' · ' + num(c.count) + ' 条</small></span></button>';
    }).join('') || '<p class="muted p-2">' + (key ? '没有匹配的会话' : '暂无会话') + '</p>';
    const rows = Array.from($('wxChats').querySelectorAll('button'));
    rows.forEach((button, i) => {
      button.onclick = () => {
        wxS.conv = list[i].conv;
        rows.forEach(b => b.setAttribute('aria-pressed', String(button === b)));
        loadPage();
      };
    });
  }

  function drawMessages(q) {
    const rows = [];
    let day;
    for (const item of wxS.items) {
      const [date, time] = (item.time_iso || '时间未记录').split(' ');
      if (date !== day) {
        rows.push('<div class="datehead">' + esc(date) + '</div>');
        day = date;
      }
      const sender = item.nickname || item.sender_uin || item.sender_uid || '对方';
      const text = String(item.text ?? '');
      const body = q ? text.split(q).map(esc).join('<mark>' + esc(q) + '</mark>') : esc(text);
      rows.push('<article class="wxmsg"><span class="avatar' + plusUI.tone(item.sender_uin || sender) + '">' + esc(Array.from(String(sender))[0]) + '</span>'
        + '<div class="mcontent"><div class="mmeta"><strong>' + esc(sender) + '</strong>'
        + '<time>' + esc(time || '') + '</time></div><div class="bodytext">' + body + '</div></div></article>');
    }
    $('wxStream').innerHTML = rows.join('') || '<div class="empty"><span class="svgicon">'
      + icon(q ? 'search' : 'journal-text') + '</span><h2>' + (q ? '没有匹配的消息' : '没有消息记录') + '</h2></div>';
    $('wxStream').scrollTop = 0;
  }

  // Only the first page has a total. Keep it across cursor changes and discard late search results.
  async function loadPage(pages = [null]) {
    clearTimeout(delay);
    const ticket = ++request;
    const conv = wxS.conv;
    const q = $('wxQ').value.trim();
    $('wxPrev').disabled = $('wxNext').disabled = true;
    $('wxExport').disabled = $('wxExportTxt').disabled = !conv;
    $('wxTitle').textContent = wxS.chats.find(c => c.conv === conv)?.title || conv || '暂无会话';
    $('wxOrigin').textContent = conv;
    $('wxOrigin').title = conv;
    $('wxResults').textContent = '正在加载…';
    const stream = $('wxStream');
    stream.replaceChildren();
    try {
      const r = conv ? await api().wx_messages(conv, q, pages.at(-1)) : {items: [], total: 0};
      if (ticket !== request) return;
      history = pages;
      next = r.next;
      total = r.total ?? total;
      wxS.items = r.items || [];
      drawMessages(q);
      $('wxResults').textContent = num(total) + ' 条结果 · 第 ' + num(history.length) + ' 页';
      $('wxPrev').disabled = history.length === 1;
      $('wxNext').disabled = !next;
    } catch (e) {
      if (ticket !== request) return;
      $('wxResults').textContent = '加载未完成';
      stream.innerHTML = '<p class="query-problem">' + esc(e.message || e)
        + '</p><button class="textbtn" id="wxRetry">重试</button>';
      bind('wxRetry', () => loadPage(pages));
    }
  }

  $('wxWorkspace').querySelector('.pager').insertAdjacentHTML('beforeend',
    '<div><button id="wxPrev" class="iconbtn" title="上一页" aria-label="上一页">' + icon('arrow-left') + '</button>'
    + '<button id="wxNext" class="iconbtn" title="下一页" aria-label="下一页">' + icon('arrow-right') + '</button></div>');
  $('wxFind').type = $('wxQ').type = 'search';
  $('wxFind').placeholder = '会话名或微信号';
  $('wxFind').setAttribute('aria-label', '查找微信会话');
  $('wxQ').placeholder = '搜索消息正文';
  $('wxQ').setAttribute('aria-label', '搜索微信消息');
  $('wxQ').insertAdjacentHTML('afterend', '<kbd>Ctrl F</kbd>');
  $('wxResults').setAttribute('aria-live', 'polite');
  $('wxStream').setAttribute('aria-label', '微信聊天记录');
  $('wxFind').oninput = drawChats;
  $('wxQ').oninput = () => {
    clearTimeout(delay);
    ++request;
    $('wxPrev').disabled = $('wxNext').disabled = true;
    delay = setTimeout(loadPage, 250);
  };
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' && !$('modal').open && !$('wechat').hidden && !$('wxWorkspace').hidden) {
      e.preventDefault();
      $('wxQ').focus();
      $('wxQ').select();
    }
  });
  let syncing = false;
  setInterval(async () => {
    if (!loaded || !openedDb || opening || syncing || $('wechat').hidden || $('wxWorkspace').hidden) return;
    if (!window.pywebview?.api?.wx_sync) return;
    const myGen = syncGen;
    const myDb = openedDb;
    syncing = true;
    try {
      const r = await window.pywebview.api.wx_sync(myDb, false);
      if (myGen !== syncGen || myDb !== openedDb || opening) return;
      if (r && r.updated && r.added > 0) {
        const latestChats = await window.pywebview.api.wx_chats();
        if (myGen !== syncGen || myDb !== openedDb || opening) return;
        wxS.chats = latestChats;
        drawChats();
        if (history.length === 1 && !$('wxQ').value.trim()) {
          await loadPage();
        }
      }
    } catch (_) {
    } finally {
      syncing = false;
    }
  }, 5000);
  async function refresh(expectedDb) {
    if (!loaded || opening) return;
    if (expectedDb && openedDb && expectedDb !== openedDb) return;
    drawChats();
    if (history.length === 1 && !$('wxQ').value.trim()) {
      await loadPage();
    }
  }
  bind('wxPrev', () => { if (history.length > 1) return loadPage(history.slice(0, -1)); });
  bind('wxNext', () => { if (next) return loadPage([...history, next]); });
  refreshButtons.forEach(b => bind(b.id, wxDetect));
  bind('wxSwitch', () => { showPicker(true); return wxDetect(); });
  bind('wxResume', () => showPicker(false));
  return {beginDetect, endDetect, accounts, reading, opened, showPicker, refresh};
})();
