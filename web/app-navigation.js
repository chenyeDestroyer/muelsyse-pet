/* Keep the chat mounted; reuse the existing workbench and its business actions. */
(() => {
  'use strict';
  const app = document.getElementById('app');
  const rail = document.createElement('nav');
  rail.className = 'app-rail'; rail.setAttribute('aria-label', '应用功能');
  const paths = {
    chat: 'M4 4h16v12H9l-5 4z',
    knowledge: 'M4 5h6l2 2h8v13H4z',
    shared: 'M4 4h4v16H4z M10 4h4v16h-4z M16 5l3-1 3 15-3 1z',
    memory: 'M9 4h6v4h4v8h-4v4H9v-4H5V8h4z',
    learning: 'm3 7 9-4 9 4-9 4z M6 9v7q6 5 12 0V9',
    trace: 'M5 4h14v16H5z M8 8h8 M8 12h8 M8 16h5',
    settings: 'M4 7h16 M4 17h16 M9 4v6 M15 14v6',
  };
  const entries = [['chat','聊天'],['knowledge','资料'],['shared','共用库'],['memory','记忆'],['learning','学习'],['trace','运行'],['settings','设置']];
  let current = 'chat', frame = null, session = new URLSearchParams(location.search).get('session');
  const host = document.createElement('section');
  host.id = 'workbench-page'; host.hidden = true; host.setAttribute('aria-label','伙伴工作台');
  app.append(host);
  function synchronize() {
    if (!frame?.contentWindow?.WorkbenchHost) return;
    frame.contentWindow.WorkbenchHost.update({active: current !== 'chat', tab: current,
      session, theme: document.documentElement.dataset.theme});
  }
  function ensureFrame(tab, active) {
    if (frame) return frame;
    frame = document.createElement('iframe');
    frame.title = '伙伴工作台';
    const frameState = active ? {active: '1'} : {active: '0'};
    frame.src = '/harness.html?' + new URLSearchParams({
      embedded: '1', tab, ...frameState, ...(session ? {session} : {}),
    });
    frame.addEventListener('load', synchronize);
    host.append(frame);
    return frame;
  }
  function select(page) {
    if(page === 'settings') { document.getElementById('open-settings').click(); return; }
    if(page === current) return;
    current = page;
    const url = new URL(location.href);
    if(page==='chat') url.searchParams.delete('view'); else url.searchParams.set('view',page);
    history.replaceState(history.state,'',url.pathname+url.search+url.hash);
    app.classList.toggle('workbench-active',page !== 'chat');
    app.classList.remove('sidebar-open');
    document.getElementById('sidebar-scrim').hidden = true;
    host.hidden = page === 'chat';
    rail.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed',String(b.dataset.page===page)));
    if(page !== 'chat') ensureFrame(page, true);
    synchronize();
    window.dispatchEvent(new CustomEvent('pet-app-page-changed',{detail:{page}}));
  }
  for(const [id,label] of entries) {
    const b=document.createElement('button'); b.type='button'; b.dataset.page=id;
    b.title=label; b.setAttribute('aria-label',label); b.setAttribute('aria-pressed',String(id==='chat'));
    b.innerHTML=`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[id]}"/></svg><span>${label}</span>`;
    b.addEventListener('click',()=>select(id)); rail.append(b);
  }
  document.body.prepend(rail);
  document.addEventListener('click',event=>{
    const link=event.target.closest('a[href*="harness.html"]');
    if(!link) return;
    event.preventDefault(); select(new URL(link.href).searchParams.get('tab') || 'trace');
  });
  window.addEventListener('pet-session-selected',event=>{session=event.detail.sessionId;synchronize();});
  window.addEventListener('pet-app-navigation',event=>{
    if(entries.some(([id])=>id===event.detail?.page)) select(event.detail.page);
  });
  new MutationObserver(synchronize).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  // The iframe shares the same origin and communicates only with its own host.
  window.addEventListener('message',event=>{
    if(event.origin!==location.origin || event.source!==frame?.contentWindow) return;
    if(event.data?.type==='workbench-chat') select('chat');
    if(event.data?.type==='workbench-tab' && ['knowledge','shared','memory','learning','trace'].includes(event.data.tab)) select(event.data.tab);
  });
  const initial = new URLSearchParams(location.search).get('view');
  if(initial==='shared' || entries.some(([id])=>id===initial)) select(initial);
  const prewarm = () => ensureFrame('trace', false);
  if (!frame) {
    if ('requestIdleCallback' in window) window.requestIdleCallback(prewarm,{timeout:1200});
    else setTimeout(prewarm,300);
  }
})();
