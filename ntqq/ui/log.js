'use strict';
const LOG = (() => {
  const rows = [];
  const el = id => document.getElementById(id);
  const labels = {info:'信息', warn:'警告', error:'错误', debug:'调试'};
  let scheduled = false;

  function selected() {
    const level = el('logLevel').value;
    const term = el('logFind').value.trim().toLocaleLowerCase();
    return rows.filter(r => (!level || level === r.level) && (!term || r.text.toLocaleLowerCase().includes(term)));
  }

  function paint() {
    scheduled = false;
    const count = el('logCount');
    count.textContent = String(rows.length);
    const errors = rows.filter(r => r.level === 'error').length;
    const warnings = rows.filter(r => r.level === 'warn').length;
    count.classList.toggle('has-error', !!errors);
    count.classList.toggle('has-warn', !errors && !!warnings);
    const open = !el('logContent').hidden;
    el('logStat').textContent = rows.length ? '警告 '+warnings+' · 错误 '+errors : '暂无日志';
    if (!open) return;
    const visible = selected();
    const body = el('logBody');
    const atEnd = body.clientHeight + body.scrollTop >= body.scrollHeight - 8;
    const fragment = document.createDocumentFragment();
    for (const r of visible.slice(-600)) {
      const line = document.createElement('div');
      line.className = 'logrow '+r.level;
      for (const [cls,text] of [['lt',r.time],['lv',labels[r.level]],['lm',r.text]]) {
        const field = document.createElement('span');
        field.className = cls;
        field.textContent = text;
        line.append(field);
      }
      fragment.append(line);
    }
    body.replaceChildren(fragment);
    if (atEnd) body.scrollTop = body.scrollHeight;
    el('logStat').textContent = visible.length>600 ? '显示最近 600 / '+visible.length+' 条' : '匹配 '+visible.length+' 条';
    for (const id of ['logCopy','logExport']) el(id).disabled = visible.length === 0;
  }

  function push(level, value) {
    const time = new Date().toLocaleTimeString('zh-CN',{hour12:false});
    rows.push({time,level,text:String(value).slice(0,2000)});
    if (rows.length > 3000) rows.shift();
    if (!scheduled) {scheduled=true; requestAnimationFrame(paint);}
  }
  function text() {return selected().map(r=>r.time+' ['+labels[r.level]+'] '+r.text).join('\n');}
  el('logToggle').onclick = () => {
    const open = el('logContent').hidden;
    el('logContent').hidden = !open;
    el('logpanel').classList.toggle('collapsed', !open);
    el('logToggle').setAttribute('aria-expanded',String(open));
    paint();
  };
  el('logFind').oninput = paint;
  el('logLevel').onchange = paint;
  el('logClear').onclick = () => {rows.length=0; paint();};
  el('logCopy').onclick = async () => {
    const value=text();
    try {await navigator.clipboard.writeText(value);}
    catch {
      const field=document.createElement('textarea');
      field.value=value; document.body.append(field); field.select();
      const copied=document.execCommand('copy'); field.remove();
      if (!copied) {error('剪贴板不可用。'); return;}
    }
    toast('已复制筛选后的日志');
  };
  el('logExport').onclick = async () => {
    try {if(await rawApi().save_log(text())) toast('已保存日志');}
    catch(e) {error(e);}
  };
  paint();
  return {info:t=>push('info',t),warn:t=>push('warn',t),error:t=>push('error',t),debug:t=>push('debug',t)};
})();
