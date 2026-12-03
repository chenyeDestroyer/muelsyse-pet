/* 语音设置使用独立草稿；密钥不会混进普通角色设置或全局状态广播。 */
(() => {
  'use strict';
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const button = (text, className = 'button secondary') => {
    const node = el('button', className, text); node.type = 'button'; return node;
  };
  const option = (value, label) => { const node = el('option', '', label); node.value = value; return node; };
  const uid = prefix => `${prefix}-${globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`}`;
  const symbols = {
    wave: '<path d="M3 7v4M6 4v10M9 2v14M12 5v8M15 7v4"/>',
    mic: '<rect x="6" y="2" width="6" height="9" rx="3"/><path d="M3 8a6 6 0 0 0 12 0M9 14v3M6 17h6"/>',
    eye: '<path d="M1 9s3-5 8-5 8 5 8 5-3 5-8 5-8-5-8-5Z"/><circle cx="9" cy="9" r="2"/>',
    eyeOff: '<path d="m2 2 14 14M7 4.3A9 9 0 0 1 9 4c5 0 8 5 8 5a12 12 0 0 1-2.5 2.8M4 5.5A13 13 0 0 0 1 9s3 5 8 5a9 9 0 0 0 3.5-.7"/>',
    plus: '<path d="M9 3v12M3 9h12"/>',
  };
  const svg = name => `<svg viewBox="0 0 18 18" aria-hidden="true">${symbols[name] || symbols.wave}</svg>`;
  function httpAddress(value, label, optional = false) {
    if (!value && optional) return;
    try {
      const parsed = new URL(value);
      if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) throw Error();
    } catch { throw Error(`${label}需要填写完整的 http:// 或 https:// 地址。`); }
  }

  window.PetVoiceSettings = class {
    constructor({api, toast, icon}) {
      Object.assign(this, {api, toast, icon});
      this.data = null; this.kind = 'tts'; this.selected = {tts: '', asr: ''};
      this.epoch = 0; this.dirty = false; this.busy = false; this.savedIds = new Set();
    }
    dispose() { this.epoch++; this.root = null; }
    alive(epoch, root) { return epoch === this.epoch && root === this.root && root.isConnected; }
    providers(kind = this.kind) { return this.data?.[`${kind}_providers`] || []; }
    current() { return this.providers().find(item => item.id === this.selected[this.kind]); }
    markDirty() { this.dirty = true; this.toolbar(); }

    async render(container) {
      const epoch = ++this.epoch;
      const root = this.root = el('section', 'voice-settings');
      container.replaceChildren(root);
      root.append(el('p', 'voice-loading', '正在读取语音配置…'));
      try {
        if (!this.data) {
          const response = await this.api('/api/voice/settings');
          if (!this.alive(epoch, root)) return;
          this.accept(response.settings || response);
        }
        if (!this.alive(epoch, root)) return;
        this.paint();
      } catch (error) {
        if (!this.alive(epoch, root)) return;
        root.replaceChildren(el('p', 'voice-error', error.message || '语音设置暂时无法读取。'));
        const retry = button('重新读取'); retry.addEventListener('click', () => this.render(container)); root.append(retry);
      }
    }
    accept(data) {
      this.data = structuredClone(data);
      this.data.tts_providers ||= []; this.data.asr_providers ||= [];
      this.data.voice_waveform_style ??= 'pill';
      this.savedIds = new Set([...this.data.tts_providers, ...this.data.asr_providers].map(item => item.id));
      // 服务端返回的永远是空字符串；即使未来接口误带密钥，也不回填到输入框。
      for (const item of [...this.data.tts_providers, ...this.data.asr_providers]) item.api_key = '';
      for (const kind of ['tts', 'asr']) {
        if (!this.providers(kind).some(item => item.id === this.selected[kind]))
          this.selected[kind] = this.data[`active_${kind}`] || this.providers(kind)[0]?.id || '';
      }
      this.dirty = false;
    }
    paint() {
      const root = this.root; if (!root?.isConnected) return;
      root.replaceChildren();
      const heading = el('div', 'voice-page-heading');
      const title = el('div'); title.append(el('small', 'technical', 'VOICE / LOCAL COMPANION'), el('h3', '', '让声音加入陪伴'));
      heading.append(title, el('span', 'voice-state-label', '独立配置 · 保存后生效'));
      root.append(heading);
      this.globals = el('section', 'voice-global'); root.append(this.globals); this.paintGlobals();
      const tabs = el('div', 'voice-kind-tabs'); tabs.setAttribute('role', 'tablist');
      for (const [kind, label, symbol] of [['tts', '语音合成 TTS', 'wave'], ['asr', '语音识别 ASR', 'mic']]) {
        const tab = button('', `voice-kind-tab${kind === this.kind ? ' active' : ''}`);
        tab.innerHTML = svg(symbol); tab.append(el('span', '', label)); tab.dataset.voiceKind = kind;
        tab.setAttribute('role', 'tab'); tab.setAttribute('aria-selected', String(kind === this.kind));
        tab.addEventListener('click', () => { this.kind = kind; this.paint(); }); tabs.append(tab);
      }
      root.append(tabs);
      const workspace = el('div', 'voice-provider-workspace');
      this.list = el('aside', 'voice-provider-list'); this.details = el('section', 'voice-provider-details');
      workspace.append(this.list, this.details); root.append(workspace);
      this.error = el('p', 'voice-form-error'); this.error.setAttribute('role', 'alert'); this.error.hidden = true; root.append(this.error);
      const footer = el('div', 'voice-save-row'); this.saveStatus = el('span', 'voice-save-status', '语音配置单独保存。');
      this.saveButton = button('保存语音配置', 'button primary'); this.saveButton.dataset.voiceAction = 'save';
      this.saveButton.addEventListener('click', () => this.ownSave()); footer.append(this.saveStatus, this.saveButton); root.append(footer);
      this.paintProviders(); this.toolbar();
    }
    paintGlobals() {
      this.globals.replaceChildren();
      const title = el('div', 'voice-global-title'); title.append(el('strong', '', '当前使用的声音'), el('small', '', '语音通话会朗读回答；文字聊天可单独开启朗读。'));
      this.globals.append(title);
      const picks = el('div', 'voice-active-selectors');
      for (const [kind, label] of [['tts', '回答声音'], ['asr', '识别服务']]) {
        const wrap = el('label', 'voice-active-field'); wrap.append(el('span', '', label));
        const select = el('select'); select.dataset.voiceActive = kind;
        select.append(option('', '暂不使用'));
        for (const item of this.providers(kind)) select.append(option(item.id, `${item.name || item.id}${item.enabled ? '' : ' · 未启用'}`));
        select.value = this.data[`active_${kind}`] || '';
        select.addEventListener('change', () => { this.data[`active_${kind}`] = select.value; this.markDirty(); });
        wrap.append(select); picks.append(wrap);
      }
      this.globals.append(picks);
      const auto = this.toggle('朗读文字聊天回答', Boolean(this.data.auto_speak), value => { this.data.auto_speak = value; this.markDirty(); });
      auto.classList.add('voice-auto-speak'); this.globals.append(auto);
      const appearance = this.field(this.data, 'voice_waveform_style', '实时语音波形外观', 'select', {
        choices: [['pill', '条状边框'], ['bare', '无边框']], help: '保存即生效。',
      });
      appearance.classList.add('voice-waveform-appearance'); this.globals.append(appearance);
      const advanced = el('details', 'voice-call-advanced'); advanced.append(el('summary', '', '音量、麦克风与说话节奏'));
      const fields = el('div', 'voice-field-grid');
      const globals = [
        ['output_volume', '播放音量', 'number', {min: 0, max: 100, step: 1}],
        ['voice_orb_size', '语音小球大小', 'number', {min: 24, max: 64, step: 1}],
        ['silence_ms', '停顿多久视为说完（毫秒）', 'number', {min: 300, max: 5000, step: 100}],
        ['vad_threshold', '声音检测阈值', 'number', {min: 0.001, max: 0.5, step: 0.001}],
        ['max_record_seconds', '单次录音上限（秒）', 'number', {min: 5, max: 60, step: 1}],
        ['input_device', '麦克风设备（留空自动选择）', 'text', {wide: true}],
      ];
      for (const [key, label, type, options] of globals) fields.append(this.field(this.data, key, label, type, options));
      advanced.append(fields, el('p', 'voice-help', '第一版会在播放回答时暂停收听，防止把桌宠自己的声音再次识别成问题。'));
      this.globals.append(advanced);
    }
    paintProviders() {
      this.list.replaceChildren();
      const head = el('div', 'voice-list-heading'); head.append(el('strong', '', '模型提供商'));
      const add = button('', 'voice-add-provider'); add.innerHTML = svg('plus'); add.append(el('span', '', '新增'));
      add.dataset.voiceAction = 'add'; add.addEventListener('click', () => this.addProvider()); head.append(add); this.list.append(head);
      for (const provider of this.providers()) {
        const item = button('', `voice-provider-item${provider.id === this.selected[this.kind] ? ' selected' : ''}`);
        item.dataset.voiceProvider = provider.id;
        const symbol = el('span', 'voice-provider-symbol'); symbol.innerHTML = svg(this.kind === 'tts' ? 'wave' : 'mic');
        const text = el('span', 'voice-provider-caption'); text.append(el('strong', '', provider.name || provider.id), el('small', '', provider.base_url || '尚未填写地址'));
        const dot = el('i', `voice-provider-dot${provider.enabled ? ' enabled' : ''}`); dot.title = provider.enabled ? '已启用' : '未启用';
        item.append(symbol, text, dot);
        item.addEventListener('click', () => { this.selected[this.kind] = provider.id; this.paintProviders(); }); this.list.append(item);
      }
      if (!this.providers().length) this.list.append(el('p', 'voice-empty-list', '添加一个服务，开始配置声音。'));
      this.paintDetails();
    }
    addProvider() {
      if (this.busy) return;
      let n = 1; const names = new Set(this.providers().map(item => item.name));
      while (names.has(`${this.kind === 'tts' ? 'GSV 声音' : '识别服务'} ${n}`)) n++;
      const common = {id: uid(this.kind), name: `${this.kind === 'tts' ? 'GSV 声音' : '识别服务'} ${n}`,
        kind: this.kind === 'tts' ? 'gsv' : 'openai_asr', enabled: false, timeout: 60, api_key: '', api_key_configured: false};
      const provider = this.kind === 'tts' ? {...common, base_url: 'http://127.0.0.1:9880', gpt_weights: '', sovits_weights: '',
        ref_audio_path: '', prompt_text: '', prompt_lang: 'zh', text_lang: 'zh', aux_ref_audio_paths: [],
        top_k: 5, top_p: 1, temperature: 1, text_split_method: 'cut2', batch_size: 1, batch_threshold: 0.75,
        split_bucket: true, speed_factor: 1, fragment_interval: 0.3, seed: -1, parallel_infer: true, repetition_penalty: 1.35}
        : {...common, base_url: 'https://api.siliconflow.cn/v1', model: 'Qwen/Qwen3-ASR-1.7B', proxy: '', language: 'zh'};
      this.providers().push(provider); this.selected[this.kind] = provider.id; this.markDirty();
      this.paintGlobals(); this.paintProviders(); this.details.querySelector('[data-voice-field="name"]')?.focus();
    }
    paintDetails() {
      this.details.replaceChildren(); this.testButton = null; this.clearKeyButton = null;
      const provider = this.current();
      if (!provider) { this.details.append(el('div', 'voice-empty-detail', '选择左侧服务，或点击「新增」。')); return; }
      const header = el('div', 'voice-detail-header');
      const title = el('div'); title.append(el('h4', '', provider.name || provider.id), el('small', '', this.kind === 'tts' ? 'GPT-SoVITS / 本地语音合成' : 'OpenAI 兼容 / 语音转文字'));
      this.testButton = button('测试连接', 'voice-test-button'); this.testButton.dataset.voiceAction = 'test';
      this.testButton.addEventListener('click', () => this.testProvider()); header.append(title, this.testButton); this.details.append(header);
      const core = el('div', 'voice-field-grid');
      core.append(this.field(provider, 'name', '显示名称', 'text', {wide: true}));
      const enabled = this.toggle('启用此服务', Boolean(provider.enabled), value => { provider.enabled = value; this.markDirty(); this.paintGlobals(); });
      enabled.classList.add('voice-provider-enabled'); core.append(enabled);
      core.append(this.field(provider, 'base_url', 'API Base URL', 'url', {wide: true, required: true}),
                  this.field(provider, 'timeout', '超时时间（秒）', 'number', {min: 2, max: 300, step: 1}));
      this.details.append(core);
      if (this.kind === 'tts') this.ttsFields(provider);
      else this.asrFields(provider);
      const footer = el('div', 'voice-detail-footer'); footer.append(el('small', '', `服务 ID · ${provider.id}`));
      const remove = button('删除此服务', 'voice-delete-provider'); remove.dataset.voiceAction = 'delete';
      remove.addEventListener('click', () => {
        if (this.busy) return;
        const items = this.providers(), index = items.findIndex(item => item.id === provider.id);
        if (index < 0) return;
        items.splice(index, 1); if (this.data[`active_${this.kind}`] === provider.id) this.data[`active_${this.kind}`] = '';
        this.selected[this.kind] = items[0]?.id || ''; this.markDirty(); this.paintGlobals(); this.paintProviders();
      }); footer.append(remove); this.details.append(footer); this.toolbar();
    }
    ttsFields(provider) {
      const weights = el('div', 'voice-field-grid');
      weights.append(this.field(provider, 'gpt_weights', 'GPT 模型文件路径', 'text', {wide: true, help: '.ckpt 文件的绝对路径；留空使用服务当前模型。'}),
        this.field(provider, 'sovits_weights', 'SoVITS 模型文件路径', 'text', {wide: true, help: '.pth 文件的绝对路径；不要给路径加引号。'}));
      this.details.append(weights);
      const reference = el('section', 'voice-reference'); reference.append(el('h5', '', '参考声音'), el('p', 'voice-help', '声音由参考音频与模型决定，与桌宠的动画包分别配置。'));
      const fields = el('div', 'voice-field-grid');
      fields.append(this.field(provider, 'ref_audio_path', '参考音频文件路径', 'text', {wide: true, required: true}),
        this.field(provider, 'prompt_text', '参考音频文本', 'textarea', {wide: true, required: true, help: '填写这段参考音频中实际说出的内容。'}),
        this.field(provider, 'prompt_lang', '参考音频语言', 'select', {choices: [['zh', '中文'], ['all_zh', '纯中文'], ['en', '英文'], ['ja', '日文'], ['auto', '自动']]}),
        this.field(provider, 'text_lang', '回答文本语言', 'select', {choices: [['zh', '中文'], ['all_zh', '纯中文'], ['en', '英文'], ['ja', '日文'], ['auto', '自动']]}),
        this.field(provider, 'aux_ref_audio_paths', '辅助参考音频路径', 'textarea', {wide: true, array: true, help: '可选，每行一个音频文件的绝对路径。'}));
      reference.append(fields); this.details.append(reference);
      const advanced = el('details', 'voice-advanced'); advanced.append(el('summary', '', 'GPT-SoVITS 合成参数'));
      const params = el('div', 'voice-field-grid');
      for (const [key, label, min, max, step] of [
        ['top_k', 'Top K', 1, 100, 1], ['top_p', 'Top P', 0.01, 1, 0.01], ['temperature', '温度', 0.01, 2, 0.01],
        ['speed_factor', '语速', 0.25, 4, 0.05], ['batch_size', '批次大小', 1, 32, 1], ['batch_threshold', '批次阈值', 0.01, 1, 0.01],
        ['fragment_interval', '片段间隔（秒）', 0, 5, 0.05], ['seed', '随机种子（-1 为随机）', -1, 2147483647, 1],
        ['repetition_penalty', '重复惩罚', 0.5, 3, 0.05],
      ]) params.append(this.field(provider, key, label, 'number', {min, max, step}));
      params.append(this.field(provider, 'text_split_method', '服务端文本切分', 'select', {choices: [['cut0', '不切分'], ['cut1', '四句一切'], ['cut2', '约 50 字'], ['cut3', '中文句号'], ['cut4', '英文句号'], ['cut5', '标点符号']]}));
      params.append(this.toggle('按长度分桶', provider.split_bucket !== false, value => { provider.split_bucket = value; this.markDirty(); }),
        this.toggle('并行推理', provider.parallel_infer !== false, value => { provider.parallel_infer = value; this.markDirty(); }));
      advanced.append(params, el('p', 'voice-help', '桌宠会按句子交给 GSV，并依次播放返回音频；文字显示可以快于语音。'));
      this.details.append(advanced);
    }
    asrFields(provider) {
      const fields = el('div', 'voice-field-grid');
      fields.append(this.field(provider, 'model', '模型 ID', 'text', {wide: true, required: true, help: '例如 Qwen/Qwen3-ASR-1.7B；模型名填写在这里。'}),
        this.passwordField(provider),
        this.field(provider, 'proxy', '代理地址', 'url', {wide: true, help: '可选，例如 http://127.0.0.1:7890。不要把模型名填写在这里。'}),
        this.field(provider, 'language', '识别语言', 'select', {choices: [['zh', '中文'], ['en', '英文'], ['ja', '日文'], ['', '自动']]}));
      this.details.append(fields, el('p', 'voice-help', '麦克风录音发送给这个服务，返回的文字再进入正常的 Agent 对话流程。连接测试使用 GSV 生成的短音频，不会自动录制麦克风。'));
    }
    field(owner, key, label, type = 'text', opts = {}) {
      const wrapper = el('label', `voice-field${opts.wide ? ' wide' : ''}`);
      const caption = el('span', 'voice-field-label', label); if (opts.required) caption.append(el('small', 'voice-required', '启用时必填'));
      wrapper.append(caption);
      let input;
      if (type === 'select') {
        input = el('select'); for (const [value, text] of opts.choices || []) input.append(option(value, text));
      } else if (type === 'textarea') { input = el('textarea'); input.rows = 3; }
      else { input = el('input'); input.type = type; }
      input.dataset.voiceField = key;
      input.value = opts.array ? (owner[key] || []).join('\n') : String(owner[key] ?? '');
      for (const attr of ['min', 'max', 'step']) if (opts[attr] !== undefined) input[attr] = opts[attr];
      input.addEventListener(type === 'select' ? 'change' : 'input', () => {
        owner[key] = opts.array ? input.value.split(/\r?\n/).map(item => item.trim()).filter(Boolean)
          : type === 'number' ? (input.value === '' ? '' : Number(input.value)) : input.value;
        if (key === 'prompt_text') owner[key] = input.value.replace(/\s+/g, ' ').trim();
        this.markDirty();
      }); wrapper.append(input);
      if (opts.help) wrapper.append(el('small', 'voice-help', opts.help)); return wrapper;
    }
    passwordField(provider) {
      const wrapper = el('label', 'voice-field wide'); wrapper.append(el('span', 'voice-field-label', 'API Key'));
      const row = el('div', 'voice-secret-control'), input = el('input'); input.type = 'password'; input.autocomplete = 'new-password'; input.spellcheck = false;
      input.dataset.voiceField = 'api_key'; input.value = provider.api_key || '';
      input.placeholder = provider.api_key_configured ? '已设置 · 留空保留当前密钥' : '填写服务密钥';
      input.addEventListener('input', () => { provider.api_key = input.value; this.markDirty(); });
      const reveal = button('', 'voice-secret-reveal'); reveal.innerHTML = svg('eye'); reveal.setAttribute('aria-label', '显示输入的密钥'); reveal.setAttribute('aria-pressed', 'false');
      reveal.addEventListener('click', () => {
        const show = input.type === 'password'; input.type = show ? 'text' : 'password'; reveal.innerHTML = svg(show ? 'eyeOff' : 'eye');
        reveal.setAttribute('aria-label', show ? '隐藏输入的密钥' : '显示输入的密钥'); reveal.setAttribute('aria-pressed', String(show)); input.focus();
      }); row.append(input, reveal); wrapper.append(row, el('small', 'voice-help', '已保存的密钥不会回填或广播；这里只能查看你本次输入的新值。'));
      if (provider.api_key_configured) {
        this.clearKeyButton = button('清除已保存密钥', 'voice-clear-key');
        this.clearKeyButton.addEventListener('click', () => this.clearKey(provider)); wrapper.append(this.clearKeyButton);
      }
      return wrapper;
    }
    toggle(label, checked, onChange) {
      const wrapper = el('label', 'voice-toggle'); const input = el('input'); input.type = 'checkbox'; input.checked = checked;
      const track = el('span', 'voice-switch'); const text = el('span', '', label);
      input.addEventListener('change', () => onChange(input.checked)); wrapper.append(input, track, text); return wrapper;
    }
    toolbar() {
      // 请求期间冻结表单，避免返回的保存结果覆盖用户刚刚输入的新字段。
      this.root?.querySelectorAll('input,textarea,select,button').forEach(control => {
        if (this.busy) {
          if (!('voiceWasDisabled' in control.dataset)) control.dataset.voiceWasDisabled = String(control.disabled);
          control.disabled = true;
        } else if ('voiceWasDisabled' in control.dataset) {
          control.disabled = control.dataset.voiceWasDisabled === 'true'; delete control.dataset.voiceWasDisabled;
        }
      });
      if (this.saveButton) { this.saveButton.disabled = this.busy; this.saveButton.textContent = this.busy ? '正在处理…' : '保存语音配置'; }
      if (this.saveStatus) this.saveStatus.textContent = this.dirty ? '有未保存的修改' : '语音配置单独保存。';
      if (this.testButton) {
        this.testButton.disabled = this.busy || this.dirty || !this.savedIds.has(this.current()?.id);
        this.testButton.title = this.dirty ? '请先保存修改，再测试新的配置' : '使用已保存配置测试，不会打开播放器';
      }
      if (this.clearKeyButton) this.clearKeyButton.disabled = this.busy || this.dirty;
    }
    validate() {
      if (!['pill', 'bare'].includes(this.data.voice_waveform_style)) throw Error('语音波形外观请选择条状边框或无边框。');
      for (const kind of ['tts', 'asr']) for (const provider of this.providers(kind)) {
        if (!provider.enabled) continue;
        const name = provider.name || provider.id;
        httpAddress(provider.base_url, `${name} 的接口地址`);
        if (kind === 'tts') {
          if (!provider.ref_audio_path?.trim()) throw Error(`${name}：请填写参考音频文件路径。`);
          if (!provider.prompt_text?.trim()) throw Error(`${name}：请填写参考音频文本。`);
        } else {
          if (!provider.model?.trim()) throw Error(`${name}：请填写模型 ID。`);
          httpAddress(provider.proxy, `${name} 的代理地址`, true);
          const remote = !['localhost', '127.0.0.1', '[::1]'].includes(new URL(provider.base_url).hostname);
          if (remote && !provider.api_key?.trim() && !provider.api_key_configured) throw Error(`${name}：请填写 API Key。`);
        }
        for (const key of ['timeout', ...(kind === 'tts' ? ['top_k', 'top_p', 'temperature', 'speed_factor', 'batch_size', 'batch_threshold', 'fragment_interval', 'seed', 'repetition_penalty'] : [])]) {
          if (provider[key] === '' || !Number.isFinite(Number(provider[key]))) throw Error(`${name}：${key} 需要填写有效数字。`);
        }
      }
      for (const kind of ['tts', 'asr']) {
        const active = this.data[`active_${kind}`];
        if (active && !this.providers(kind).some(item => item.id === active && item.enabled)) throw Error(`当前${kind === 'tts' ? '回答声音' : '识别服务'}尚未启用，请启用它或选择「暂不使用」。`);
      }
    }
    async save() { return this.ownSave(); }
    async ownSave() {
      if (this.busy || !this.data) return false;
      const epoch = this.epoch, root = this.root;
      try {
        this.validate(); this.error.hidden = true; this.busy = true; this.toolbar();
        const result = await this.api('/api/voice/settings', {method: 'POST', body: structuredClone(this.data)});
        if (!this.alive(epoch, root)) return false;
        this.accept(result.settings || result); this.paint();
        this.toast(result.restart_required ? '语音配置已保存，需重启后使用。' : '语音配置已保存。');
        return true;
      } catch (error) {
        if (this.alive(epoch, root)) { this.error.textContent = error.message || '语音配置保存失败。'; this.error.hidden = false; this.error.scrollIntoView({block: 'nearest'}); }
        return false;
      } finally { this.busy = false; if (this.alive(epoch, root)) this.toolbar(); }
    }
    async testProvider() {
      const provider = this.current(); if (!provider || this.busy || this.dirty) return;
      const epoch = this.epoch, root = this.root; this.busy = true; this.toolbar();
      try {
        const result = await this.api('/api/voice/test', {method: 'POST', body: {kind: this.kind, provider_id: provider.id, text: '你好，今天想一起学习什么？'}});
        if (this.alive(epoch, root)) this.toast(result.recognition_verified === false ? (result.message || '接口已连通，尚未验证实际识别。')
          : result.ok ? '测试成功，语音服务已连接。' : '测试未完成，请检查语音配置。', !result.ok);
      } catch (error) { if (this.alive(epoch, root)) this.toast(error.message || '语音服务测试失败。', true); }
      finally { this.busy = false; if (this.alive(epoch, root)) this.toolbar(); }
    }
    async clearKey(provider) {
      if (this.busy || this.dirty) return;
      const epoch = this.epoch, root = this.root; this.busy = true; this.toolbar();
      try {
        const response = await this.api('/api/voice/settings/clear-key', {method: 'POST', body: {kind: this.kind, provider_id: provider.id}});
        if (this.alive(epoch, root)) { this.accept(response.settings || response); this.paint(); this.toast('已清除保存的密钥。'); }
      } catch (error) { if (this.alive(epoch, root)) this.toast(error.message || '清除密钥失败。', true); }
      finally { this.busy = false; if (this.alive(epoch, root)) this.toolbar(); }
    }
  };

  window.PetVoiceAssets = class {
    constructor({api, toast, draft}) {
      Object.assign(this, {api, toast, draft}); this.mappingEpoch = 0; this.trackCache = new Map();
      this.downloadBusy = false; this.probe = null; this.downloadTask = null;
    }
    async renderMappings(container) {
      const epoch = ++this.mappingEpoch, draft = this.draft(); if (!draft?.character) return;
      const character = draft.character, root = el('section', 'voice-action-mappings'); container.append(root);
      const heading = el('div', 'voice-mapping-heading'); heading.append(el('h4', '', '动作触发的角色语音'));
      const download = button('获取角色语音', 'asset-prts-button'); download.addEventListener('click', () => this.openDownload(character.name)); heading.append(download);
      root.append(heading, el('p', 'voice-help', '语音包与动画包独立。只有切换到对应状态时播放一次；朗读模型回答期间会暂停动作语音。'));
      const grid = el('div', 'voice-mapping-grid'); root.append(grid);
      const alive = () => epoch === this.mappingEpoch && root.isConnected && this.draft() === draft && draft.character === character;
      try {
        const response = await this.api('/api/voice/packs'); if (!alive()) return;
        const packs = Array.isArray(response) ? response : response.packs || [];
        character.voice_map ||= {};
        for (const [state, label] of [['idle', '待机时'], ['thinking', '思考时'], ['speaking', '说话时'], ['touch', '点击时'], ['move', '拖动时'], ['sleep', '闲置睡觉时']]) {
          const current = character.voice_map[state] || {}, row = el('div', 'voice-mapping-row');
          row.append(el('strong', '', label));
          const pack = el('select'), track = el('select'); pack.dataset.voiceStatePack = state; track.dataset.voiceStateTrack = state;
          pack.setAttribute('aria-label', `${label}语音包`); track.setAttribute('aria-label', `${label}语音`);
          pack.append(option('', '不触发语音'));
          for (const item of packs) pack.append(option(item.id, item.label || item.id));
          const initialPack = current.pack_id || current.pack || '', initialTrack = current.track_id || current.track || '';
          if (initialPack && !packs.some(item => item.id === initialPack)) pack.append(option(initialPack, `${initialPack} · 尚未安装`));
          pack.value = initialPack; row.append(pack, track); grid.append(row);
          let request = 0;
          const loadTracks = async wanted => {
            const serial = ++request, packId = pack.value; track.replaceChildren(option('', packId ? '正在读取语音…' : '先选择语音包')); track.disabled = true;
            if (!packId) return;
            try {
              let data = this.trackCache.get(packId);
              if (!data) { data = await this.api(`/api/voice/tracks?pack=${encodeURIComponent(packId)}`); this.trackCache.set(packId, data); }
              if (!alive() || request !== serial || pack.value !== packId) return;
              track.replaceChildren(option('', '选择具体语音'));
              for (const item of data.tracks || []) track.append(option(item.id, item.title || item.id));
              if (wanted && !(data.tracks || []).some(item => item.id === wanted)) track.append(option(wanted, `${wanted} · 尚未下载`));
              track.value = wanted || ''; track.disabled = false;
            } catch (error) { if (alive() && request === serial) { track.replaceChildren(option('', '读取失败，请重新选择')); row.append(el('small', 'voice-error', error.message)); } }
          };
          // An explicit empty mapping clears the saved value; an omitted key preserves it.
          pack.addEventListener('change', () => { character.voice_map[state] = {}; loadTracks(''); });
          track.addEventListener('change', () => {
            if (pack.value && track.value) character.voice_map[state] = {pack_id: pack.value, track_id: track.value};
            else character.voice_map[state] = {};
          }); loadTracks(initialTrack);
        }
        if (!packs.length) root.append(el('p', 'voice-help', '尚未安装语音包。下载后重新打开角色设置即可选择。'));
      } catch (error) { if (alive()) root.append(el('p', 'voice-error', error.message || '语音包暂时无法读取。')); }
    }
    makeDialog() {
      const dialog = this.dialog = el('dialog', 'voice-download-dialog');
      const header = el('div', 'voice-download-heading'); const title = el('div');
      title.append(el('small', 'technical', 'PRTS / VOICE ARCHIVE'), el('h3', '', '获取角色语音'));
      const close = button('×', 'voice-dialog-close'); close.setAttribute('aria-label', '关闭语音下载'); close.addEventListener('click', () => dialog.close()); header.append(title, close); dialog.append(header);
      const body = el('div', 'voice-download-body');
      const label = el('label', 'voice-field'); label.append(el('span', 'voice-field-label', '干员名称'));
      this.operatorInput = el('input'); this.operatorInput.placeholder = '输入正确的中文干员名称'; this.operatorInput.autocomplete = 'off'; label.append(this.operatorInput);
      this.readButton = button('读取可下载语音', 'button secondary'); this.readButton.addEventListener('click', () => this.readVoices());
      const readRow = el('div', 'voice-download-read'); readRow.append(label, this.readButton); body.append(readRow);
      body.append(el('p', 'voice-help', '先选择中文、日文或英文，再展开选择具体语音。时装专属语音会单独列出。'));
      this.downloadStatus = el('p', 'voice-download-status'); this.downloadStatus.setAttribute('role', 'status');
      this.progress = el('progress'); this.progress.max = 100; this.progress.value = 0; this.progress.hidden = true; this.progress.setAttribute('aria-label', '语音下载进度');
      this.languageList = el('div', 'voice-language-list'); body.append(this.downloadStatus, this.progress, this.languageList); dialog.append(body);
      const footer = el('div', 'voice-download-footer'); this.cancelTask = button('取消任务', 'button secondary'); this.cancelTask.hidden = true;
      this.cancelTask.addEventListener('click', async () => {
        if (!this.downloadTask) return;
        try { await this.api(`/api/voice/assets/${encodeURIComponent(this.downloadTask)}/cancel`, {method: 'POST', body: {}}); }
        catch (error) { this.toast(error.message, true); }
      });
      this.downloadButton = button('下载所选语音', 'button primary'); this.downloadButton.disabled = true; this.downloadButton.addEventListener('click', () => this.downloadVoices());
      footer.append(this.cancelTask, this.downloadButton); dialog.append(footer); document.body.append(dialog);
      this.operatorInput.addEventListener('input', () => { this.probe = null; this.languageList.replaceChildren(); this.downloadButton.disabled = true; this.downloadStatus.textContent = ''; });
      this.operatorInput.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); this.readVoices(); } });
      return dialog;
    }
    openDownload(operator = '') {
      const dialog = this.dialog || this.makeDialog();
      if (!this.downloadBusy && operator && !this.probe) this.operatorInput.value = operator;
      if (!dialog.open) dialog.showModal(); this.operatorInput.focus();
    }
    downloadButtons() {
      this.operatorInput.disabled = this.downloadBusy; this.readButton.disabled = this.downloadBusy;
      const tracks = [...this.languageList.querySelectorAll('[data-voice-track]:checked')];
      this.downloadButton.disabled = this.downloadBusy || !this.probe || !tracks.length;
      this.languageList.querySelectorAll('input').forEach(input => input.disabled = this.downloadBusy);
      this.cancelTask.hidden = !this.downloadBusy || !this.downloadTask;
    }
    async waitTask(id) {
      this.downloadTask = id; this.downloadButtons();
      for (;;) {
        const response = await this.api(`/api/voice/assets/${encodeURIComponent(id)}`), task = response.task || response;
        this.downloadStatus.textContent = task.error || task.message || '正在处理…';
        this.downloadStatus.classList.toggle('error', ['error', 'partial', 'cancelled'].includes(task.status));
        this.progress.hidden = task.status !== 'running'; this.progress.value = Number(task.progress) || 0;
        if (task.status !== 'running') {
          if (task.status !== 'complete') throw Error(task.error || task.message || '任务未完成。');
          return task;
        }
        await new Promise(resolve => setTimeout(resolve, 700));
      }
    }
    async readVoices() {
      if (this.downloadBusy) return;
      const name = this.operatorInput.value.trim(); if (!name) { this.downloadStatus.textContent = '请先填写中文干员名称。'; this.operatorInput.focus(); return; }
      this.downloadBusy = true; this.probe = null; this.languageList.replaceChildren(); this.downloadButtons(); this.downloadStatus.classList.remove('error');
      try {
        const response = await this.api('/api/voice/assets/probe', {method: 'POST', body: {name}});
        const task = response.task_id ? await this.waitTask(response.task_id) : {result: response};
        this.probe = task.result; this.paintLanguages(); this.downloadStatus.textContent = '选择语言与语音条目后下载。';
      } catch (error) { this.downloadStatus.textContent = error.message || '语音清单读取失败。'; this.downloadStatus.classList.add('error'); }
      finally { this.downloadBusy = false; this.downloadTask = null; this.progress.hidden = true; this.downloadButtons(); }
    }
    paintLanguages() {
      this.languageList.replaceChildren();
      const languages = (this.probe?.languages || []).filter(item => ['zh', 'ja', 'en'].includes(item.language || item.id));
      const firstChinese = languages.find(item => item.id === 'zh') || languages.find(item => item.language === 'zh');
      for (const language of languages) {
        const group = el('section', 'voice-language-group'), selected = language === firstChinese;
        const head = el('div', 'voice-language-heading'); const all = el('input'); all.type = 'checkbox'; all.checked = selected;
        all.dataset.voiceLanguage = language.id; all.setAttribute('aria-label', `选择全部${language.label || language.id}`);
        head.append(all); const details = el('details'); details.open = selected;
        const summary = el('summary'); summary.append(el('strong', '', language.label || language.id), el('small', '', `${language.tracks?.length || 0} 条`)); details.append(summary);
        const rows = el('div', 'voice-track-options');
        for (const item of language.tracks || []) {
          const row = el('label', 'voice-track-option'), check = el('input'); check.type = 'checkbox'; check.checked = selected; check.dataset.voiceTrack = item.id; check.dataset.voiceLanguageId = language.id;
          const copy = el('span'); copy.append(el('strong', '', item.title || item.id)); if (item.text) copy.append(el('small', '', item.text)); row.append(check, copy); rows.append(row);
          check.addEventListener('change', () => { const boxes = [...rows.querySelectorAll('input')]; const count = boxes.filter(input => input.checked).length; all.checked = count === boxes.length && count > 0; all.indeterminate = count > 0 && count < boxes.length; this.downloadButtons(); });
        }
        all.disabled = !(language.tracks || []).length;
        all.addEventListener('change', () => { rows.querySelectorAll('input').forEach(input => input.checked = all.checked); all.indeterminate = false; if (all.checked) details.open = true; this.downloadButtons(); });
        details.append(rows); head.append(details); group.append(head); this.languageList.append(group);
      }
      if (!languages.length) this.languageList.append(el('p', 'voice-help', '此角色暂未找到中文、日文或英文语音。'));
    }
    async downloadVoices() {
      if (this.downloadBusy || !this.probe) return;
      const tracks = {};
      for (const input of this.languageList.querySelectorAll('[data-voice-track]:checked')) (tracks[input.dataset.voiceLanguageId] ||= []).push(input.dataset.voiceTrack);
      if (!Object.keys(tracks).length) return;
      this.downloadBusy = true; this.downloadButtons(); this.downloadStatus.classList.remove('error');
      try {
        const response = await this.api('/api/voice/assets/download', {method: 'POST', body: {name: this.probe.title, languages: Object.keys(tracks), tracks}});
        await this.waitTask(response.task_id); this.trackCache.clear(); this.downloadStatus.textContent = '下载完成，重新打开角色设置即可选择这些语音。'; this.toast('角色语音下载完成。');
      } catch (error) { this.downloadStatus.textContent = error.message || '语音下载未完成。'; this.downloadStatus.classList.add('error'); }
      finally { this.downloadBusy = false; this.downloadTask = null; this.progress.hidden = true; this.downloadButtons(); }
    }
  };
})();
