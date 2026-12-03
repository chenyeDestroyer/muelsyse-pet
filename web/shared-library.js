'use strict';
(() => {
  const pending = new Set();
  const labels = {registered: '待解析入库', processing: '处理中', ready: '可检索', failed: '处理失败',
    interrupted: '上次处理中断', cancelled: '已停止', asset_only: '仅保存原图，未建立文本索引'};
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };

  window.renderSharedLibrary = (state, options) => {
    const {session, request, refresh, tell, showEditor} = options;
    // 回调冻结此时的会话，不能把A项目尚未完成的勾选误写到刚切换的B项目。
    const send = data => request('/api/harness/action', {...data, session_id: session});
    const books = state.shared_library || [];
    const count = books.filter(b => b.selected).length;
    document.getElementById('library-summary').textContent =
      `个人书架共 ${books.length} 份资料 · 当前项目已引用 ${count} 份。切换上方项目/会话可分别设置。`;
    const grid = document.getElementById('library-books');
    const cards = books.map(book => {
      const key = `${session}:${book.material_id}`;
      const card = node('article', undefined, 'card');
      card.dataset.materialId = book.material_id;
      card.append(node('strong', book.name), node('p',
        `${labels[book.status] || book.status} · ${book.format.toUpperCase()}\n${book.material_id}\n${book.reference_count} 个项目/独立会话引用`));
      const label = node('label', undefined, 'library-reference');
      const checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.checked = book.selected;
      checkbox.disabled = pending.has(key) || book.status === 'asset_only';
      checkbox.setAttribute('aria-label', `当前项目引用：${book.name}`);
      label.append(checkbox, document.createTextNode(' 当前项目引用此资料'));
      card.append(label);
      const operate = async data => {
        pending.add(key);
        checkbox.disabled = true;
        try {
          const result = await send(data);
          tell(data.action === 'library_prepare' ? '已开始后台处理，可以继续浏览；完成后自动更新状态。' : '已保存');
          return result;
        } catch (error) {
          checkbox.checked = book.selected;
          tell(error.message);
        } finally {
          pending.delete(key);
          await refresh();
        }
      };
      checkbox.onchange = () => operate({action: 'library_reference', id: book.material_id, selected: checkbox.checked});
      const controls = node('div', undefined, 'actions library-actions');
      const button = (text, callback) => {
        const el = node('button', text);
        el.type = 'button';
        el.disabled = pending.has(key);
        el.onclick = () => Promise.resolve(callback()).catch(e => tell(e.message));
        controls.append(el);
      };
      if (book.status === 'ready') button('查看正文', async () => {
        const result = await send({action: 'library_read', id: book.material_id});
        showEditor(book.name, result.content + (result.truncated ? '\n[预览有长度限制，完整正文请下载。]' : ''));
      });
      if (book.format === 'pdf' && book.status !== 'processing') {
        button(book.status === 'ready' ? '重试入库 / 补齐向量' : '解析并入库（使用模型）',
          () => operate({action: 'library_prepare', id: book.material_id}));
      }
      const download = (text, kind, name, filename) => {
        const a = node('a', text);
        a.href = `/api/harness/download?kind=${kind}&name=${encodeURIComponent(name)}&session=${encodeURIComponent(session)}`;
        a.download = filename;
        controls.append(a);
      };
      download('下载原件', 'library_asset', book.material_id, book.name);
      if (book.format === 'pdf' && book.status === 'ready') {
        download('Markdown', 'library_document', `${book.material_id}__document.md`, 'document.md');
        download('结构与来源 JSON', 'library_document', `${book.material_id}__document.json`, 'document.json');
        download('原页与完整资料包', 'library_document', `${book.material_id}__bundle.zip`, 'bundle.zip');
      }
      if (book.status !== 'processing') button('从共用库移除', () => {
        if (confirm('将取消所有项目对此资料的引用。原件和解析缓存保留，重新上传可恢复。继续？'))
          return operate({action: 'library_archive', id: book.material_id});
      });
      card.append(controls);
      const progress = book.progress || {};
      if (book.status === 'processing' && Object.keys(progress).length) {
        const phase = {knowledge_embedding: '生成向量', ai_chunking: '整理分块', page_transcription: '转写页面'};
        const total = progress.total ? ` ${progress.completed ?? progress.completed_pages ?? 0}/${progress.total}` : '';
        card.append(node('p', `${phase[progress.phase] || '解析与整理中'}${total}`, 'muted'));
      }
      if (book.error) card.append(node('p', book.error, 'library-error'));
      if (book.receipt?.vector_status === 'partial')
        card.append(node('p', '正文已入库，向量未全部生成；可重试补齐，当前可能使用关键词检索。', 'library-error'));
      if (book.receipt?.usage) {
        const usage = book.receipt.usage;
        card.append(node('p', `上次入库：${usage.calls} 次调用 · 已知 ${usage.total_tokens} tokens${usage.complete ? '' : '（统计不完整）'}`, 'muted'));
      }
      return card;
    });
    grid.replaceChildren(...(cards.length ? cards : [node('p', '书架还是空的。上传教材后，再勾选让当前项目引用。', 'muted')]));

    document.getElementById('library-upload').onchange = async event => {
      const input = event.target;
      const files = [...input.files].slice(0, 50);
      input.disabled = true;
      try {
        for (const file of files) {
          tell(`正在保存到个人共用库：${file.name}`);
          if (file.size > 16 * 1024 * 1024) throw Error(`${file.name} 超过16MB`);
          const bytes = new Uint8Array(await file.arrayBuffer());
          let binary = '';
          for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
          const result = await send({action: 'library_upload', name: file.name, content_base64: btoa(binary)});
          tell(`${file.name}：${result.duplicate ? '已复用已有资料' : '已保存'}。${result.status === 'registered' ? '请点击解析并入库。' : '请勾选需要引用的项目。'}${result.truncated ? ' 注意：文本提取有截断。' : ''}`);
        }
      } catch (error) { tell(error.message); }
      finally { input.value = ''; input.disabled = false; await refresh(); }
    };
  };
})();
