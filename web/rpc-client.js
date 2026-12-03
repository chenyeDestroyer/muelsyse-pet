/* Shared application transport. Business calls, events and file bytes use JSON-RPC. */
(() => {
  'use strict';
  let socket = null, opening = null, catalog = null, serial = 0, reconnect = null;
  const epoch = crypto.randomUUID(), pending = new Map(), subscriptions = new Set();
  const media = new WeakMap(), urls = new Set();
  const disconnected = () => Error('应用连接中断；已提交操作可能继续执行，请刷新状态核对。');

  function ready() {
    if (socket?.readyState === WebSocket.OPEN) return Promise.resolve();
    if (opening) return opening;
    opening = new Promise((resolve, reject) => {
      const current = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/rpc`);
      socket = current;
      const timer = setTimeout(() => current.close(), 10000);
      current.onopen = () => {
        clearTimeout(timer); opening = null; resolve();
        subscriptions.forEach(item => item.activate());
      };
      current.onmessage = event => {
        let packets; try { packets = JSON.parse(event.data); } catch { return; }
        for (const packet of (Array.isArray(packets) ? packets : [packets])) {
          if (Object.hasOwn(packet, 'id')) {
            const waiting = pending.get(packet.id); if (!waiting) continue;
            pending.delete(packet.id); clearTimeout(waiting.timer);
            if (packet.error) { const error = Error(packet.error.message); error.rpc = packet.error; waiting.reject(error); }
            else waiting.resolve(packet.result);
          } else if (packet.method === 'run.event') {
            subscriptions.forEach(item => item.receive(packet.params));
          }
        }
      };
      current.onerror = () => current.close();
      current.onclose = () => {
        clearTimeout(timer); opening = null; catalog = null;
        reject(disconnected());
        for (const waiting of pending.values()) { clearTimeout(waiting.timer); waiting.reject(disconnected()); }
        pending.clear();
        subscriptions.forEach(item => { item.active = false; item.onerror?.(new Event('disconnect')); });
        clearTimeout(reconnect);
        if (subscriptions.size) reconnect = setTimeout(() => ready().catch(() => {}), 1500);
      };
    });
    return opening;
  }

  async function call(method, params = {}) {
    await ready();
    if (pending.size >= 16) throw Error('正在处理较多请求，请稍后重试');
    const id = `${epoch}-${++serial}`;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { pending.delete(id); reject(Error('操作等待超时，请核对任务状态；应用未重复提交。')); }, 300000);
      pending.set(id, {resolve, reject, timer});
      try { socket.send(JSON.stringify({jsonrpc: '2.0', id, method, params})); }
      catch (error) { pending.delete(id); clearTimeout(timer); reject(error); }
    });
  }

  async function routeFor(url, verb) {
    if (url.origin !== location.origin) throw Error('业务请求仅允许当前应用服务');
    catalog ||= call('system.describe').then(value => value.routes).catch(error => { catalog = null; throw error; });
    for (const route of await catalog) {
      if (route.verb !== verb) continue;
      const names = [];
      const pattern = route.path.split('/').map(segment => {
        const match = segment.match(/^\{([^}:]+)(?::path)?\}$/);
        if (match) { names.push(match[1]); return '([^/]+)'; }
        return segment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      }).join('/');
      const match = url.pathname.match(new RegExp(`^${pattern}$`));
      if (match) return {method: route.method, path: Object.fromEntries(names.map((name, i) => [name, decodeURIComponent(match[i + 1])]))};
    }
    throw Error('当前应用未登记该接口：' + url.pathname);
  }

  async function request(path, options = {}) {
    const url = new URL(path, location.href), verb = (options.method || 'GET').toUpperCase();
    const route = await routeFor(url, verb);
    const params = {path: route.path, query: [...url.searchParams]};
    if (options.body !== undefined) params.body = typeof options.body === 'string' ? JSON.parse(options.body) : options.body;
    try {
      const result = await call(route.method, params);
      let body;
      if (result.blob) {
        const pieces = []; let offset = 0;
        try {
          while (offset < result.blob.size) {
            const part = await call('blob.read', {blob_id: result.blob.id, offset});
            if (part.offset !== offset || part.next <= offset || part.size !== result.blob.size) throw Error('文件分块顺序异常');
            pieces.push(Uint8Array.from(atob(part.base64), char => char.charCodeAt(0))); offset = part.next;
          }
          body = new Blob(pieces, {type: result.headers['content-type'] || 'application/octet-stream'});
        } finally { call('blob.release', {blob_id: result.blob.id}).catch(() => {}); }
      } else body = result.data === undefined ? null : JSON.stringify(result.data);
      return new Response(body, {status: result.status, headers: result.headers});
    } catch (error) {
      if (!error.rpc) throw error;
      return new Response(JSON.stringify(error.rpc.data?.body || {error: error.message}),
        {status: error.rpc.data?.status || 400, headers: {'Content-Type': 'application/json'}});
    }
  }

  class Events extends EventTarget {
    constructor(after = 0) { super(); this.cursor = after; this.closed = false; this.active = false; subscriptions.add(this); this.activate(); }
    async activate() {
      if (this.closed || this.active) return;
      this.active = true;
      try { await call('events.subscribe', {after: this.cursor}); if (!this.closed) this.onopen?.(new Event('open')); }
      catch { this.active = false; if (!this.closed) this.onerror?.(new Event('disconnect')); }
    }
    receive(value) {
      if (this.closed || (value.type !== 'reset' && value.id <= this.cursor)) return;
      this.cursor = value.id;
      const event = new MessageEvent(value.type, {data: JSON.stringify(value), lastEventId: String(value.id)});
      this.dispatchEvent(event);
      if (value.type === 'error') this.onerror?.(event);
    }
    close() { this.closed = true; subscriptions.delete(this); setTimeout(() => { if (!subscriptions.size && socket?.readyState === 1) call('events.unsubscribe').catch(() => {}); }, 0); }
  }

  function isBusiness(url) { return url.origin === location.origin && /^\/(api\/|character\/avatar|artifacts\/|download\/)/.test(url.pathname); }

  async function setSource(element, path) {
    const previous = media.get(element);
    if (previous?.url) { URL.revokeObjectURL(previous.url); urls.delete(previous.url); }
    const key = {}; media.set(element, key);
    if (!path || !isBusiness(new URL(path, location.href))) { element.src = path; return; }
    try {
      const response = await request(path); if (!response.ok) throw Error('图片读取失败');
      const blob = await response.blob(); if (media.get(element) !== key) return;
      const url = URL.createObjectURL(blob); key.url = url; urls.add(url); element.src = url;
    } catch { element.dispatchEvent(new Event('error')); }
  }

  async function openFile(path, filename = '', download = false) {
    const response = await request(path);
    if (!response.ok) throw Error((await response.json()).error || '读取交付物失败');
    const blob = await response.blob();
    // Display text safely in an application dialog. Binary files use the native save dialog.
    if (!download && !filename && /^(text\/|application\/json)/.test(blob.type)) {
      const dialog = document.createElement('dialog'), close = document.createElement('button'), pre = document.createElement('pre');
      close.textContent = '关闭'; close.onclick = () => dialog.close();
      const text = await blob.text();
      if (blob.type.startsWith('text/html')) {
        const documentView = new DOMParser().parseFromString(text, 'text/html');
        documentView.querySelectorAll('script,style').forEach(item => item.remove());
        pre.textContent = documentView.body.textContent;
      } else pre.textContent = text;
      dialog.className = 'rpc-file-preview';
      dialog.append(close, pre); dialog.addEventListener('close', () => dialog.remove()); document.body.append(dialog); dialog.showModal(); return;
    }
    const disposition = response.headers.get('content-disposition') || '';
    const named = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    const url = URL.createObjectURL(blob); urls.add(url);
    const a = document.createElement('a'); a.href = url;
    const plainName = disposition.match(/filename="([^"]+)"/i);
    a.download = filename || (named ? decodeURIComponent(named[1]) : plainName?.[1] || new URL(path, location.href).pathname.split('/').pop() || '交付文件');
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => { URL.revokeObjectURL(url); urls.delete(url); }, 120000);
  }

  document.addEventListener('click', event => {
    const a = event.target.closest?.('a[href]'); if (!a) return;
    const url = new URL(a.href, location.href); if (!isBusiness(url)) return;
    event.preventDefault(); event.stopImmediatePropagation();
    openFile(url.href, a.getAttribute('download') || '', a.hasAttribute('download') || /\/download(?:\/|$)/.test(url.pathname)).catch(error => alert(error.message));
  }, true);
  const hydrate = node => {
    if (node.nodeType !== 1) return;
    const elements = [...(node.matches('[data-rpc-src]') ? [node] : []), ...node.querySelectorAll('[data-rpc-src]')];
    for (const item of elements) { const path = item.dataset.rpcSrc; delete item.dataset.rpcSrc; setSource(item, path); }
  };
  document.addEventListener('DOMContentLoaded', () => {
    hydrate(document.documentElement);
    new MutationObserver(records => records.forEach(record => {
      record.addedNodes.forEach(hydrate);
      record.removedNodes.forEach(node => {
        if (node.nodeType !== 1 || node.isConnected) return;
        for (const element of [node, ...node.querySelectorAll('img')]) {
          const value = media.get(element);
          if (value?.url) { URL.revokeObjectURL(value.url); urls.delete(value.url); media.delete(element); }
        }
      });
    }))
      .observe(document.documentElement, {childList: true, subtree: true});
  });
  window.addEventListener('pagehide', () => { for (const url of urls) URL.revokeObjectURL(url); subscriptions.forEach(s => s.closed = true); subscriptions.clear(); clearTimeout(reconnect); socket?.close(); });
  window.PetRPC = {call, fetch: request, events: after => new Events(after), setSource, openFile};
})();
