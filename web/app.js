/* 本地网页只负责显示和交互；模型调用、会话持久化及工具权限由 Python 服务负责。 */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const icons = {
    plus: '<path d="M9 3v12M3 9h12"/>', search: '<circle cx="7.5" cy="7.5" r="4.5"/><path d="m11 11 4 4"/>',
    settings: '<path d="m7 2 .6-1h2.8l.6 1 1.6.7 1.2-.2 1.4 2.4-.6 1.1v1.8l.6 1.1-1.4 2.4-1.2-.2-1.6.7-.6 1H7l-.6-1-1.6-.7-1.2.2-1.4-2.4.6-1.1V6.8l-.6-1.1 1.4-2.4 1.2.2Z" transform="translate(0 1)"/><circle cx="8.4" cy="8.8" r="2.3"/>',
    memory: '<path d="M4 2.5h9a1 1 0 0 1 1 1v12H5a2 2 0 0 1-2-2V3.5a1 1 0 0 1 1-1Zm-1 11a2 2 0 0 1 2-2h9M6 5.5h5M6 8h3"/>',
    panel: '<rect x="2" y="3" width="14" height="12" rx="1.5"/><path d="M7 3v12M4.5 6v6"/>',
    workflow: '<rect x="2" y="2" width="4" height="4" rx=".7"/><rect x="12" y="12" width="4" height="4" rx=".7"/><path d="M6 4h6a2 2 0 0 1 2 2v6M4 6v6a2 2 0 0 0 2 2h6"/>',
    chevron: '<path d="m5 7 4 4 4-4"/>', arrow: '<path d="M3 9h11M10 5l4 4-4 4"/>',
    down: '<path d="M9 3v12m-5-5 5 5 5-5"/>', up: '<path d="M9 15V3m-5 5 5-5 5 5"/>',
    close: '<path d="m4 4 10 10M14 4 4 14"/>', check: '<path d="m3 9 4 4 8-8"/>',
    chat: '<path d="M3 3h12v9H8l-4 3v-3H3Z"/>', edit: '<path d="m11 3 4 4M3 15l1-4 9-9 3 3-9 9Z"/>',
    copy: '<rect x="6" y="6" width="9" height="10" rx="1"/><path d="M12 6V2H2v10h4"/>',
    appearance: '<circle cx="9" cy="9" r="6.5"/><path d="M9 2.5v13M9 2.5A6.5 6.5 0 0 1 9 15.5"/>',
    character: '<circle cx="9" cy="6" r="3"/><path d="M3.5 15v-1a5.5 5.5 0 0 1 11 0v1"/>',
    model: '<path d="m9 1.5 6.5 3.7v7.6L9 16.5l-6.5-3.7V5.2Zm-6.5 4L9 9l6.5-3.5M9 9v7"/>',
    storage: '<ellipse cx="9" cy="4" rx="6" ry="2.3"/><path d="M3 4v10c0 1.3 2.7 2.3 6 2.3s6-1 6-2.3V4M3 9c0 1.3 2.7 2.3 6 2.3s6-1 6-2.3"/>',
    pet: '<path d="M4 5 2 2v9a7 7 0 0 0 14 0V2l-3 3M6 9v1M12 9v1m-5 3 2 1 2-1"/>',
    info: '<circle cx="9" cy="9" r="7"/><path d="M9 8v5M9 5v.1"/>',
    expand: '<path d="M3 7V3h4M11 3h4v4M15 11v4h-4M7 15H3v-4"/>',
    upload: '<path d="M9 12V2m-4 4 4-4 4 4M3 11v4h12v-4"/>', alert: '<path d="m9 2 7 13H2Zm0 5v3m0 2v.2"/>'
  };
  function icon(name) { return `<svg viewBox="0 0 18 18" aria-hidden="true">${icons[name] || icons.settings}</svg>`; }
  function hydrateIcons(root = document) { root.querySelectorAll("[data-icon]").forEach((node) => { node.innerHTML = icon(node.dataset.icon); }); }
  hydrateIcons();

  const state = { projects: [], sessions: [], activeId: null, messages: [], settings: null, busy: false, busySession: null, runId: null, activeRun: null, jobs: [], inputs: [], inputsRevision: 0, trace: [], taskText: "", cursor: 0, eventSource: null, connected: false };
  let stopping = false, taskMode = null, syncingJobs = false;
  const taskRecovery = new window.TaskRecoveryDock($("task-recovery-dock"), $("task-recovery-toggle"), $("task-recovery"));

  function renderTaskRecovery() {
    const panel = $("task-recovery");
    panel.replaceChildren();
    const candidates = state.jobs.filter(job => !['superseded', 'running'].includes(job.status));
    const pending = candidates.filter(job => !['completed', 'abandoned'].includes(job.status));
    const rows = pending.length ? pending : candidates.slice(0, 1);
    const inputs = (state.inputs || []).filter(item => !['running', 'done', 'cancelled'].includes(item.state));
    taskRecovery.update({available: Boolean(rows.length || inputs.length || taskMode), count: rows.length + inputs.length,
      sessionId: state.activeId, mode: taskMode ? `${taskMode.action}:${taskMode.job_id || ''}` : ''});
    if (inputs.length) {
      const heading = document.createElement('p'); heading.textContent = `待处理输入 · ${inputs.length} 项`;
      panel.append(heading);
      if (inputs.some(item => item.state === 'held') || (!state.busy && inputs.some(item => ['pending','queued','steer'].includes(item.state)))) {
        const resume = document.createElement('button'); resume.type = 'button'; resume.textContent = '继续队列';
        resume.disabled = state.busy || sideState.busy || submitting || !state.connected;
        resume.addEventListener('click', () => operateInputs('resume')); panel.append(resume);
      }
      const labels = {pending:'等待判断用途', queued:'等待执行', steer:'等待调整当前任务', held:'等待继续', dispatching:'准备开始', blocked:'暂未执行'};
      inputs.forEach(item => {
        const row = document.createElement('div'); row.className = 'task-recovery-row';
        const text = document.createElement('span');
        const reason = item.error ? (item.error === 'routing_failed' ? '暂时无法判断用途，输入已保留' : item.error === 'process_restarted' ? '服务重启后保留' : item.error === 'user_stopped' ? '停止后保留' : '请核对后继续') : '';
        text.textContent = `${labels[item.state] || '待处理'} · ${item.message || ''}${reason ? ' · ' + reason : ''}`;
        row.append(text);
        if (['pending', 'queued', 'held', 'blocked'].includes(item.state)) {
          const cancel = document.createElement('button'); cancel.type = 'button'; cancel.textContent = '取消待办';
          cancel.disabled = submitting || !state.connected;
          cancel.addEventListener('click', () => operateInputs('cancel', item.input_id)); row.append(cancel);
        }
        panel.append(row);
      });
    }
    if (taskMode) {
      const hint = document.createElement('p');
      hint.textContent = taskMode.action === 'choose' ? '请选择关联任务，或作为新任务发送。也可取消选择，直接用自然语言说明。' : taskMode.action === 'restart' ? '修改后重新执行：请在输入框填写完整的新要求。旧任务已提交的成果会保留。' : taskMode.action === 'new' ? '本次作为新任务发送，原中断任务保留。' : '关联此任务：可直接补充新要求，由主 Agent 核对进度后处理。';
      const cancel = document.createElement('button'); cancel.type = 'button'; cancel.textContent = '取消选择';
      cancel.addEventListener('click', () => { taskMode = null; renderTaskRecovery(); });
      panel.append(hint, cancel);
      if (taskMode.action === 'choose') {
        pending.forEach(job => {
          const revise = document.createElement('button'); revise.type = 'button';
          revise.textContent = `修改此任务后重跑：${job.original_text.slice(0, 30)}`;
          revise.addEventListener('click', () => {
            taskMode = {action:'restart',job_id:job.job_id,expected_revision:job.revision};
            renderTaskRecovery(); $("message-input").focus(); updateBusy();
          });
          panel.append(revise);
        });
        const fresh = document.createElement('button'); fresh.type = 'button'; fresh.textContent = '作为新任务发送';
        fresh.addEventListener('click', () => { taskMode = {action:'new'}; sendMessage(); }); panel.append(fresh);
      }
      return;
    }
    rows.forEach(job => {
      const row = document.createElement('div'); row.className = 'task-recovery-row';
      const text = document.createElement('span');
      const labels = {interrupted:'执行中断', cancelled:'已停止', incomplete:'尚未完成', failed:'执行失败', ready:'待执行', completed:'已完成', abandoned:'用户已放弃'};
      const known = job.attempts.reduce((sum, attempt) => sum + (attempt.usage?.total_tokens || 0), 0);
      const unknown = job.attempts.some(attempt => !attempt.usage || !attempt.usage.complete);
      text.textContent = `${labels[job.status] || job.status} · ${job.original_text.slice(0, 90)} · 累计已知 ${known.toLocaleString('zh-CN')} tokens${unknown ? '（含未知用量）' : ''}`;
      const actions = document.createElement('span'); actions.className = 'task-recovery-actions';
      const choose = action => {
        taskMode = {action, job_id: job.job_id, expected_revision: job.revision};
        $("message-input").value = action === 'resume' ? '继续原任务' : job.original_text;
        resizeInput(); renderTaskRecovery(); $("message-input").focus(); updateBusy();
        if (action === 'resume') sendMessage();
      };
      if (!['completed', 'abandoned'].includes(job.status)) {
        const resume = document.createElement('button'); resume.type = 'button'; resume.textContent = '继续原任务';
        resume.disabled = state.busy || sideState.busy || submitting || !state.connected;
        resume.addEventListener('click', () => choose('resume')); actions.append(resume);
      }
      const restart = document.createElement('button'); restart.type = 'button'; restart.textContent = '修改后重跑';
      restart.disabled = state.busy || sideState.busy || submitting || !state.connected;
      restart.addEventListener('click', () => choose('restart')); actions.append(restart);
      const fresh = document.createElement('button'); fresh.type = 'button'; fresh.textContent = '另开任务';
      fresh.disabled = state.busy || sideState.busy || submitting || !state.connected;
      fresh.addEventListener('click', () => { taskMode = {action:'new'}; renderTaskRecovery(); }); actions.append(fresh);
      row.append(text, actions); panel.append(row);
    });
  }

  function acceptInputs(inputs) {
    const rows = new Map((inputs || []).map(item => [item.input_id, item]));
    const next = [...rows.values()];
    if (JSON.stringify(next) === JSON.stringify(state.inputs || [])) return false;
    state.inputs = next; state.inputsRevision = (state.inputsRevision || 0) + 1; return true;
  }
  async function refreshInputs(id = state.activeId) {
    if (!id) return;
    const revision = state.inputsRevision || 0;
    const payload = await api(`/api/chat/inputs?session_id=${encodeURIComponent(id)}`);
    if (id !== state.activeId || revision !== (state.inputsRevision || 0)) return;
    acceptInputs(payload.inputs); updateBusy();
  }
  async function operateInputs(action, inputId) {
    const id = state.activeId;
    if (!id || submitting || !state.connected) return;
    submitting = true; updateBusy();
    try {
      await api(`/api/chat/inputs/${action}`, {method:'POST',body:{session_id:id,...(inputId ? {input_id:inputId} : {})}});
      await refreshInputs(id);
    } catch (error) { toast(error.message, true); }
    finally { submitting = false; updateBusy(); }
  }

  async function stopGeneration() {
    if (stopping || !state.runId || state.busySession !== state.activeId) return;
    const runId = state.runId, sessionId = state.activeId;
    stopping = true; updateBusy();
    try {
      await api('/api/chat/stop', {method:'POST', body:{session_id:sessionId, run_id:runId}});
    } catch (error) {
      stopping = false; toast(error.message, true);
      refreshSession(sessionId).catch(() => {});
    } finally { updateBusy(); }
  }
  const sideState = { sideId: null, quotes: [], messages: [], selectedIds: new Set(), busy: false, busyParentId: null, activeRun: null, open: false, status: "追问会留在右栏" };
  let studyChoice = null, studyChoiceToken = 0, studyChoiceSignature = "";
  let selectionCandidate = null, sideSubmitting = false, sideRenderPending = false;
  const messageNodes = new Map();
  let settingsDraft = null, settingsTab = "appearance", originalTheme = "rhine", renameId = null;
  const petAssets = new window.PetAssets({ api, toast, icon, draft: () => settingsDraft, render: () => companionSettings.refreshAssets(), refreshActions: () => companionSettings.refreshAssets() });
  const voiceSettings = new window.PetVoiceSettings({ api, toast, icon });
  const voiceAssets = new window.PetVoiceAssets({ api, toast, draft: () => settingsDraft });
  const companionSettings = new window.CompanionSettings({ api, toast, icon, draft: () => settingsDraft, petAssets, voiceAssets, characterField, importPersona, expandPersona: () => { $("persona-editor").value = settingsDraft.character.persona || ""; updatePersonaCount(); $("persona-dialog").showModal(); } });
  let renderTimer = null, pendingRender = new Set(), loadingSession = 0, switchingSession = null, creatingSession = false, saving = false, submitting = false, localSequence = 0, settingsSaved = false;
  let initialSessionLinkPending = true, catalogRevision = 0;
  const sessionSidebar = new window.SessionSidebar({ icon, mutate: mutateCatalog, createSession, toast,
    chooseDirectory: () => api("/api/project-folder-picker", { method: "POST", body: {} }) });
  let showArchived = false, syncingHistory = false;
  let selectedImage = null, selectedImageURL = null;
  let selectedTextFiles = [];
  const MAX_TEXT_FILES = 6, MAX_TEXT_BYTES = 16 * 1024 * 1024;
  const TEXT_EXTENSIONS = new Set(["txt", "md", "py", "json", "csv", "js", "ts", "html", "css", "yaml", "yml", "log", "pdf", "docx", "xlsx", "pptx", "xml", "tex", "sql", "ipynb"]);
  const viewport = $("chat-viewport");
  const learningRoute = new window.LearningRoutePanel({
    root: $("learning-route-panel"),
    submit: (message, id) => submitPlanOperation(message, id),
    isBusy: () => state.busy || sideState.busy || submitting || !state.connected,
    onOpen: () => { setSideOpen(false); $("open-learning-route").setAttribute("aria-expanded", "true"); },
    onClose: () => $("open-learning-route").setAttribute("aria-expanded", "false"),
    toast
  });
  $("open-learning-route").addEventListener("click", () => preserveMainReading(() => learningRoute.toggle()));

  const escapeHTML = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // Markdown 中的 HTML 和链接都来自不可信文本，先禁用 HTML，再做白名单清理。
  function safeURL(value) {
    const cleaned = String(value || "").trim();
    if (!cleaned || /[\u0000-\u001f\u007f]/.test(cleaned)) return null;
    try {
      const parsed = new URL(cleaned, location.origin);
      if (["http:", "https:", "mailto:"].includes(parsed.protocol)) return parsed.href;
      return null;
    } catch { return null; }
  }
  // ---------- 数学公式 ----------
  // 顺序很重要：先把公式摘出来换成占位符，再走 marked 和标签白名单清洗，
  // 最后在清洗之后把 SVG 插回 DOM。这样 MathJax 生成的节点完全不经过清洗器，
  // 不需要为它放宽白名单，也不需要放宽 CSP。
  const MATH_L = "\uE000", MATH_R = "\uE001";      // 占位符
  const CODE_L = "\uE002", CODE_R = "\uE003";      // 代码区段占位符
  const SPLIT_MATH = new RegExp(`(${MATH_L}\\d+${MATH_R})`, "g");
  const WHOLE_MATH = new RegExp(`^${MATH_L}(\\d+)${MATH_R}$`);

  function formulaCode(text, language) {
    const lang = String(language || "").trim().toLowerCase();
    const explicit = /^(math|latex|tex)$/.test(lang);
    if (!explicit && !/^(text|plaintext)?$/.test(lang)) return null;
    let tex = text.trim();
    if (!tex) return null;
    // 只兼容纯公式；不把普通文本、程序或带解释的代码块猜成数学。
    if (!explicit) {
      if (!/[=<>≤≥]/.test(tex) || !/[α-ωΣ∑₀-₉]|\\(?:frac|sum|sqrt|mu|theta|epsilon)\b/.test(tex)) return null;
      const atoms = tex.replace(/\\[a-zA-Z]+/g, "");
      if (/[a-zA-Z]{2,}|[^\s\da-zA-Zα-ωΣ∑₀-₉{}()[\]_+\-−=<>≤≥^.,·×÷/…\\]/.test(atoms)) return null;
    }
    const symbols = { μ: "mu", ε: "epsilon", θ: "theta", α: "alpha", β: "beta", γ: "gamma", σ: "sigma", π: "pi", Σ: "sum", "∑": "sum", "·": "cdot", "×": "times", "÷": "div", "…": "cdots", "≤": "le", "≥": "ge" };
    tex = tex.replace(/^[ \t]*\$\$([\s\S]*)\$\$[ \t]*$/, "$1")
      .replace(/^\\\[([\s\S]*)\\\]$/, "$1")
      .replace(/[μεθαβγσπΣ∑·×÷…≤≥]/g, (symbol) => `\\${symbols[symbol]} `)
      .replace(/−/g, "-")
      .replace(/[₀-₉]+/g, (digits) => `_{${[...digits].map((d) => d.charCodeAt(0) - 0x2080).join("")}}`);
    return tex;
  }

  function extractMath(text) {
    // 代码里的 $ 不是公式，先整段挖走再摘公式，最后原样放回。
    const code = [];
    let body = String(text || "").replace(/```[\s\S]*?```|`[^`\n]*`/g, (m) => {
      code.push(m); return `${CODE_L}${code.length - 1}${CODE_R}`;
    });
    const list = [];
    const take = (tex, display, raw) => {
      list.push({ tex: tex.trim(), display, raw });
      return `${MATH_L}${list.length - 1}${MATH_R}`;
    };
    // 行间公式要先于行内处理，否则 $$ 会被拆成两个 $.
    body = body.replace(/\$\$([\s\S]+?)\$\$/g, (_, t) => take(t, true, `$$${t}$$`));
    body = body.replace(/\\\[([\s\S]+?)\\\]/g, (_, t) => take(t, true, `\\[${t}\\]`));
    body = body.replace(/\\\(([\s\S]+?)\\\)/g, (_, t) => take(t, false, `\\(${t}\\)`));
    body = body.replace(/\$([^$\n]+?)\$/g, (whole, t) => {
      if (/^\s|\s$/.test(t)) return whole;                 // "$ x$" 之类不当作公式
      if (/^[\d.,\s]+$/.test(t.trim())) return whole;     // "$5"、"$1,200" 是金额
      return take(t, false, whole);
    });
    body = body.replace(new RegExp(`${CODE_L}(\\d+)${CODE_R}`, "g"),
      (_, i) => code[Number(i)]);
    return { body, list };
  }

  function mathReady() {
    return !!(window.MathJax && typeof window.MathJax.tex2svg === "function");
  }

  function mathNode(item) {
    try {
      const rendered = window.MathJax.tex2svg(item.tex, { display: item.display });
      const svg = rendered.querySelector("svg");
      if (!svg) return null;
      // MathJax 把尺寸写在 width/height 属性上（单位 ex），那是表现属性，不受 CSP 影响，必须保留，
      // 删掉会让 SVG 退回 100% 宽而撑满整行。
      // 需要去掉的是 style 属性：CSP 的 style-src 是 'self'，内联 style 会被浏览器丢弃。
      svg.removeAttribute("style");
      svg.setAttribute("focusable", "false");
      svg.classList.add(item.display ? "math-svg-block" : "math-svg-inline");
      // 不删 mjx-assistive-mml：那是 MathJax 配 aria-hidden 用的读屏文本，删了公式对读屏用户就是空白。
      const holder = document.createElement("span");
      holder.className = item.display ? "math-block" : "math-inline";
      holder.append(rendered);
      return holder;
    } catch { return null; }
  }

  function injectMath(root, list) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const targets = [];
    let text;
    while ((text = walker.nextNode())) if (text.nodeValue.includes(MATH_L)) targets.push(text);
    for (const node of targets) {
      const fragment = document.createDocumentFragment();
      for (const part of node.nodeValue.split(SPLIT_MATH)) {
        const hit = part.match(WHOLE_MATH);
        if (!hit) { if (part) fragment.append(document.createTextNode(part)); continue; }
        const item = list[Number(hit[1])];
        // MathJax 还没启动好或渲染失败时退回原文，不会留下空白或占位符。
        const built = item && mathReady() ? mathNode(item) : null;
        fragment.append(built || document.createTextNode(item ? item.raw : part));
      }
      node.replaceWith(fragment);
    }
  }

  // 降级路径用：把占位符换回原始写法，避免私用区字符漏到界面上。
  function restoreMath(body, list) {
    return body.replace(new RegExp(`${MATH_L}(\\d+)${MATH_R}`, "g"),
      (whole, index) => (list[Number(index)] ? list[Number(index)].raw : whole));
  }

  function markdown(text) {
    const extracted = extractMath(text);
    const body = extracted.body;
    const plain = () => `<p>${escapeHTML(restoreMath(body, extracted.list)).replace(/\n/g, "<br>")}</p>`;
    if (!window.marked) return plain();
    const renderer = new window.marked.Renderer();
    const renderCode = renderer.code.bind(renderer);
    renderer.code = (code, language, escaped) => {
      const tex = formulaCode(code, language);
      if (tex === null) return renderCode(code, language, escaped);
      extracted.list.push({ tex, display: true, raw: code });
      return `<p>${MATH_L}${extracted.list.length - 1}${MATH_R}</p>\n`;
    };
    renderer.html = (html) => escapeHTML(html);
    renderer.link = (href, title, label) => {
      const url = safeURL(href);
      return url ? `<a href="${escapeHTML(url)}" target="_blank" rel="noopener noreferrer"${title ? ` title="${escapeHTML(title)}"` : ""}>${label}</a>` : label;
    };
    // 图片改为明确的链接，聊天渲染不会自动向外部图片服务器发出请求。
    renderer.image = (href, title, alt) => {
      const url = safeURL(href);
      const label = escapeHTML(alt || "查看图片");
      return url ? `<span class="markdown-image">图片：<a href="${escapeHTML(url)}" target="_blank" rel="noopener noreferrer">${label}</a></span>` : label;
    };
    let parsed;
    try { parsed = window.marked.parse(String(body || ""), { renderer, gfm: true, breaks: true }); }
    catch { return plain(); }
    const template = document.createElement("template");
    template.innerHTML = parsed;
    const allowed = new Set(["P", "BR", "H1", "H2", "H3", "H4", "H5", "H6", "STRONG", "EM", "DEL", "UL", "OL", "LI", "BLOCKQUOTE", "HR", "PRE", "CODE", "TABLE", "THEAD", "TBODY", "TR", "TH", "TD", "A", "SPAN", "INPUT"]);
    for (const node of [...template.content.querySelectorAll("*")]) {
      if (!allowed.has(node.tagName)) { node.replaceWith(document.createTextNode(node.textContent || "")); continue; }
      const attrs = [...node.attributes];
      attrs.forEach((attr) => {
        const keep = (node.tagName === "A" && ["href", "title", "target", "rel"].includes(attr.name)) ||
          (node.tagName === "CODE" && attr.name === "class" && /^language-[\w-]+$/.test(attr.value)) ||
          (["TH", "TD"].includes(node.tagName) && attr.name === "align" && /^(left|right|center)$/.test(attr.value)) ||
          (node.tagName === "OL" && attr.name === "start" && /^\d+$/.test(attr.value)) ||
          (node.tagName === "SPAN" && attr.name === "class" && attr.value === "markdown-image") ||
          (node.tagName === "INPUT" && ["type", "checked", "disabled"].includes(attr.name));
        if (!keep) node.removeAttribute(attr.name);
      });
      if (node.tagName === "A") {
        const url = safeURL(node.getAttribute("href"));
        if (!url) node.removeAttribute("href");
        else { node.setAttribute("href", url); node.setAttribute("target", "_blank"); node.setAttribute("rel", "noopener noreferrer"); }
      }
      if (node.tagName === "INPUT") { node.type = "checkbox"; node.disabled = true; }
    }
    template.content.querySelectorAll("pre").forEach((pre) => {
      const language = pre.querySelector("code")?.className.replace(/^language-/, "") || "TEXT";
      pre.dataset.language = language.toUpperCase();
      const button = document.createElement("button"); button.className = "code-copy"; button.type = "button"; button.textContent = "复制"; button.dataset.copyCode = "true"; pre.append(button);
    });
    template.content.querySelectorAll("table").forEach((table) => { const wrap = document.createElement("div"); wrap.className = "table-scroll"; table.replaceWith(wrap); wrap.append(table); });
    const container = document.createElement("div"); container.append(template.content);
    // 放在清洗之后插入：MathJax 的 SVG 不经过上面的标签白名单。
    if (extracted.list.length) injectMath(container, extracted.list);
    return container.innerHTML;
  }
  function toast(message, error = false, duration = 4600) {
    const node = document.createElement("div"); node.className = `toast${error ? " error" : ""}`; node.innerHTML = icon(error ? "alert" : "check");
    const content = document.createElement("span"); content.textContent = message; node.append(content); $("toast-region").append(node);
    setTimeout(() => { node.classList.add("leaving"); setTimeout(() => node.remove(), 260); }, duration);
  }
  async function api(path, options = {}) {
    const mutation = options.method && options.method !== "GET";
    const response = await window.PetRPC.fetch(path, { ...options, credentials: "same-origin", headers: { ...(mutation ? { "Content-Type": "application/json", "X-Pet-Request": "1" } : {}), ...options.headers }, body: options.body === undefined ? undefined : JSON.stringify(options.body) });
    let data = {};
    try { data = await response.json(); } catch { /* 非 JSON 错误响应也给出可读提示。 */ }
    if (!response.ok) throw new Error(data.error || data.message || `请求失败（${response.status}）`);
    return data;
  }
  function displayTime(value, full = false) {
    const date = new Date(value || Date.now());
    if (Number.isNaN(date.getTime())) return "";
    return full ? date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }) : date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  }
  function isUser(message) { return ["user", "human", "你"].includes(message.role); }
  function isSystem(message) { return ["system", "系统"].includes(message.role); }
  function normalMessage(message, index) {
    let text = message.text ?? message.content ?? "";
    if (isUser(message)) {
      try {
        if (text.startsWith('/plan-answer ')) { const value = JSON.parse(text.slice(13)).value; if (typeof value === 'string') text = value; }
        else if (text.startsWith('/plan-edit ')) text = '调整阶段：' + JSON.parse(text.slice(11)).stage.title;
        else if (text.startsWith('/plan-action ')) {
          const operation = JSON.parse(text.slice(13)).operation;
          text = ({confirm: '确认这份学习计划', start: '开始当前阶段', next: '我已完成当前阶段'})[operation] || text;
        }
        else if (text.startsWith('/plan-dialogue')) text = '一起制定学习计划：' + text.slice(15);
        else if (text.startsWith('/plan-revise ')) text = '希望调整计划：' + text.slice(13);
        else if (text === '/plan-build') text = '根据已有回答，先生成草案';
      } catch (_) { /* 不完整操作仍保留原文；始终以纯文本显示用户消息。 */ }
    }
    return { ...message, text, key: message.key || `message-${message.position ?? index}`, created_at: message.created_at || new Date().toISOString() };
  }
  function nearBottom() { return viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 130; }
  function scrollBottom(force = false) { if (force || nearBottom()) viewport.scrollTop = viewport.scrollHeight; updateScrollButton(); }
  function updateScrollButton() { $("scroll-latest").hidden = nearBottom() || state.messages.length === 0; }
  function applyTheme(theme) { document.documentElement.dataset.theme = theme === "codex" ? "codex" : "rhine"; }
  function characterName() { return (state.settings?.running_character || state.settings?.character)?.name || "缪尔赛思"; }
  function avatarMarkup(name = characterName()) {
    const profile = state.settings?.running_character || state.settings?.character;
    return profile?.avatar ? `<img data-rpc-src="/character/avatar?v=${encodeURIComponent(profile.avatar)}" alt="">` : escapeHTML(name.slice(0, 1) || "缪");
  }
  function renderCharacter() {
    const name = characterName(); $("character-name").textContent = name; $("sidebar-avatar").innerHTML = avatarMarkup(name);
    $("message-input").placeholder = `和${name}说说话…`; document.title = `${name} · 会话`;
    $("welcome-greeting").textContent = (state.settings?.running_character || state.settings?.character)?.greeting || "一段想法，一个问题，或是今天发生的小事。";
  }
  function setConnection(connected) {
    state.connected = connected; const node = $("connection-state"); node.className = `connection-state ${connected ? "connected" : "disconnected"}`;
    node.querySelector("span").textContent = connected ? "本地连接" : "重新连接中"; $("companion-status").textContent = connected ? (state.busy ? "正在思考" : "在这里陪你") : "连接中";
  }
  let savingExecutor = false;
  function executorFor(id) {
    return state.sessions.find(s => s.session_id === id)?.executor || 'multi';
  }
  function renderExecutor() {
    for (const button of $("executor-switch").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.executor === executorFor(state.activeId)));
      button.disabled = savingExecutor || submitting || !state.connected || !state.activeId;
      button.title = "下一条使用" + button.textContent;
    }
  }
  $("executor-switch").addEventListener("click", async event => {
    const mode = event.target.closest("button")?.dataset.executor, id = state.activeId;
    if (!id || !mode || savingExecutor || mode === executorFor(id)) return;
    savingExecutor = true; updateBusy();
    try {
      const result = await api("/api/chat/executor", {method:"POST", body:{session_id:id, executor:mode}});
      const session = state.sessions.find(s => s.session_id === id);
      if (session) session.executor = result.executor;
      if (state.activeId === id) toast("下一条使用" + (mode === "single" ? "单 Agent" : "多 Agent"));
    } catch (error) { toast(error.message, true); }
    finally { savingExecutor = false; updateBusy(); }
  });
  function updateBusy() {
    renderExecutor();
    learningRoute.setBusy(state.busy || sideState.busy || submitting || !state.connected);
    $("study-choice-options").querySelectorAll("button").forEach((button) => {
      button.disabled = state.busy || sideState.busy || submitting || !state.connected;
    });
    $("send-button").disabled = sideState.busy || savingExecutor || submitting || syncingJobs || (state.busy && !!(selectedImage || selectedTextFiles.length)) || (!$("message-input").value.trim() && !selectedImage && !selectedTextFiles.length) || !state.connected;
    const canStop = state.busy && state.busySession === state.activeId;
    $("send-button").hidden = false;
    $("chat-form").classList.toggle('has-stop', canStop);
    $("stop-button").hidden = !canStop;
    $("stop-button").disabled = stopping || !state.runId || !state.connected;
    $("stop-button").setAttribute('aria-label', stopping ? '正在停止' : '停止生成');
    $("attach-image").disabled = state.busy || sideState.busy || submitting || !state.connected;
    $("remove-image").disabled = state.busy || submitting;
    if (state.busy || submitting) closeAttachmentMenu();
    $("composer-status").textContent = state.busy ? (selectedImage || selectedTextFiles.length ? "正在执行；带附件的草稿请在本轮结束后发送。" : "可继续输入，助手会判断是调整当前任务还是稍后处理。") : (state.inputs || []).some(item => item.state === 'held') ? '有保留的待办，可在任务记录中继续队列或取消。' : "想法，从这里开始。";
    const pendingInputs = (state.inputs || []).filter(item => !['running', 'done', 'cancelled'].includes(item.state)).length;
    if (taskMode?.action === 'resume') $("composer-status").textContent = '继续当前任务 · 沿用创建任务时的架构';
    else if (state.busy && state.activeRun?.executor && state.activeRun.executor !== executorFor(state.activeId))
      $("composer-status").textContent = '当前任务继续运行 · 下一条使用' + (executorFor(state.activeId) === 'single' ? '单 Agent' : '多 Agent');
    if (pendingInputs) $("composer-status").textContent += ` · 待处理 ${pendingInputs} 条`;
    if (state.connected) $("companion-status").textContent = state.busy ? "正在思考" : "在这里陪你";
    $("side-send").disabled = sideState.busy || state.busy || sideSubmitting || !sideState.quotes.length || !state.connected || !$("side-input").value.trim();
    $("side-quotes").querySelectorAll(".side-quote-remove").forEach((button) => { button.disabled = sideState.busy || state.busy || !state.connected; });
    if (stopping && state.busy) $("composer-status").textContent = '正在停止，等待执行退出并保存回执…';
    else if (syncingJobs) $("composer-status").textContent = '正在同步任务状态…';
    renderTaskRecovery();
  }
  function renderSessions() {
    renderExecutor();
    sessionSidebar.render({ projects: state.projects, sessions: state.sessions, activeId: state.activeId, archived: showArchived, busy: state.busy || sideState.busy });
  }
  function catalogGuard() { return { cursor: state.cursor, loading: loadingSession, revision: catalogRevision }; }
  function catalogGuardCurrent(guard) { return guard.cursor === state.cursor && guard.loading === loadingSession && guard.revision === catalogRevision; }
  function acceptCatalog(payload) {
    const changed = (Array.isArray(payload.projects) && JSON.stringify(payload.projects) !== JSON.stringify(state.projects)) ||
      (Array.isArray(payload.sessions) && JSON.stringify(payload.sessions) !== JSON.stringify(state.sessions));
    if (!changed) return;
    if (Array.isArray(payload.projects)) state.projects = payload.projects;
    if (Array.isArray(payload.sessions)) state.sessions = payload.sessions;
    catalogRevision += 1;
    // HTTP 的 event_cursor 不能推进 SSE 游标，否则会漏掉还在途中的流式消息。
    renderSessions();
  }
  async function refreshCatalog() {
    const guard = catalogGuard();
    const payload = await api("/api/catalog");
    if (catalogGuardCurrent(guard)) acceptCatalog(payload);
  }
  async function mutateCatalog(path, options) {
    const guard = catalogGuard();
    const payload = await api(path, options);
    if (catalogGuardCurrent(guard)) acceptCatalog(payload);
    else await refreshCatalog();
    return payload;
  }
  function appendMessageFiles(body, message) {
    if (!message.attachments?.length) return;
    const list = document.createElement("div"); list.className = "message-files";
    message.attachments.forEach((file) => {
      const chip = document.createElement("span"); chip.className = "text-file-chip";
      chip.textContent = `TXT  ${file.name}`; chip.title = `${file.name} · ${Math.ceil(file.size / 1024)} KB`;
      list.append(chip);
    });
    body.prepend(list);
  }
  const expandedAnswerTraces = new Set(); // 按运行编号记住展开状态，避免回答刷新时突然折叠。
  function renderAnswerTrace(node, message) { // 传入回答节点和消息；把该轮记录放在回答正文下面。
    if (isUser(message)) return; // 用户问题不需要重复显示回答的执行过程。
    const records = message.execution_trace || []; // 后端提供明确绑定的历史轨迹，实时消息由事件追加。
    const key = message.run_id || records[0]?.run_id || message.key; // 不用回答文本当作身份。
    let details = node.querySelector('.answer-trace'); // 更新现有折叠块，保留节点和焦点。
    if (!details) {
      details = document.createElement('details'); details.className = 'answer-trace';
      const summary = document.createElement('summary'); summary.textContent = '查看执行过程';
      const body = document.createElement('div'); body.className = 'answer-trace-body';
      details.append(summary, body); node.append(details);
      details.addEventListener('toggle', () => { const id = details.dataset.traceKey; if (details.open) expandedAnswerTraces.add(id); else expandedAnswerTraces.delete(id); });
    }
    details.dataset.traceKey = key; details.open = expandedAnswerTraces.has(key); // 完成后消息 key 改变也可通过 run_id 保持展开。
    const steps = TraceView.translate(records);
    details.querySelector('summary').textContent = `中文执行过程${message.streaming ? ' · 执行中' : ''}${steps.length ? `（${steps.length} 步）` : ''}`;
    const body = details.querySelector('.answer-trace-body'); // 保留原始日志展开状态。
    if (!records.length) {
      body.textContent = message.streaming ? '正在准备，执行步骤会显示在这里。' : '这条回答暂无可用的执行记录（旧记录未关联或已超过保留期限）。';
      return;
    }
    TraceView.render(body, records, {streaming:!!message.streaming, key});
  }
  function createMessageNode(message) {
    const node = document.createElement("article"); node.id = `turn-${message.key}`; node.dataset.messageKey = message.key;
    const user = isUser(message); const system = isSystem(message);
    node.className = `message ${user ? "user-message" : "assistant-message"}${message.streaming ? " streaming" : ""}${message.error ? " error" : ""}`;
    const header = document.createElement("div"); header.className = "message-header";
    if (!user && !system) { const avatar = document.createElement("span"); avatar.className = "avatar"; avatar.innerHTML = avatarMarkup(); header.append(avatar); }
    const name = document.createElement("span"); name.className = "message-name"; name.textContent = user ? "你" : system ? "提示" : characterName(); header.append(name);
    const time = document.createElement("time"); time.className = "message-time"; time.dateTime = message.created_at; time.textContent = displayTime(message.created_at); time.title = displayTime(message.created_at, true); header.append(time);
    const body = document.createElement("div"); body.className = user ? "message-body" : "message-body markdown";
    if (user) {
      body.textContent = message.text;
      appendMessageFiles(body, message);
      if (message.image_ref || message.preview_url) {
        const picture = document.createElement("img"); picture.className = "message-picture";
        picture.alt = "用户发送的图片";
        window.PetRPC.setSource(picture, message.image_ref ? `/api/images/${encodeURIComponent(state.activeId)}/${encodeURIComponent(message.image_ref)}` : message.preview_url);
        body.prepend(picture);
      }
    } else body.innerHTML = markdown(message.text);
    node.append(header, body);
    renderDelivery(node, message);
    if (!user) { const actions = document.createElement("div"); actions.className = "message-actions"; const copy = document.createElement("button"); copy.type = "button"; copy.dataset.copyMessage = message.key; copy.setAttribute("aria-label", "复制回复"); copy.title = "复制回复"; copy.innerHTML = icon("copy"); actions.append(copy); node.append(actions); }
    renderAnswerTrace(node, message); // 每条回答自带可发现的入口，不再依赖顶部面板。
    messageNodes.set(message.key, node); return node;
  }
  function renderDelivery(node, message) {
    const old = node.querySelector('.delivery-footer');
    const opened = old?.querySelector('details')?.open;
    old?.remove();
    if (isUser(message) || isSystem(message) || (!message.usage && !message.stages?.length)) return;
    const footer = document.createElement('div'); footer.className = 'delivery-footer';
    const stages = (message.stages || []).filter(item => item.status === 'delivered' || item.status === 'interrupted');
    if (stages.length) {
      const line = document.createElement('div'); line.className = 'delivery-stages';
      line.textContent = stages.map(item => `${item.status === 'delivered' ? '✓ 已交付' : '⚠ 中断'} · ${item.title}`).join('  /  ');
      footer.append(line);
    }
    const u = message.usage;
    if (u) {
      const details = document.createElement('details'); details.open = !!opened;
      const summary = document.createElement('summary');
      const number = value => Number(value || 0).toLocaleString('zh-CN');
      const incomplete = u.complete === false || u.missing_calls > 0;
      const duration = Number.isFinite(u.elapsed_ms) ? ` · ${(u.elapsed_ms / 1000).toFixed(2)} 秒` : '';
      const notice = u.missing_calls ? `（${u.missing_calls} 次用量未知，当前为已知合计）` : (incomplete ? '（采集记录不完整，当前为已知合计）' : '');
      summary.textContent = `${message.streaming ? '用量统计中' : '本轮用量'}：${number(u.total_tokens)} tokens · 输入 ${number(u.input_tokens)} · 输出 ${number(u.output_tokens)} · ${u.calls} 次调用${duration}${notice}`;
      details.append(summary);
      const list = document.createElement('ul');
      const labels = {supervisor:'主 Agent', research:'资料 Agent', learning:'学习 Agent', practice:'练习 Agent', memory:'记忆提取', memory_consolidation:'L2 场景整理', continuation:'续聊意图理解', formula_vision:'公式视觉识别', pdf_page_transcription:'PDF整页转写', other:'其他模型调用'};
      (u.details || []).forEach(call => {
        const li = document.createElement('li');
        const usage = call.usage;
        const valid = call.usage_complete ?? (usage && ['input_tokens', 'output_tokens', 'total_tokens'].every(key => Number.isInteger(usage[key]) && usage[key] >= 0) && usage.total_tokens === usage.input_tokens + usage.output_tokens);
        const status = {running:'调用中', failed:'调用失败', cancelled:'已取消', interrupted:'已中断'}[call.status];
        li.textContent = `${labels[call.label] || call.label}：${valid ? `${number(usage.total_tokens)} tokens（输入 ${number(usage.input_tokens)} / 输出 ${number(usage.output_tokens)}）` : '用量未知'}${status ? ` · ${status}` : ''}`;
        const cache = usage?.input_token_details?.cache_read, reasoning = usage?.output_token_details?.reasoning;
        if (cache != null) li.textContent += ` · 缓存命中 ${number(cache)}`;
        if (reasoning != null) li.textContent += ` · 推理 ${number(reasoning)}（已包含在输出中）`;
        list.append(li);
      });
      details.append(list); footer.append(details);
    }
    node.append(footer);
  }
  function renderMessages(preserveScroll = false) {
    const oldTop = viewport.scrollTop; const follow = nearBottom();
    messageNodes.clear(); const list = $("messages"); list.replaceChildren();
    state.messages.forEach((message) => list.append(createMessageNode(message)));
    $("welcome").hidden = state.messages.length > 0; list.hidden = state.messages.length === 0; renderQuestionRail();
    if (preserveScroll && !follow) viewport.scrollTop = oldTop; else scrollBottom(true);
  }
  function renderQuestionRail() {
    const rail = $("question-rail"); rail.replaceChildren();
    state.messages.filter(isUser).forEach((message) => {
      const button = document.createElement("button"); button.type = "button"; button.className = "question-timestamp"; button.dataset.jump = message.key; button.textContent = displayTime(message.created_at); button.setAttribute("aria-label", `跳转到 ${displayTime(message.created_at)} 的提问：${message.text.slice(0, 60)}`);
      const preview = document.createElement("span"); preview.className = "question-preview"; const date = document.createElement("small"); date.textContent = displayTime(message.created_at, true); const text = document.createElement("span"); text.textContent = message.text.slice(0, 220) + (message.text.length > 220 ? "…" : ""); preview.append(date, text); button.append(preview); rail.append(button);
      const positionPreview = () => { const rect = button.getBoundingClientRect(); preview.style.left = `${Math.max(12, Math.min(rect.right + 13, window.innerWidth - 257))}px`; preview.style.top = `${Math.max(12, Math.min(rect.top - 9, window.innerHeight - preview.getBoundingClientRect().height - 12))}px`; };
      button.addEventListener("mouseenter", positionPreview); button.addEventListener("mousemove", positionPreview); button.addEventListener("focus", positionPreview);
    });
    rail.scrollTop = rail.scrollHeight;
  }
  function updateMessage(message) {
    const follow = nearBottom(); let node = messageNodes.get(message.key);
    if (!node) { node = createMessageNode(message); $("messages").append(node); $("welcome").hidden = true; $("messages").hidden = false; renderQuestionRail(); }
    else { node.classList.toggle("streaming", !!message.streaming); node.classList.toggle("error", !!message.error); const body = node.querySelector(".message-body"); if (isUser(message)) { body.textContent = message.text; appendMessageFiles(body, message); if (message.image_ref || message.preview_url) { const picture = document.createElement("img"); picture.className = "message-picture"; picture.alt = "用户发送的图片"; window.PetRPC.setSource(picture, message.image_ref ? `/api/images/${encodeURIComponent(state.activeId)}/${encodeURIComponent(message.image_ref)}` : message.preview_url); body.prepend(picture); } } else body.innerHTML = markdown(message.text); }
    renderDelivery(node, message);
    renderAnswerTrace(node, message); // 流式正文变化时保留该回答自己的轨迹。
    if (follow) scrollBottom(true); updateScrollButton();
  }
  // 每 60ms 合并 token 刷新，避免频繁解析 Markdown 影响输入与滚动。
  function queueMessageRender(message) {
    pendingRender.add(message.key); if (renderTimer) return;
    renderTimer = setTimeout(() => { renderTimer = null; const keys = [...pendingRender]; pendingRender.clear(); keys.forEach((key) => { const item = state.messages.find((m) => m.key === key); if (item) updateMessage(item); }); }, 60);
  }
  function flushMessageRender(message) { pendingRender.delete(message.key); updateMessage(message); }
  function liveMessage(runId = state.runId) {
    let message = state.messages.find((item) => item.streaming && (!runId || !item.run_id || item.run_id === runId));
    if (!message) { message = normalMessage({ role: "assistant", text: "", key: `live-${runId || ++localSequence}`, run_id: runId, streaming: true }, state.messages.length); state.messages.push(message); updateMessage(message); }
    else if (runId) message.run_id = runId;
    return message;
  }
  const taskLabels = { chat: "交流", study: "知识讲解", practice: "练习题", save_note: "保存笔记", manage_notes: "整理笔记", manage_learning: "更新学习记录", vision: "识图" };
  const statusLabels = { pending: "等待执行", planned: "等待执行", running: "执行中", complete: "已完成", completed: "已完成", success: "已完成", failed: "未完成", error: "出错", waiting: "等待补充", needs_clarification: "等待补充" };
  function taskRecords() {
    const tasks = new Map(); let note = "";
    state.trace.forEach((record) => {
      if (record.event === "plan") { (record.tasks || []).forEach((task, index) => tasks.set(task.task_id || `task-${task.index ?? index}`, { ...task, status: task.status || "pending" })); }
      if (record.task_id || record.index !== undefined) {
        const id = record.task_id || `task-${record.index}`; const old = tasks.get(id) || {};
        const merged = { ...old, ...record, task_id: id };
        if (record.event === "start") { merged.status = "running"; merged.started = record.at || record.timestamp; }
        else if (record.event === "complete") { merged.status = ["failed", "error", "waiting"].includes(record.status) ? record.status : "complete"; merged.ended = record.at || record.timestamp; }
        else if (record.event === "error") { merged.status = "failed"; merged.ended = record.at || record.timestamp; }
        else if (record.event === "clarification") { merged.status = "waiting"; merged.ended = record.at || record.timestamp; }
        else if (record.event === "search") { merged.status = old.status || "running"; merged.searches = [...(old.searches || []), record]; }
        else if (record.event === "note_loop") { // 子工具的完成/失败不直接改变主任务状态。
          merged.status = old.status || "running"; // 主任务状态仍由 complete/error/clarification 决定。
          merged.noteOperations = [...(old.noteOperations || []), record]; // 按顺序保存，也支持重新打开会话后恢复。
        }
        tasks.set(id, merged);
      } else if (["error", "clarification"].includes(record.event)) note = record.message || record.output_preview || record.instruction || "等待补充信息";
    });
    return { tasks: [...tasks.values()], note };
  }
  function renderTrace() {
    const { tasks, note } = taskRecords(); const relevantBusy = state.busy && state.busySession === state.activeId;
    if (state.trace.some(record => ['model_started', 'task_started', 'tool_started', 'request_finished'].includes(record.event))) {
      const rows = TraceView.translate(state.trace);
      $('execution-panel').hidden = false;
      $('execution-title').textContent = relevantBusy ? '正在处理' : '中文执行过程';
      $('execution-current').textContent = rows.at(-1)?.text || (relevantBusy ? '正在准备…' : '已结束');
      $('execution-count').textContent = `${rows.length} 步`;
      TraceView.render($('execution-list'), state.trace, {streaming:relevantBusy, key:`panel-${state.activeId}-${state.trace[0]?.run_id || ''}`});
      return;
    }
    $("execution-panel").hidden = !tasks.length && !note && !state.taskText && !relevantBusy;
    $("execution-title").textContent = relevantBusy ? "正在处理" : "执行记录";
    const current = tasks.find((task) => task.status === "running");
    $("execution-current").textContent = current ? (current.label || taskLabels[current.intent] || "处理问题") : state.taskText || (note ? "等待你的补充" : relevantBusy ? "正在理解你的问题…" : "已结束");
    const completed = tasks.filter((task) => ["complete", "completed", "success"].includes(task.status)).length;
    const plannedTotal = state.trace.find((record) => record.event === "plan")?.task_total || tasks.length;
    $("execution-count").textContent = plannedTotal ? `${completed} / ${plannedTotal}` : "";
    const list = $("execution-list"); list.replaceChildren();
    tasks.forEach((task) => {
      const normalizedStatus = ["complete", "completed", "success"].includes(task.status) ? "complete" : ["failed", "error"].includes(task.status) ? "failed" : task.status;
      const card = document.createElement("div"); card.className = `task-card ${normalizedStatus || "pending"}`;
      const dot = document.createElement("span"); dot.className = "task-state-dot"; const content = document.createElement("div"); const heading = document.createElement("div"); heading.className = "task-heading";
      const label = document.createElement("strong"); label.textContent = task.label || taskLabels[task.intent] || "处理问题"; const status = document.createElement("span"); status.className = "task-status"; status.textContent = statusLabels[task.status] || "等待执行"; heading.append(label, status);
      if (task.started && task.ended) { const seconds = (new Date(task.ended) - new Date(task.started)) / 1000; if (seconds >= 0) { const duration = document.createElement("span"); duration.className = "task-duration"; duration.textContent = `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)}s`; heading.append(duration); } }
      content.append(heading);
      if (task.instruction) { const instruction = document.createElement("p"); instruction.className = "task-instruction"; instruction.textContent = task.instruction; content.append(instruction); }
      const sources = document.createElement("div"); sources.className = "task-sources";
      (task.input_sources || []).forEach((source) => { const chip = document.createElement("span"); chip.className = "source-chip"; const previous = source.kind === "task_result" ? tasks.find((item) => item.task_id === source.task_id) : null; chip.textContent = previous ? `依赖：${previous.label || taskLabels[previous.intent] || "前置任务"}` : source.label || ({ user_request: "当前问题", conversation_history: "会话历史", task_result: "前置任务结果" }[source.kind] || "输入材料"); sources.append(chip); });
      (task.dependencies || []).forEach((dependency) => { const previous = tasks.find((item) => item.task_id === dependency); const text = `依赖：${previous?.label || taskLabels[previous?.intent] || "前置任务"}`; if (![...sources.children].some((chip) => chip.textContent === text)) { const chip = document.createElement("span"); chip.className = "source-chip"; chip.textContent = text; sources.append(chip); } });
      if (sources.children.length) content.append(sources);
      (task.searches || []).forEach((search) => {
        const entry = document.createElement("div"); entry.className = "task-instruction";
        entry.textContent = search.phase === "start" ? `联网搜索：${search.query || ""}` :
          search.phase === "error" ? `搜索未完成：${search.output_preview || "接口错误"}` :
          `搜索完成：${(search.sources || []).length} 条来源`;
        content.append(entry);
        (search.sources || []).forEach((source) => {
          const link = document.createElement("a"); link.className = "source-chip";
          link.textContent = source.title || source.url;
          link.href = source.url; link.target = "_blank"; link.rel = "noopener noreferrer";
          content.append(link);
        });
      });
      if (task.output_preview) { const preview = document.createElement("details"); preview.className = "task-preview"; const summary = document.createElement("summary"); summary.textContent = "查看结果片段"; const output = document.createElement("p"); output.textContent = task.output_preview; preview.append(summary, output); content.append(preview); }
      (task.noteOperations || []).forEach((operation) => { // 渲染程序观察到的步骤，不显示模型内部推理。
        const entry = document.createElement("div"); entry.className = "task-instruction"; // 复用面板样式。
        const phase = operation.phase; // 区分搜索、读取、错误与停止。
        const labels = { search_start: `笔记搜索：${operation.query || ""}（${operation.mode || ""}）`,
          search_result: `搜索结果：${operation.query || ""}，${operation.count || "0"} 条`,
          read_start: `正在读取：${operation.note_id || ""}`,
          read_result: `已读取：${operation.title || ""} [${operation.note_id || ""}]${operation.truncated === "True" ? "（正文已截断）" : ""}`,
          tool_error: `工具未完成：${operation.message || ""}`,
          stop: `笔记查询停止（${operation.reason || ""}）：${operation.message || ""}` }; // 文案仅使用公开事件字段。
        entry.textContent = labels[phase] || "笔记查询操作"; // textContent 防止标题或查询词被当作 HTML 执行。
        content.append(entry); // 每一步保留一条记录，便于核对实际执行顺序。
      });
      card.append(dot, content); list.append(card);
    });
    if (note || (!tasks.length && relevantBusy)) { const element = document.createElement("div"); element.className = "trace-note"; element.textContent = note || "任务准备中。执行开始后会在这里显示实际步骤。"; list.append(element); }
  }
  function restoreRun(run) {
    state.activeRun = run || null;
    if (!run || run.session_id !== state.activeId) return;
    const last = state.messages[state.messages.length - 1];
    if (run.message && (!last || !isUser(last) || last.text !== run.message)) state.messages.push(normalMessage({ role: "user", text: run.message, image_ref: run.image_ref, attachments: run.attachments, key: `pending-user-${run.run_id}`, created_at: run.started_at }, state.messages.length));
    const existing = state.messages.find((message) => message.streaming && message.run_id === run.run_id);
    if (!existing) state.messages.push(normalMessage({ role: "assistant", text: run.partial_answer || run.answer || "", key: `live-${run.run_id}`, run_id: run.run_id, execution_trace: state.trace.filter(record => record.run_id === run.run_id), streaming: true, usage: run.usage, stages: Object.values(run.stages || {}), created_at: run.started_at }, state.messages.length));
  }
  function syncSessionURL(id) {
    window.dispatchEvent(new CustomEvent('pet-session-selected', {detail:{sessionId:id}}));
    if (!id) return;
    const url = new URL(location.href); url.searchParams.set("session", id);
    history.replaceState(history.state, "", `${url.pathname}${url.search}${url.hash}`);
  }
  function acceptState(payload, preserveScroll = false, metadataGuard = null) {
    if (metadataGuard && Number(payload.event_cursor ?? 0) < state.cursor) return;
    const previousId = state.activeId;
    if (!metadataGuard || catalogGuardCurrent(metadataGuard)) {
      state.projects = payload.projects || state.projects; state.sessions = payload.sessions || state.sessions; catalogRevision += 1;
    }
    state.activeId = payload.active_session_id ?? state.activeId;
    const libraryLink = $("shared-library-link");
    if (libraryLink) libraryLink.href = `/harness.html?tab=shared&session=${encodeURIComponent(state.activeId || "")}`;
    state.jobs = payload.jobs || [];
    acceptInputs(payload.queued_inputs || []);
    stopping = !!payload.active_run?.cancelling;
    if (previousId !== state.activeId) taskMode = null;
    syncSessionURL(state.activeId);
    state.messages = (payload.messages || []).map(normalMessage); state.settings = payload.settings || state.settings;
    state.busy = !!payload.busy; state.busySession = payload.busy_session_id || payload.active_run?.session_id || (state.busy ? state.activeId : null); state.runId = payload.run_id || payload.active_run?.run_id || null;
    state.trace = payload.trace || []; state.taskText = "";
    state.cursor = metadataGuard ? Math.max(payload.event_cursor ?? 0, state.cursor) : (payload.event_cursor ?? state.cursor);
    restoreRun(payload.active_run); applySideSnapshot(payload.side, previousId !== state.activeId); if (state.settings && !$("settings-dialog").open) applyTheme(state.settings.theme); renderCharacter(); renderSessions(); renderMessages(preserveScroll); renderTrace(); updateBusy();
    refreshStudyChoices();
  }
  function connectEvents() {
    state.eventSource?.close(); const source = window.PetRPC.events(state.cursor); state.eventSource = source;
    source.onopen = () => { setConnection(true); updateBusy(); };
    source.onerror = (event) => { if (event instanceof MessageEvent) return; setConnection(false); updateBusy(); };
    ["start", "chunk", "stage", "usage", "task", "trace", "done", "error", "input_queued", "input_routed", "input_started", "input_cancelled", "input_blocked", "session", "catalog", "settings", "side_quote", "side_quote_removed", "side_start", "side_chunk", "side_task", "side_done", "side_error", "reset"].forEach((type) => source.addEventListener(type, (event) => {
      let envelope; try { envelope = JSON.parse(event.data); } catch { return; }
      if (!envelope || typeof envelope !== "object" || !envelope.type) return;
      if (envelope.type === "reset") { source.close(); bootstrap(); return; }
      const eventId = Number(envelope.id || event.lastEventId); if (eventId && eventId <= state.cursor) return; if (eventId) state.cursor = eventId;
      handleEvent(envelope);
    }));
  }
  function handleEvent(event) {
    const data = event.data || {}; const visible = event.session_id === state.activeId;
    if (event.type.startsWith('input_')) {
      if (visible && data.input_id) {
        const rows = new Map((state.inputs || []).map(item => [item.input_id, item]));
        if (['running', 'done', 'cancelled'].includes(data.state)) rows.delete(data.input_id);
        else rows.set(data.input_id, {...rows.get(data.input_id), ...data});
        acceptInputs([...rows.values()]); updateBusy();
        if (event.type === 'input_blocked') toast('这条输入暂未执行，已保留在任务记录中。', true);
      }
      return;
    }
    if (event.type.startsWith("side_")) { handleSideEvent(event); return; }
    if (event.type === "settings") { state.settings = data.settings || data; if (!$("settings-dialog").open) { applyTheme(state.settings.theme); renderCharacter(); } return; }
    if (event.type === "catalog") { acceptCatalog(data); return; }
    if (event.type === "session") {
      catalogRevision += 1;
      if (data.session) { const index = state.sessions.findIndex((session) => session.session_id === data.session.session_id); if (index < 0) state.sessions.unshift(data.session); else state.sessions[index] = data.session; renderSessions(); }
      if (data.active_session_id && data.active_session_id !== state.activeId && data.active_session_id !== switchingSession && !creatingSession) {
        const token = ++loadingSession;
        const guard = catalogGuard();
        api("/api/state").then((payload) => { if (token !== loadingSession) return; const changed = payload.active_session_id !== state.activeId; if (changed) $("execution-details").open = false; acceptState(payload, !changed, guard); }).catch((error) => toast(error.message, true));
      }
      return;
    }
    if (event.type === "start") {
      state.activeRun = {...data, run_id:event.run_id, session_id:event.session_id};
      stopping = false; syncingJobs = false;
      state.busy = true; state.busySession = event.session_id; state.runId = event.run_id;
      if (visible) { state.messages.filter(item => item.streaming && item.run_id !== event.run_id).forEach(item => {item.streaming = false; flushMessageRender(item);}); state.trace = []; state.taskText = ""; $("execution-details").open = false; const last = state.messages.filter(isUser).at(-1); const existing = state.messages.some(item => isUser(item) && item.key === `pending-user-${event.run_id}`); if (data.message && !existing) { const user = normalMessage({ role: "user", text: data.message, image_ref: data.image_ref, attachments: data.attachments, key: `pending-user-${event.run_id}` }, state.messages.length); state.messages.push(user); updateMessage(user); } else if (last) { last.image_ref = data.image_ref || last.image_ref; last.attachments = data.attachments || last.attachments; delete last.preview_url; updateMessage(last); } liveMessage(event.run_id); renderTrace(); }
      updateBusy(); return;
    }
    if (['chunk', 'stage', 'usage', 'task', 'trace'].includes(event.type) && state.runId && state.runId !== event.run_id) return;
    if ((event.type === "stage" || event.type === "usage") && visible) {
      const message = liveMessage(event.run_id);
      if (event.type === "usage") message.usage = data;
      else { const stages = new Map((message.stages || []).map(item => [item.stage_id, item])); stages.set(data.stage_id, data); message.stages = [...stages.values()]; }
      updateMessage(message); return;
    }
    if (event.type === "chunk" && visible) { const message = liveMessage(event.run_id); message.text += data.text || ""; queueMessageRender(message); }
    else if (event.type === "task" && visible) { state.taskText = data.text || ""; renderTrace(); }
    else if (event.type === "trace" && visible) {
      const record = data.record || data; state.trace.push(record); renderTrace();
      const answer = liveMessage(event.run_id); // 找到本次运行的回答，不能挂到其他会话或旧回答。
      answer.execution_trace = [...(answer.execution_trace || []), record];
      renderAnswerTrace(messageNodes.get(answer.key), answer); // 有新步骤即更新，无需等最终答案。
      if (record.event === "plan" || (record.event === "tool_finished" && record.tool === "study_plan")) refreshStudyChoices();  // 本轮关注点已在分类时保存，不等待逐字播放完成。
    }
    else if (event.type === "done" || event.type === "error") {
      const completesCurrent = !state.runId || state.runId === event.run_id;
      if (completesCurrent) { stopping = false; state.busy = false; state.busySession = null; state.runId = null; state.activeRun = null; }
      if (visible) {
        const message = state.messages.find(item => !isUser(item) && item.run_id === event.run_id) || liveMessage(event.run_id); message.streaming = false; message.usage = data.usage || message.usage; message.stages = data.stages || message.stages;
        if (event.type === "done") { if (typeof data.answer === "string") message.text = data.answer; }
        else { message.error = true; if (typeof data.partial_answer === "string" && data.partial_answer) message.text = data.partial_answer; message.text = message.text ? `${message.text}\n\n${data.message || "这次回复没有完成，请稍后重试。"}` : data.message || "这次回复没有完成，请稍后重试。"; toast(data.message || "这次回复没有完成。", true); }
        flushMessageRender(message);
        if (completesCurrent) {
          state.jobs = []; taskMode = null; syncingJobs = true; state.taskText = ""; renderTrace();
          refreshSession(state.activeId).catch(() => { /* 已显示的回复保留，下一次切换会话再刷新。 */ })
            .finally(() => { syncingJobs = false; updateBusy(); });
        }
      }
      updateBusy();
    }
  }
  async function refreshSession(id) {
    const guard = catalogGuard(), cursor = state.cursor, runId = state.runId;
    const payload = await api(`/api/sessions/${encodeURIComponent(id)}`); if (state.activeId !== id || guard.loading !== loadingSession || cursor !== state.cursor || runId !== state.runId) return;
    if (payload.session && catalogGuardCurrent(guard)) { const index = state.sessions.findIndex((session) => session.session_id === id); if (index >= 0) state.sessions[index] = payload.session; else state.sessions.unshift(payload.session); }
    state.messages = (payload.messages || []).map(normalMessage); state.trace = payload.trace || state.trace;
    state.jobs = payload.jobs || []; if (Array.isArray(payload.queued_inputs)) acceptInputs(payload.queued_inputs); renderTaskRecovery();
    if (typeof payload.busy === 'boolean') { state.busy = payload.busy; state.runId = payload.active_run?.run_id || null; state.busySession = payload.active_run?.session_id || null; stopping = !!payload.active_run?.cancelling; }
    applySideSnapshot(payload.side);
    if (payload.active_run) restoreRun(payload.active_run); renderSessions(); renderMessages(true); renderTrace();
    refreshStudyChoices();
  }
  async function refreshStudyChoices() {
    const id = state.activeId;
    const token = ++studyChoiceToken;
    // 切换会话时先解绑旧路线，不能等网络读取成功才清除旧编辑器。
    if (learningRoute.sessionId !== (id || "")) {
      learningRoute.update({}, id, state.busy || sideState.busy || submitting || !state.connected);
    }
    if (!id) {
      studyChoice = null; studyChoiceSignature = ""; $("study-choice-bar").hidden = true;
      return;
    }
    if (studyChoice?.sessionId !== id) {
      studyChoice = null; studyChoiceSignature = ""; $("study-choice-bar").hidden = true;
    }
    try {
      const view = await api(`/api/study?session=${encodeURIComponent(id)}`);
      if (token !== studyChoiceToken || state.activeId !== id) return;
      learningRoute.update(view, id, state.busy || sideState.busy || submitting || !state.connected);
      if (!view.question || !view.plan) {
        studyChoice = null; studyChoiceSignature = ""; $("study-choice-bar").hidden = true; return;
      }
      studyChoice = { sessionId: id, planId: view.plan.plan_id, revision: view.plan.revision, questionId: view.question.id };
      const signature = JSON.stringify([studyChoice, view.question]);
      if (signature !== studyChoiceSignature) {
        studyChoiceSignature = signature;
        $("study-choice-question").textContent = view.question.text;
        $("study-choice-round").textContent = `第 ${(view.plan.round || 0) + 1} 问`;
        const options = $("study-choice-options"); options.replaceChildren();
        view.question.options.forEach((value, index) => {
          const button = document.createElement("button"); button.type = "button";
          const letter = document.createElement("span"); letter.className = "study-choice-letter"; letter.textContent = String.fromCharCode(65 + index);
          const label = document.createElement("span"); label.textContent = value;
          // 闭包绑定这个问题的版本，旧按钮不能作为新问题的答案。
          const binding = { ...studyChoice };
          button.append(letter, label); button.addEventListener("click", () => submitStudyChoice(value, binding)); options.append(button);
        });
        const free = document.createElement("div"); free.className = "study-choice-free";
        const input = document.createElement("textarea"); input.rows = 2;
        input.placeholder = "自己填写：说说你的情况，也可以补充或纠正上面的选项";
        input.setAttribute("aria-label", "学习规划自定义回答");
        const send = document.createElement("button"); send.type = "button"; send.textContent = "提交自己的回答";
        const binding = { ...studyChoice };
        send.addEventListener("click", async () => {
          const value = input.value.trim();
          if (value && await submitStudyChoice(value, binding)) input.value = "";
        });
        free.append(input, send); options.append(free);
      }
      $("study-choice-bar").hidden = false; updateBusy();
    } catch { /* 不打断正常聊天；下次状态同步重试。 */ }
  }
  async function submitStudyChoice(value, binding) {
    if (binding.sessionId !== state.activeId || state.busy || sideState.busy || submitting || !state.connected) return;
    return submitPlanOperation("/plan-answer " + JSON.stringify({ plan_id: binding.planId, revision: binding.revision, question_id: binding.questionId, value }), binding.sessionId);
  }
  async function submitPlanOperation(message, id) {
    if (id !== state.activeId || savingExecutor || state.busy || sideState.busy || submitting || !state.connected) return false;
    submitting = true; updateBusy();
    try {
      await api("/api/chat", { method: "POST", body: {
        session_id: id, executor: executorFor(id), message, input_mode: 'auto', command_id: crypto.randomUUID()
      } });
      refreshInputs(id).catch(() => {});
      // 点击选项不清除文字草稿，也不发送未选择发送的附件。
      return true;
    } catch (error) {
      toast(error.message, true);
      return false;
    } finally { submitting = false; updateBusy(); refreshStudyChoices(); }
  }
  async function switchSession(id) {
    if (id === state.activeId) { closeSidebar(); return; } const token = ++loadingSession; switchingSession = id;
    try {
      let guard;
      const [activation, detail] = await Promise.allSettled([
        api(`/api/sessions/${encodeURIComponent(id)}`, { method: "PATCH", body: { active: true } })
          .then((result) => { guard = catalogGuard(); return result; }),
        api(`/api/sessions/${encodeURIComponent(id)}`),
      ]);
      if (token !== loadingSession) return;
      if (activation.status === "rejected") throw activation.reason;
      if (detail.status === "rejected") {
        // 激活可能已经落库；读详情失败时以服务端完整快照重新对齐，避免两端停在不同会话。
        const recovered = await api("/api/state");
        if (token !== loadingSession) return;
        acceptState(recovered);
        throw detail.reason;
      }
      const payload = detail.value;
      state.activeId = id; state.messages = (payload.messages || []).map(normalMessage); state.trace = payload.trace || []; state.taskText = ""; acceptInputs(payload.queued_inputs || []); restoreRun(payload.active_run); applySideSnapshot(payload.side, true);
      syncSessionURL(id);
      refreshStudyChoices();
      if (payload.session && catalogGuardCurrent(guard)) { const index = state.sessions.findIndex((session) => session.session_id === id); if (index >= 0) state.sessions[index] = payload.session; }
      $("execution-details").open = false; renderSessions(); renderMessages(); renderTrace(); updateBusy(); closeSidebar();
    } catch (error) { toast(error.message, true); }
    finally { if (switchingSession === id) switchingSession = null; }
  }
  async function createSession(projectId = state.sessions.find((session) => session.session_id === state.activeId)?.project_id ?? null) {
    if (creatingSession) return; creatingSession = true;
    sessionSidebar.expandProject(projectId);
    showArchived = false;
    try { const payload = await api("/api/sessions", { method: "POST", body: { project_id: projectId } }); const session = payload.session; if (!session?.session_id) throw new Error("会话创建失败"); if (!state.sessions.some((item) => item.session_id === session.session_id)) state.sessions.unshift(session); await switchSession(session.session_id); $("message-input").focus(); }
    catch (error) { toast(error.message, true); }
    finally { creatingSession = false; }
  }
  function resizeInput() { const input = $("message-input"); input.style.height = "auto"; input.style.height = `${Math.min(180, Math.max(28, input.scrollHeight))}px`; input.style.overflowY = input.scrollHeight > 180 ? "auto" : "hidden"; updateBusy(); }
  function closeAttachmentMenu() {
    $("attachment-menu").hidden = true;
    $("attach-image").setAttribute("aria-expanded", "false");
  }
  function setAttachmentMenu(open) {
    $("attachment-menu").hidden = !open;
    $("attach-draft").disabled = !$("message-input").value.trim();
    $("attach-image").setAttribute("aria-expanded", String(open));
    if (open) $("attach-file").focus();
  }
  function clearImage() {
    selectedImage = null; $("image-input").value = ""; $("image-preview").hidden = true;
    $("image-preview-picture").removeAttribute("src"); $("image-preview-name").textContent = "";
    if (selectedImageURL) URL.revokeObjectURL(selectedImageURL); selectedImageURL = null; updateBusy();
  }
  function renderTextFiles() {
    const preview = $("text-file-preview"); preview.replaceChildren(); preview.hidden = !selectedTextFiles.length;
    selectedTextFiles.forEach((file, index) => {
      const chip = document.createElement("span"); chip.className = "text-file-chip";
      const label = document.createElement("span"); label.textContent = `${file.name.split(".").pop().toUpperCase()}  ${file.name}`; label.title = `${file.name} · ${Math.ceil(file.size / 1024)} KB`;
      const remove = document.createElement("button"); remove.type = "button"; remove.textContent = "×"; remove.title = `移除 ${file.name}`; remove.setAttribute("aria-label", `移除 ${file.name}`);
      remove.addEventListener("click", () => { selectedTextFiles.splice(index, 1); renderTextFiles(); updateBusy(); });
      chip.append(label, remove); preview.append(chip);
    });
    updateBusy();
  }
  function addTextFile(file) {
    const extension = file.name.split(".").pop().toLowerCase();
    if (!TEXT_EXTENSIONS.has(extension) || !file.size || file.size > MAX_TEXT_BYTES) { toast("只支持不超过 16 MB 的受支持文本或 Office/PDF 文件。", true); return false; }
    if (selectedTextFiles.length >= MAX_TEXT_FILES || selectedTextFiles.reduce((size, item) => size + item.size, file.size) > 32 * 1024 * 1024) { toast("每次最多 6 个文档附件，总大小不超过 32 MB。", true); return false; }
    selectedTextFiles.push(file); renderTextFiles(); return true;
  }
  function attachDraftText() {
    const input = $("message-input"), raw = input.value;
    if (!raw.trim()) return;
    const file = new File([raw], `聊天草稿-${new Date().toISOString().replace(/[:.]/g, "-")}.txt`, { type: "text/plain" });
    if (!addTextFile(file)) return;
    input.value = ""; resizeInput(); toast("已添加 TXT 附件，可补充问题后发送。");
  }
  function imageMaxMB() {
    const value = Number(state.settings?.fields?.find(field => field.key === "PET_IMAGE_MAX_MB")?.value ?? 50);
    return Number.isInteger(value) && value >= 1 && value <= 50 ? value : 50;
  }
  function selectImage(file) {
    const maximum = imageMaxMB();
    if (!file || !["image/png", "image/jpeg", "image/webp"].includes(file.type) || file.size > maximum * 1024 * 1024) {
      $("image-input").value = "";
      toast(`请选择不超过 ${maximum} MB 的 PNG、JPEG 或 WebP 图片。`, true);
      return false;
    }
    if (selectedImageURL) URL.revokeObjectURL(selectedImageURL);
    selectedImage = file; selectedImageURL = URL.createObjectURL(file);
    $("image-preview-picture").src = selectedImageURL;
    $("image-preview-name").textContent = file.name || "粘贴的图片";
    $("image-preview").hidden = false;
    updateBusy(); $("message-input").focus();
    return true;
  }
  /** 输入：File 对象序列；返回成功暂存的数量。选择、拖放和粘贴共用入口，只预览，不发请求。 */
  function stageFiles(files) {
    if (state.busy || sideState.busy || submitting || !state.connected) {
      toast("请等当前回复完成并连接正常后再添加附件。", true); return 0;
    }
    let added = 0, imageAdded = false;
    for (const file of files) {
      if (file.type.startsWith("image/")) {
        // 后端目前只有一个 image 字段；多张图片不能静默覆盖成最后一张。
        if (imageAdded) { toast("每条消息目前支持 1 张图片，多余图片未添加。", true); continue; }
        if (selectImage(file)) { added += 1; imageAdded = true; }
      } else if (addTextFile(file)) added += 1; // 复用格式、16 MB 单文件、6 文件及 32 MB 合计校验。
    }
    if (added) { closeAttachmentMenu(); $("message-input").focus(); }
    return added;
  }
  /** 输入：剪贴板或拖放的 DataTransfer；返回 File[]。优先 files，避免与 items 重复计数。 */
  function transferredFiles(data) {
    const files = Array.from(data?.files || []);
    return files.length ? files : Array.from(data?.items || [])
      .filter((item) => item.kind === "file").map((item) => item.getAsFile()).filter(Boolean);
  }
  /** 输入：拖放事件；返回是否携带文件。dragover 阶段 files 常为空，因此也检查 types。 */
  function hasDraggedFiles(event) {
    return Array.from(event.dataTransfer?.types || []).includes("Files") ||
      Array.from(event.dataTransfer?.items || []).some((item) => item.kind === "file");
  }
  const fileDropZone = document.querySelector("main.workspace"); // 聊天正文和底部输入区均可投放。
  let fileDragDepth = 0; // 拖动跨过子元素也触发 enter/leave，计数可避免提示闪烁。
  function resetFileDrag() {
    fileDragDepth = 0; $("chat-form").classList.remove("file-dragover"); $("attachment-drop-hint").hidden = true;
  }
  fileDropZone.addEventListener("dragenter", (event) => {
    if (!hasDraggedFiles(event)) return; // 普通选中文字的拖动仍由浏览器处理。
    event.preventDefault(); fileDragDepth += 1;
    $("chat-form").classList.add("file-dragover"); $("attachment-drop-hint").hidden = false;
  });
  fileDropZone.addEventListener("dragover", (event) => {
    if (!hasDraggedFiles(event)) return;
    event.preventDefault(); event.dataTransfer.dropEffect = "copy"; // 允许 drop，原文件不会被移动。
  });
  fileDropZone.addEventListener("dragleave", () => {
    fileDragDepth = Math.max(0, fileDragDepth - 1);
    if (!fileDragDepth) resetFileDrag();
  });
  fileDropZone.addEventListener("drop", (event) => {
    resetFileDrag();
    if (!hasDraggedFiles(event)) return;
    event.preventDefault();
    const items = Array.from(event.dataTransfer?.items || []);
    // 不把文件夹当成空文件；目录导入仍使用伙伴工作台的专用入口。
    const directories = items.filter((item) => item.webkitGetAsEntry?.()?.isDirectory);
    if (directories.length) toast("聊天区暂不接收文件夹，请到伙伴工作台导入文件夹。", true);
    const files = directories.length
      ? items.filter((item) => !item.webkitGetAsEntry?.()?.isDirectory).map((item) => item.getAsFile()).filter(Boolean)
      : transferredFiles(event.dataTransfer);
    stageFiles(files);
  });
  // 在聊天区外松手也阻止浏览器跳转到本地文件，但不把文件偷偷加进聊天。
  ["dragover", "drop"].forEach((type) => document.addEventListener(type, (event) => {
    if (!hasDraggedFiles(event)) return;
    event.preventDefault();
    if (type === "drop") {
      resetFileDrag();
      if (!fileDropZone.contains(event.target)) toast("请把文件拖到聊天正文或输入框区域。", true);
    }
  }));
  window.addEventListener("blur", resetFileDrag);
  document.addEventListener("dragend", resetFileDrag);
  $("attach-image").addEventListener("click", () => setAttachmentMenu($("attachment-menu").hidden));
  $("attach-file").addEventListener("click", () => { closeAttachmentMenu(); $("image-input").click(); });
  $("attach-draft").addEventListener("click", () => { closeAttachmentMenu(); attachDraftText(); });
  document.addEventListener("click", (event) => { if (!event.target.closest(".attachment-control")) closeAttachmentMenu(); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !$("attachment-menu").hidden) { closeAttachmentMenu(); $("attach-image").focus(); } });
  $("remove-image").addEventListener("click", clearImage);
  $("image-input").addEventListener("change", () => {
    stageFiles(Array.from($("image-input").files));
    $("image-input").value = "";
  });
  $("message-input").addEventListener("paste", (event) => {
    const files = transferredFiles(event.clipboardData);
    if (files.length) {
      // 先识别实际文件，防止文件同时携带的路径/标签文字被误当成正文或长文本。
      event.preventDefault(); stageFiles(files); return;
    }
    // 纯文本由输入框原生粘贴；包含路径或长作答也保留为用户消息。
  });
  function readImage(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader(); reader.onload = () => resolve(String(reader.result));
      reader.onerror = () => reject(new Error("图片读取失败，请重新选择。")); reader.readAsDataURL(file);
    });
  }
  async function encodeTextFile(file) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    // 文件由后端按格式解析；不在浏览器中把PDF/Office误解码为UTF-8。
    let binary = ""; bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
    return { name: file.name, content_base64: btoa(binary) };
  }
  const projectSkills = window.createProjectSkills({api,session:()=>state.activeId,toast});
  window.createProjectMcp({api,session:()=>state.activeId,toast});
  async function sendMessage(event) {
    event?.preventDefault();
    const input = $("message-input"); const draft = input.value; const image = selectedImage; const files = [...selectedTextFiles];
    if ((!draft.trim() && !image && !files.length) || sideState.busy || savingExecutor || submitting || syncingJobs || !state.connected) return;
    if (state.busy && (image || files.length)) { toast('带附件的草稿请在当前任务结束后发送。', true); return; }
    const selectedSession = state.activeId;
    const selectedExecutor = executorFor(selectedSession);
    submitting = true; updateBusy();
    try {
      let dataURL = ''; if (image) dataURL = await readImage(image);
      const attachments = await Promise.all(files.map(encodeTextFile));
      if (selectedSession && state.activeId !== selectedSession) return;
      if (!state.activeId) { await createSession(); if (!state.activeId) return; }
      const id = state.activeId, expectedRun = state.busySession === id ? state.runId : null;
      const actualText = draft.trim() ? draft : (files.length ? '请阅读附件并帮助我理解。' : '请描述这张图片。');
      await api('/api/chat', {method:'POST',body:{session_id:id,executor:selectedExecutor,message:actualText,input_mode:'auto',selected_skill_ids:projectSkills.ids(id),
        ...(expectedRun ? {expected_run_id:expectedRun} : {}),
        ...(taskMode ? {task_action:taskMode.action,job_id:taskMode.job_id,expected_revision:taskMode.expected_revision} : {task_action:'auto'}),
        command_id:crypto.randomUUID(),...(image ? {image:{content_base64:dataURL.split(',',2)[1]}} : {}),...(attachments.length ? {attachments} : {})}});
      projectSkills.clear(id);
      // HTTP 只确认接收；只有真正的 start 事件才能创建用户正文、回答和运行状态。
      taskMode = null;
      if (state.activeId === id && input.value === draft) { input.value = ''; resizeInput(); }
      if (selectedImage === image) clearImage();
      selectedTextFiles = selectedTextFiles.filter(file => !files.includes(file)); renderTextFiles();
      refreshInputs(id).catch(() => {});
    } catch (error) {
      // 草稿一直保留到接收成功，拒绝或旧目标失效不会破坏仍在流式输出的回答。
      toast(error.message, true);
    } finally { submitting = false; updateBusy(); }
  }

  function renderSideQuotes() {
    const list = $("side-quotes"); list.replaceChildren();
    $("side-empty").hidden = sideState.quotes.length > 0;
    sideState.quotes.forEach((item, index) => {
      const card = document.createElement("article"); card.className = `side-quote${sideState.selectedIds.has(item.quote_id) ? " selected" : ""}`;
      const header = document.createElement("div"); header.className = "side-quote-heading";
      const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.checked = sideState.selectedIds.has(item.quote_id);
      checkbox.setAttribute("aria-label", `将第 ${index + 1} 段引用用于下次提问`);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked && sideState.selectedIds.size >= 8) { checkbox.checked = false; toast("每次最多同时引用 8 段文字。", true); return; }
        if (checkbox.checked) sideState.selectedIds.add(item.quote_id); else sideState.selectedIds.delete(item.quote_id);
        card.classList.toggle("selected", checkbox.checked); updateSideSelection();
      });
      const label = document.createElement("span"); label.textContent = `引用 ${index + 1} · 来自主栏回答`;
      const jump = document.createElement("button"); jump.type = "button"; jump.className = "side-quote-jump"; jump.textContent = "看原文";
      jump.addEventListener("click", () => {
        const message = state.messages.find((entry) => entry.position === item.source_position);
        const node = message && messageNodes.get(message.key);
        if (node) { node.scrollIntoView({ behavior: "smooth", block: "center" }); node.classList.remove("highlight"); requestAnimationFrame(() => node.classList.add("highlight")); }
      });
      const remove = document.createElement("button"); remove.type = "button"; remove.className = "side-quote-remove"; remove.textContent = "删除";
      remove.title = "删除这段引用"; remove.setAttribute("aria-label", `删除第 ${index + 1} 段引用`);
      remove.disabled = sideState.busy || state.busy || !state.connected;
      remove.addEventListener("click", async () => {
        const sessionId = state.activeId;
        remove.disabled = true;
        try {
          await api("/api/side/quotes", { method: "DELETE", body: { session_id: sessionId, quote_id: item.quote_id } });
          if (state.activeId === sessionId) {
            sideState.quotes = sideState.quotes.filter((entry) => entry.quote_id !== item.quote_id);
            sideState.selectedIds.delete(item.quote_id);
            renderSideQuotes(); updateBusy();
          }
        } catch (error) { remove.disabled = false; toast(error.message, true); }
      });
      const quote = document.createElement("blockquote"); quote.textContent = item.quote;
      header.append(checkbox, label, jump, remove); card.append(header, quote); list.append(card);
    });
    updateSideSelection();
    updateBusy();
  }
  function updateSideSelection() {
    const count = sideState.selectedIds.size;
    $("side-selection-label").textContent = count ? `下次提问将参考 ${count} 段选中文字` : (sideState.quotes.length ? "勾选引用卡片，可让回答联系原文" : "先从左侧回答中选择一段文字");
    $("open-side").title = sideState.quotes.length ? `打开侧边解释 · ${sideState.quotes.length} 段引用` : "打开侧边解释";
  }
  function renderSideMessages() {
    sideRenderPending = false;
    const scroll = $("side-scroll"), follow = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 100;
    const list = $("side-messages"); list.replaceChildren();
    sideState.messages.forEach((message) => {
      const node = document.createElement("article");
      const role = isUser(message) ? "user" : isSystem(message) ? "system" : "assistant";
      node.className = `side-message ${role}${message.streaming ? " streaming" : ""}`;
      if (role !== "user") { const name = document.createElement("span"); name.className = "side-message-label"; name.textContent = role === "system" ? "提示" : characterName(); node.append(name); }
      const content = document.createElement("div");
      if (role === "assistant") { content.className = "markdown"; content.innerHTML = markdown(message.text); }
      else content.textContent = message.text;
      node.append(content); list.append(node);
    });
    if (follow) scroll.scrollTop = scroll.scrollHeight;
  }
  function queueSideRender() {
    if (sideRenderPending) return;
    sideRenderPending = true; requestAnimationFrame(renderSideMessages);
  }
  function applySideSnapshot(payload, changed = false) {
    if (!payload) return;
    const newSide = changed || sideState.sideId !== payload.side_id;
    sideState.sideId = payload.side_id; sideState.quotes = payload.quotes || [];
    if (newSide) sideState.selectedIds = new Set(sideState.quotes.slice(-8).map((item) => item.quote_id));
    else {
      const available = new Set(sideState.quotes.map((item) => item.quote_id));
      sideState.selectedIds = new Set([...sideState.selectedIds].filter((id) => available.has(id)));
    }
    sideState.messages = (payload.messages || []).map(normalMessage);
    sideState.busy = !!payload.busy; sideState.busyParentId = payload.busy_parent_id || null;
    sideState.activeRun = payload.active_run || null;
    if (sideState.activeRun) {
      const run = sideState.activeRun;
      const last = sideState.messages.at(-1);
      if (!last || !isUser(last) || last.text !== run.message) sideState.messages.push(normalMessage({ role: "user", text: run.message, key: `side-user-${run.run_id}` }, sideState.messages.length));
      sideState.messages.push(normalMessage({ role: "assistant", text: run.partial_answer || "", key: `side-live-${run.run_id}`, run_id: run.run_id, streaming: true }, sideState.messages.length));
    }
    renderSideQuotes(); renderSideMessages(); updateBusy();
  }
  function sideLiveMessage(runId) {
    let item = sideState.messages.find((message) => message.streaming && message.run_id === runId);
    if (!item) { item = normalMessage({ role: "assistant", text: "", key: `side-live-${runId}`, run_id: runId, streaming: true }, sideState.messages.length); sideState.messages.push(item); }
    return item;
  }
  function handleSideEvent(event) {
    const data = event.data || {}, visible = event.session_id === state.activeId;
    if (event.type === "side_quote") {
      if (visible && data.quote && !sideState.quotes.some((item) => item.quote_id === data.quote.quote_id)) {
        sideState.quotes.push(data.quote);
        if (sideState.selectedIds.size >= 8) sideState.selectedIds.delete(sideState.selectedIds.values().next().value);
        sideState.selectedIds.add(data.quote.quote_id); renderSideQuotes();
      }
      return;
    }
    if (event.type === "side_quote_removed") {
      if (visible) {
        sideState.quotes = sideState.quotes.filter((item) => item.quote_id !== data.quote_id);
        sideState.selectedIds.delete(data.quote_id);
        renderSideQuotes(); updateBusy();
      }
      return;
    }
    if (event.type === "side_start") {
      sideState.busy = true; sideState.busyParentId = event.session_id;
      if (visible) {
        const last = sideState.messages.at(-1);
        if (!last || !isUser(last) || last.text !== data.message) sideState.messages.push(normalMessage({ role: "user", text: data.message, key: `side-user-${event.run_id}` }, sideState.messages.length));
        sideLiveMessage(event.run_id); renderSideMessages(); sideState.status = "正在解释…";
      }
    } else if (event.type === "side_chunk" && visible) {
      sideLiveMessage(event.run_id).text += data.text || ""; queueSideRender();
    } else if (event.type === "side_task" && visible) {
      sideState.status = data.text || "正在处理…";
    } else if (event.type === "side_done" || event.type === "side_error") {
      sideState.busy = false; sideState.busyParentId = null; sideState.activeRun = null;
      if (visible) {
        const reply = sideLiveMessage(event.run_id); reply.streaming = false;
        if (event.type === "side_done") reply.text = data.answer || reply.text;
        else { reply.text = data.partial_answer || reply.text || data.message || "侧栏回答失败"; toast(data.message || "侧栏回答失败", true); }
        renderSideMessages(); sideState.status = event.type === "side_done" ? "追问会留在右栏" : "这次解释没有完成";
        refreshSide(state.activeId).catch(() => {});
      }
    }
    $("side-status").textContent = sideState.status; updateBusy();
  }
  async function refreshSide(sessionId) {
    const payload = await api(`/api/side/${encodeURIComponent(sessionId)}`);
    if (state.activeId === sessionId) applySideSnapshot(payload);
  }
  function preserveMainReading(action) {
    const top = viewport.getBoundingClientRect().top;
    const anchor = [...messageNodes.values()].find((node) => node.getBoundingClientRect().bottom > top + 12);
    const oldY = anchor?.getBoundingClientRect().top;
    action();
    if (anchor && oldY !== undefined) requestAnimationFrame(() => { viewport.scrollTop += anchor.getBoundingClientRect().top - oldY; });
  }
  function setSideOpen(open) {
    preserveMainReading(() => {
      if (open) learningRoute.close();
      sideState.open = open; $("side-panel").hidden = !open;
      $("open-side").setAttribute("aria-expanded", String(open));
    });
  }
  $("open-side").addEventListener("click", () => setSideOpen(!sideState.open));
  $("close-side").addEventListener("click", () => setSideOpen(false));
  function hideSelectionMenu() { $("selection-menu").hidden = true; selectionCandidate = null; }
  document.addEventListener("mouseup", (event) => {
    if (event.button !== 0 || event.target.closest("#selection-menu, #side-panel")) return;
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed) { hideSelectionMenu(); return; }
    const range = selection.getRangeAt(0), quote = selection.toString().trim();
    const element = (node) => node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    const first = element(range.startContainer)?.closest("article.assistant-message");
    const last = element(range.endContainer)?.closest("article.assistant-message");
    if (!first || first !== last || !first.querySelector(".message-body")?.contains(range.commonAncestorContainer) || !quote || quote.length > 2000) { hideSelectionMenu(); return; }
    const message = state.messages.find((item) => item.key === first.dataset.messageKey);
    if (!message || !Number.isInteger(message.position) || message.streaming) { hideSelectionMenu(); return; }
    selectionCandidate = { quote, source_position: message.position, session_id: state.activeId };
    const rect = range.getBoundingClientRect(), menu = $("selection-menu");
    menu.hidden = false;
    menu.style.left = `${Math.max(8, Math.min(window.innerWidth - 155, rect.left))}px`;
    menu.style.top = `${Math.max(8, Math.min(window.innerHeight - 45, rect.bottom + 7))}px`;
  });
  document.addEventListener("mousedown", (event) => { if (!event.target.closest("#selection-menu")) $("selection-menu").hidden = true; });
  viewport.addEventListener("scroll", () => { $("selection-menu").hidden = true; }, { passive: true });
  $("explain-selection").addEventListener("click", async () => {
    const candidate = selectionCandidate; hideSelectionMenu();
    if (!candidate || candidate.session_id !== state.activeId) return;
    try {
      const response = await api("/api/side/quotes", { method: "POST", body: candidate });
      const item = response.quote;
      if (!sideState.quotes.some((quote) => quote.quote_id === item.quote_id)) {
        sideState.quotes.push(item);
        if (sideState.selectedIds.size >= 8) sideState.selectedIds.delete(sideState.selectedIds.values().next().value);
        sideState.selectedIds.add(item.quote_id); renderSideQuotes();
      }
      setSideOpen(true); $("side-input").focus();
    } catch (error) { toast(error.message, true); }
  });
  $("side-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const input = $("side-input"), message = input.value.trim();
    if (!message || !sideState.quotes.length || state.busy || sideState.busy || sideSubmitting || !state.connected) return;
    sideSubmitting = true; sideState.busy = true; updateBusy();
    const user = normalMessage({ role: "user", text: message, key: `side-local-${++localSequence}` }, sideState.messages.length);
    sideState.messages.push(user); renderSideMessages(); input.value = ""; sideState.status = "正在解释…"; $("side-status").textContent = sideState.status;
    try { await api("/api/side/chat", { method: "POST", body: { session_id: state.activeId, message, quote_ids: [...sideState.selectedIds] } }); }
    catch (error) { sideState.messages = sideState.messages.filter((item) => item !== user); input.value = message; sideState.busy = false; sideState.status = "追问会留在右栏"; $("side-status").textContent = sideState.status; renderSideMessages(); toast(error.message, true); }
    finally { sideSubmitting = false; updateBusy(); }
  });
  $("side-input").addEventListener("input", updateBusy);
  $("side-input").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("side-form").requestSubmit(); } });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !$("selection-menu").hidden) hideSelectionMenu(); });

  function closeSidebar() { $("app").classList.remove("sidebar-open"); $("sidebar-scrim").hidden = true; }
  $("toggle-sidebar").addEventListener("click", () => { const open = !$("app").classList.contains("sidebar-open"); $("app").classList.toggle("sidebar-open", open); $("sidebar-scrim").hidden = !open; });
  $("sidebar-scrim").addEventListener("click", closeSidebar);
  $("new-session").addEventListener("click", () => createSession()); $("session-search").addEventListener("input", renderSessions);
  $("show-current").addEventListener("click", () => { showArchived = false; renderSessions(); });
  $("show-archived").addEventListener("click", () => { showArchived = true; renderSessions(); });
  $("session-list").addEventListener("click", (event) => {
    const archive = event.target.closest("[data-archive]");
    if (archive) { changeArchive(archive); return; }
    const preview = event.target.closest("[data-preview-archive]");
    if (preview) { previewArchive(preview.dataset.previewArchive); return; }
    const rename = event.target.closest("[data-rename]"); if (rename) { openSessionRename(rename.dataset.rename); return; }
    const select = event.target.closest("[data-session]"); if (select) switchSession(select.dataset.session);
  });
  async function changeArchive(button) {
    const id = button.dataset.archive;
    const archived = !state.sessions.find((session) => session.session_id === id)?.archived;
    button.disabled = true;
    try {
      await api(`/api/sessions/${encodeURIComponent(id)}`, { method: "PATCH", body: { archived } });
      acceptState(await api("/api/state"), true);
      toast(archived ? "会话已归档，历史和附件已保留。" : "会话已恢复，可在聊天列表继续。", false);
    } catch (error) { button.disabled = false; toast(error.message, true); }
  }
  async function previewArchive(id) {
    try {
      const payload = await api(`/api/sessions/${encodeURIComponent(id)}`);
      $("archive-title").textContent = payload.session.title;
      const list = $("archive-history"); list.replaceChildren();
      payload.messages.forEach((message) => {
        const entry = document.createElement("article"), role = document.createElement("strong"), body = document.createElement("div");
        role.textContent = message.role; body.className = "markdown"; body.innerHTML = markdown(message.text);
        appendMessageFiles(body, message);
        if (message.image_ref) { const image = document.createElement("img"); window.PetRPC.setSource(image, `/api/images/${encodeURIComponent(id)}/${encodeURIComponent(message.image_ref)}`); image.alt = "历史图片"; body.append(image); }
        entry.append(role, body); list.append(entry);
      });
      if (!payload.messages.length) list.textContent = "这段会话还没有消息。";
      $("archive-dialog").showModal();
    } catch (error) { toast(error.message, true); }
  }
  function openSessionRename(id) {
    const current = state.sessions.find(item => item.session_id === id);
    if (!current) return;
    renameId = id; $("rename-input").value = current.title || "";
    $("rename-dialog").showModal(); $("rename-input").focus(); $("rename-input").select();
  }
  $("rename-current-session").addEventListener("click", () => openSessionRename(state.activeId));
  $("rename-form").addEventListener("submit", async (event) => { event.preventDefault(); const guard = catalogGuard(); try { const payload = await api(`/api/sessions/${encodeURIComponent(renameId)}`, { method: "PATCH", body: { title: $("rename-input").value.trim() } }); const index = state.sessions.findIndex((session) => session.session_id === renameId); if (index >= 0 && catalogGuardCurrent(guard)) { state.sessions[index] = payload.session; catalogRevision += 1; } else await refreshCatalog(); renderSessions(); $("rename-dialog").close(); } catch (error) { toast(error.message, true); } });
  $("chat-form").addEventListener("submit", sendMessage); $("message-input").addEventListener("input", resizeInput);
  $("stop-button").addEventListener('click', stopGeneration);
  $("message-input").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); sendMessage(); } });
  document.addEventListener("keydown", (event) => { if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) { event.preventDefault(); createSession(); } });
  document.querySelectorAll("[data-prompt]").forEach((button) => button.addEventListener("click", () => { $("message-input").value = button.dataset.prompt; resizeInput(); $("message-input").focus(); }));
  viewport.addEventListener("scroll", updateScrollButton, { passive: true }); $("scroll-latest").addEventListener("click", () => scrollBottom(true));
  $("question-rail").addEventListener("click", (event) => { const button = event.target.closest("[data-jump]"); if (!button) return; const node = messageNodes.get(button.dataset.jump); if (node) { node.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth", block: "start" }); node.classList.remove("highlight"); requestAnimationFrame(() => node.classList.add("highlight")); } });
  async function copyText(text, button) { try { await navigator.clipboard.writeText(text); if (button?.classList.contains("code-copy")) { button.textContent = "已复制"; setTimeout(() => { button.textContent = "复制"; }, 1600); } else toast("已复制", false, 1800); } catch { toast("浏览器未允许复制，请选择文本后手动复制。", true); } }
  $("messages").addEventListener("click", (event) => { const code = event.target.closest("[data-copy-code]"); if (code) { copyText(code.parentElement.querySelector("code")?.textContent || "", code); return; } const button = event.target.closest("[data-copy-message]"); if (button) copyText(state.messages.find((message) => message.key === button.dataset.copyMessage)?.text || "", button); });
  document.addEventListener("error", (event) => { if (event.target instanceof HTMLImageElement && event.target.closest(".avatar")) event.target.replaceWith(document.createTextNode(characterName().slice(0, 1))); }, true);
  document.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => $(button.dataset.close).close()));
  document.querySelectorAll("dialog").forEach((dialog) => dialog.addEventListener("click", (event) => { if (event.target === dialog) { const rect = dialog.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close(); } }));

  // 设置表单从后端字段元数据生成；无需把 API 密钥或路径硬编码在网页里。
  const appearanceExpandedGroups = new Set();
  const groupInfo = (group) => {
    if (group === "图片上传") return { icon: "settings", description: "默认允许单张 50 MB、6000 万像素的 PNG、JPEG、WebP 图片。大小上限可调 1–50 MB，保存后立即生效；发送时会按现有规则缩放图片。" };
    if (/模型|model/i.test(group) && !/嵌入|embedding/i.test(group)) return { icon: "model", description: "配置对话模型、接入地址与生成参数。" };
    if (/嵌入|向量|embedding/i.test(group)) return { icon: "model", description: "为检索配置嵌入模型与向量服务。" };
    if (/记忆|memory/i.test(group)) return { icon: "memory", description: "管理事实卡检索与上下文容量。" };
    if (/存储|路径|storage|path/i.test(group)) return { icon: "storage", description: "配置本地数据路径。相对路径以项目目录为起点。" };
    if (group === "启动问候外观") return { icon: "chat", description: "开场白与聊天气泡使用同款卡片。颜色留空时跟随聊天气泡与主题，阴影和强调色共用聊天气泡设置；卡片随内容增高。" };
    if (/启动问候|开场|opening/i.test(group)) return { icon: "chat", description: "设置打开时的问候方式与内容。问候卡片从角色身后浮现，再逐字显示。" };
    if (group === "聊天气泡") return { icon: "chat", description: "调整桌边气泡的外观与显示速度。速度只影响桌宠文字，网页仍实时显示；标点处会稍作停顿。" };
    if (/桌宠|气泡|界面|UI|pet/i.test(group)) return { icon: "pet", description: "调整桌面角色、气泡与交互行为。" };
    return { icon: "settings", description: "调整本地服务的运行设置。" };
  };
  const appearanceGroupFor = (field) => {
    if (["PET_UI_FONT_FAMILY", "PET_UI_ANIMATIONS", "PET_CHAT_ORB_SIZE"].includes(field.key)) return "公共字体与对话小球";
    if (field.group === "聊天气泡") return "聊天气泡";
    if (field.group === "启动问候外观" || ["PET_OPENING_ANIMATIONS", "PET_OPENING_TYPEWRITER_MS", "PET_OPENING_DISMISS_MS"].includes(field.key)) return "开场白外观";
    if (["PET_HEIGHT", "PET_SLEEP_AFTER_MS", "PET_IDLE_INTERACTION_MS", "PET_OPENING_GREETING_ENABLED", "PET_OPENING_MODE", "PET_OPENING_GREETING_DELAY_MS"].includes(field.key)) return "伙伴的公共默认值";
    return null;
  };
  const settingsGroupFor = field => appearanceGroupFor(field) ? "appearance" : ["桌宠与窗口", "启动问候"].includes(field.group) ? "运行与连接" : field.group || "其他设置";
  function groups() { return [...new Set((settingsDraft?.fields || []).map(settingsGroupFor))].filter(group => group !== "appearance"); }
  function renderSettingsTabs() {
    const tabs = $("settings-tabs"); tabs.replaceChildren();
    [{ id: "appearance", label: "界面外观", icon: "appearance" }, { id: "character", label: "伙伴配置", icon: "character" }, { id: "voice", label: "语音模块", icon: "chat" }, ...groups().map((group) => ({ id: group, label: group, icon: groupInfo(group).icon }))].forEach((item) => { const button = document.createElement("button"); button.type = "button"; button.className = `settings-tab${settingsTab === item.id ? " active" : ""}`; button.dataset.tab = item.id; button.innerHTML = icon(item.icon); const label = document.createElement("span"); label.textContent = item.label; button.append(label); tabs.append(button); });
  }
  function fieldElement(field) {
    const wrapper = document.createElement("div"); wrapper.className = `setting-field${["path", "password"].includes(field.type) || /BASE_URL|PATH|PROMPT|DIR|GREETING/.test(field.key) ? " wide" : ""}${field.type === "checkbox" ? " checkbox-field" : ""}`;
    const label = document.createElement("label"); label.className = "setting-label"; label.htmlFor = `setting-${field.key}`; label.textContent = field.label || field.key;
    if (field.restart) { const tag = document.createElement("span"); tag.className = "restart-tag"; tag.textContent = "重启生效"; label.append(tag); }
    wrapper.append(label); let input;
    if (field.type === "select") { input = document.createElement("select"); (field.options || []).forEach((option) => { const node = document.createElement("option"); node.value = typeof option === "object" ? option.value : option; node.textContent = typeof option === "object" ? option.label : option; input.append(node); }); input.value = String(field.value ?? ""); }
    else if (field.type === "checkbox") {
      input = document.createElement("input"); input.type = "checkbox"; input.checked = field.value === true || ["true", "1", "yes"].includes(String(field.value).toLowerCase());
      const toggle = document.createElement("label"); toggle.className = "toggle-label"; const track = document.createElement("span"); track.className = "toggle-track"; const value = document.createElement("span"); value.textContent = input.checked ? "已开启" : "已关闭"; toggle.append(input, track, value); wrapper.append(toggle); input.addEventListener("change", () => { value.textContent = input.checked ? "已开启" : "已关闭"; });
    } else {
      input = document.createElement("input"); input.type = field.secret || field.type === "password" ? "password" : field.type === "number" ? "number" : field.type === "color" ? "color" : "text";
      input.value = field.secret ? "" : String(field.value ?? ""); if (field.min !== undefined) input.min = field.min; if (field.max !== undefined) input.max = field.max;
      if (field.type === "number") input.step = /TEMPERATURE|RATIO|THRESHOLD|MIN_SCORE/.test(field.key) || [field.value, field.min, field.max].some((value) => value !== undefined && value !== "" && !Number.isInteger(Number(value))) ? "any" : "1";
      if (field.secret) { input.placeholder = field.configured ? "已配置 · 留空保持当前值" : "尚未配置"; input.autocomplete = "new-password"; }
      else if (field.type === "path") input.placeholder = "相对路径或本地绝对路径";
    }
    input.id = `setting-${field.key}`; input.dataset.settingKey = field.key; if (field.type !== "checkbox") wrapper.append(input);
    const key = document.createElement("small"); key.className = "field-key"; key.textContent = field.key; wrapper.append(key);
    input.addEventListener("input", () => { field.value = field.type === "checkbox" ? input.checked : input.value; }); input.addEventListener("change", () => { field.value = field.type === "checkbox" ? input.checked : input.value; });
    return wrapper;
  }
  function characterField(label, key, value, type = "text", wide = false) {
    const wrapper = document.createElement("div"); wrapper.className = `setting-field${wide ? " wide" : ""}`; const labelNode = document.createElement("label"); labelNode.className = "setting-label"; labelNode.htmlFor = `character-setting-${key}`; labelNode.textContent = label;
    const character = settingsDraft.character;
    const input = document.createElement("input"); input.id = `character-setting-${key}`; input.type = type; input.value = value ?? ""; input.dataset.characterKey = key; input.addEventListener("input", () => { if (key.startsWith("animations.")) character.animations[key.slice(11)] = input.value; else character[key] = input.value; }); wrapper.append(labelNode, input); return wrapper;
  }
  function renderSettingsContent(resetScroll = false) {
    voiceSettings.dispose();
    companionSettings.rememberScroll();
    const content = $("settings-content"); const scrollTop = resetScroll ? 0 : content.scrollTop; content.classList.remove("companion-layout"); content.replaceChildren();
    if (settingsTab === "appearance") {
      content.innerHTML = '<h3 class="settings-section-title">让这里更像你的空间</h3><p class="settings-section-description">选择一个安静、适合长时间阅读的界面。切换会即时预览，保存后记住你的选择。</p><div class="theme-options"></div><div class="appearance-note"></div>';
      [{ theme: "rhine", title: "莱茵生命", description: "白色 · 炭灰 · 植物深绿" }, { theme: "codex", title: "Codex", description: "纯白 · 冷灰 · 安静的蓝" }].forEach((theme) => {
        const button = document.createElement("button"); button.type = "button"; button.className = `theme-option${settingsDraft.theme === theme.theme ? " selected" : ""}`; button.dataset.theme = theme.theme; button.setAttribute("aria-pressed", String(settingsDraft.theme === theme.theme)); button.innerHTML = `<div class="theme-mini ${theme.theme}"><span></span><i></i></div><strong>${theme.title}</strong><small>${theme.description}</small>`; content.querySelector(".theme-options").append(button);
      });
      content.querySelector(".appearance-note").innerHTML = `${icon("info")}<p>设置跟随本地工作区保存。网页与桌面角色共享同一份角色设定，模型与运行参数会在服务重启后生效。</p>`;
      ["公共字体与对话小球", "聊天气泡", "开场白外观", "伙伴的公共默认值"].forEach(group => {
        const section = document.createElement("details"); section.className = "appearance-group"; section.open = appearanceExpandedGroups.has(group);
        section.addEventListener("toggle", () => { if (section.isConnected) { if (section.open) appearanceExpandedGroups.add(group); else appearanceExpandedGroups.delete(group); } });
        const summary = document.createElement("summary"); summary.textContent = group; section.append(summary);
        const help = document.createElement("p"); help.className = "field-help"; help.textContent = group === "伙伴的公共默认值" ? "供选择“继承”的伙伴使用。旧版闲置睡觉与闲置互动时长也保留在这里；各伙伴的随机活动请到“行为与动作”配置。" : "所有伙伴共享。保存后更新桌面外观。";
        const fields = document.createElement("div"); fields.className = "setting-fields";
        settingsDraft.fields.filter(field => appearanceGroupFor(field) === group).forEach(field => fields.append(fieldElement(field)));
        section.append(help, fields); content.append(section);
      });
    } else if (settingsTab === "character") {
      companionSettings.render(content);
    } else if (settingsTab === "voice") {
      content.replaceChildren();
      voiceSettings.render(content);
    } else {
      const title = document.createElement("h3"); title.className = "settings-section-title"; title.textContent = settingsTab; const description = document.createElement("p"); description.className = "settings-section-description"; description.textContent = `${groupInfo(settingsTab).description} ${settingsTab === "聊天气泡" ? "保存后即时生效。" : "标有“重启生效”的参数需重启服务。"}`;
      const fields = document.createElement("div"); fields.className = "setting-fields"; (settingsDraft.fields || []).filter((field) => settingsGroupFor(field) === settingsTab).forEach((field) => fields.append(fieldElement(field))); content.append(title, description, fields);
    }
    content.scrollTop = scrollTop;
  }
  async function openSettings() {
    try { state.settings = await api("/api/settings"); settingsDraft = structuredClone(state.settings); settingsDraft.active_character ||= "muelsyse"; settingsDraft.character_profiles ||= { muelsyse: settingsDraft.character }; settingsDraft.character = structuredClone(settingsDraft.character_profiles[settingsDraft.active_character] || settingsDraft.character); settingsTab = "appearance"; companionSettings.reset(); originalTheme = state.settings.theme || "rhine"; settingsSaved = false; renderSettingsTabs(); renderSettingsContent(true); $("settings-dialog").showModal(); closeSidebar(); }
    catch (error) { toast(error.message, true); }
  }
  $("open-settings").addEventListener("click", openSettings);
  $("settings-tabs").addEventListener("click", (event) => { const button = event.target.closest("[data-tab]"); if (button) { settingsTab = button.dataset.tab; renderSettingsTabs(); renderSettingsContent(true); } });
  $("settings-content").addEventListener("click", (event) => {
    // html 也有 data-theme；只接受本容器里的主题按钮，避免普通点击重建表单。
    const button = event.target.closest("button.theme-option[data-theme]");
    if (!button || !event.currentTarget.contains(button) || !settingsDraft) return;
    settingsDraft.theme = button.dataset.theme;
    applyTheme(settingsDraft.theme);
    renderSettingsContent();
  });
  $("settings-dialog").addEventListener("close", () => { voiceSettings.dispose(); if (!settingsSaved) applyTheme(originalTheme); settingsDraft = null; });
  $("settings-form").addEventListener("submit", async (event) => {
    event.preventDefault(); if (saving || !settingsDraft) return; saving = true; $("save-settings").disabled = true; const values = {};
    if (settingsTab === "voice") {
      try { await voiceSettings.save(); } catch (error) { toast(error.message, true); }
      finally { saving = false; $("save-settings").disabled = false; }
      return;
    }
    settingsDraft.fields.forEach((field) => { if (!field.secret || String(field.value || "").trim()) values[field.key] = field.value; });
    try { companionSettings.validate(); settingsDraft.character_profiles[settingsDraft.active_character] = structuredClone(settingsDraft.character); const result = await api("/api/settings", { method: "POST", body: { values, theme: settingsDraft.theme, active_character: settingsDraft.active_character, character_profiles: settingsDraft.character_profiles } }); state.settings = result.settings || result; settingsSaved = true; applyTheme(state.settings.theme); renderCharacter(); renderMessages(true); $("settings-dialog").close(); toast(result.restart_required ? `设置已保存。${(result.restart_fields || []).join("、") || "运行参数"}需重启服务后生效。` : "设置已保存，界面与角色已更新。", false, result.restart_required ? 8500 : 4200); }
    catch (error) { toast(error.message, true); } finally { saving = false; $("save-settings").disabled = false; }
  });
  function updatePersonaCount() { $("persona-char-count").textContent = `${$("persona-editor").value.length.toLocaleString("zh-CN")} 字`; }
  $("persona-editor").addEventListener("input", updatePersonaCount); $("apply-persona").addEventListener("click", () => { if (!settingsDraft) return; settingsDraft.character.persona = $("persona-editor").value; if ($("persona-preview")) $("persona-preview").value = settingsDraft.character.persona; $("persona-dialog").close(); });
  async function importPersona(file) {
    if (!file || !settingsDraft) return; if (!/\.(md|txt|docx)$/i.test(file.name)) { toast("请选择 Markdown、TXT 或 DOCX 文件。", true); return; }
    if (file.size > 1024 * 1024) { toast("角色文件过大，请使用 1 MB 以内的文件。", true); return; }
    const ownerDraft = settingsDraft, owner = settingsDraft.active_character;
    const button = $("import-persona"); if (button) { button.disabled = true; button.textContent = "导入中…"; }
    try {
      const contentBase64 = await new Promise((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(",")[1]); reader.onerror = reject; reader.readAsDataURL(file); });
      const result = await api("/api/persona/import", { method: "POST", body: { filename: file.name, content_base64: contentBase64 } });
      if (settingsDraft !== ownerDraft) return;
      const persona = result.text ?? result.persona ?? "";
      settingsDraft.character_profiles[owner].persona = persona;
      if (settingsDraft.active_character === owner) { settingsDraft.character.persona = persona; if ($("persona-preview")) $("persona-preview").value = persona; }
      toast(`已导入 ${file.name}，保存设置后生效。`);
    }
    catch (error) { toast(error.message || "文件导入失败", true); } finally { if (button?.isConnected) { button.disabled = false; button.innerHTML = `${icon("upload")} 导入文件`; } }
  }
  $("open-memory").addEventListener("click", async () => {
    if (!state.activeId) return;
    try {
      const payload = await api(`/api/sessions/${encodeURIComponent(state.activeId)}`);
      const questions = (payload.messages || []).filter(m => m.role === '你');
      const body = $("memory-content"); body.replaceChildren();
      for (const message of questions.slice(-2)) {
        const p = document.createElement('p'); p.textContent = message.text.slice(0, 200); body.append(p);
      }
      if (!questions.length) body.textContent = '这段会话还没有用户话题。';
      $("memory-meta").textContent = '最近两条用户原话摘录；完整原文请查看聊天记录。';
      $("memory-dialog").showModal();
    }
    catch (error) { toast(error.message, true); }
  });
  async function bootstrap() {
    try {
      // 气泡所属会话可能不是网页目前选择的会话，先按链接恢复，再取完整快照。
      const requested = initialSessionLinkPending ? new URLSearchParams(location.search).get("session") : null;
      if (requested) {
        try {
          if (requested.length > 128) throw new Error("会话链接无效，已恢复当前会话。");
          await api(`/api/sessions/${encodeURIComponent(requested)}`, { method: "PATCH", body: { active: true } });
        } catch (error) { toast(error.message || "会话链接已失效，已恢复当前会话。", true); }
      }
      const payload = await api("/api/state"); acceptState(payload); initialSessionLinkPending = false;
      setConnection(true); connectEvents();
      if (location.hash === "#settings" && !$("settings-dialog").open) await openSettings();
    }
    catch (error) { setConnection(false); $("session-list").innerHTML = '<div class="empty-list">暂时无法连接本地服务。<br>服务恢复后会自动重试。</div>'; $("composer-status").textContent = error.message; setTimeout(bootstrap, 3500); }
  }
  // 独立网页服务与桌宠没有共享 SSE；空闲时校对落库历史，不打断流式回答。
  async function syncStoredHistory() {
    // 工作台有自己的轻量刷新链路。聊天被隐藏时不再争抢完整状态快照和主线程。
    if (syncingHistory || !state.connected || submitting || switchingSession || creatingSession || document.hidden || $("app").classList.contains("workbench-active")) return;
    syncingHistory = true;
    const token = loadingSession, cursor = state.cursor, revision = catalogRevision;
    try {
      if (state.busy || sideState.busy) { await refreshCatalog(); return; }
      const payload = await api("/api/state");
      if (token !== loadingSession || cursor !== state.cursor || revision !== catalogRevision || state.busy || submitting || switchingSession || creatingSession || $("app").classList.contains("workbench-active")) return;
      const stored = (payload.messages || []).map(normalMessage);
      const conversationChanged = payload.active_session_id !== state.activeId || JSON.stringify(stored) !== JSON.stringify(state.messages);
      const catalogChanged = JSON.stringify(payload.sessions) !== JSON.stringify(state.sessions) || JSON.stringify(payload.projects || []) !== JSON.stringify(state.projects);
      if (conversationChanged) acceptState(payload, payload.active_session_id === state.activeId);
      else { if (catalogChanged) acceptCatalog(payload); if (Array.isArray(payload.queued_inputs) && acceptInputs(payload.queued_inputs)) updateBusy(); refreshStudyChoices(); }
    } catch { /* 下一轮重试；连接状态由 SSE 管理。 */ }
    finally { syncingHistory = false; }
  }
  setInterval(syncStoredHistory, 2000);
  window.addEventListener("pet-app-page-changed", (event) => {
    // 隐藏期间跳过的更新在返回聊天页时立即补一次，不必等待下一轮定时器。
    if (event.detail?.page === "chat") syncStoredHistory();
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) syncStoredHistory(); });
  updateBusy(); bootstrap();
})();
