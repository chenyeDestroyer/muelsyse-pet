/* 伙伴设置：草稿跟随角色，子页只负责编辑；动作以所选动画包的清单为准。 */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const node = (tag, className = "", text = "") => {
    const item = document.createElement(tag); item.className = className; item.textContent = text; return item;
  };
  const option = (value, text) => { const item = node("option", "", text); item.value = value; return item; };
  const PAGES = [["profile", "资料与人设"], ["assets", "素材管理"], ["behavior", "行为与动作"], ["voice", "角色声音"]];
  const BEHAVIOR = {enabled: true, actions: [{name: "idle", weight: 4}, {name: "sit", weight: 3}, {name: "move", weight: 2}, {name: "special", weight: 1}, {name: "sleep", weight: 1}], interval_min_ms: 10000, interval_max_ms: 25000, sleep_min_ms: 20000, sleep_max_ms: 45000, walk_enabled: true, walk_speed_px_s: 35, walk_distance_px: 160};
  const OPENING = {enabled: null, mode: "", delay_ms: null, action: "", playback: "once"};

  window.CompanionSettings = class {
    constructor({api, toast, icon, draft, petAssets, voiceAssets, characterField, importPersona, expandPersona}) {
      Object.assign(this, {api, toast, icon, draft, petAssets, voiceAssets, characterField, importPersona, expandPersona});
      this.reset();
    }
    reset() { this.page = "profile"; this.scroll = new Map(); this.serial = (this.serial || 0) + 1; this.actions = []; this.root = null; this.pane = null; this.owner = null; }
    rememberScroll() {
      if (this.pane?.isConnected && this.owner) this.scroll.set(`${this.owner}/${this.page}`, this.pane.scrollTop);
    }
    prepare(character) {
      character.animations ||= {}; character.animation_map ||= {}; character.voice_map ||= {};
      character.pet_height ??= 0;
      character.behavior = {...structuredClone(BEHAVIOR), ...character.behavior};
      character.opening = {...OPENING, ...character.opening};
    }
    global(key, fallback) { return this.draft()?.fields.find(field => field.key === key)?.value ?? fallback; }
    render(content) {
      this.rememberScroll(); this.root = content; this.owner = this.draft().active_character;
      this.prepare(this.draft().character); content.classList.add("companion-layout");
      content.replaceChildren();
      const chrome = node("div", "companion-chrome");
      const picker = node("div", "companion-picker");
      const avatar = node("span", "avatar", (this.draft().character.name || "伴").slice(0, 1));
      const field = node("div", "setting-field companion-picker-field");
      const label = node("label", "setting-label", "当前伙伴"); label.htmlFor = "character-preset";
      const select = node("select"); select.id = "character-preset";
      for (const [id, profile] of Object.entries(this.draft().character_profiles)) select.append(option(id, id === this.owner ? this.draft().character.name || "新的伙伴" : profile.name || "新的伙伴"));
      select.value = this.owner;
      select.addEventListener("change", () => {
        this.rememberScroll(); const draft = this.draft();
        draft.character_profiles[draft.active_character] = structuredClone(draft.character);
        draft.active_character = select.value; draft.character = structuredClone(draft.character_profiles[select.value]);
        this.owner = null; this.render(content);
      });
      field.append(label, select);
      const add = node("button", "button secondary character-add", "添加伙伴"); add.type = "button"; add.id = "add-character";
      add.addEventListener("click", () => this.addCharacter());
      picker.append(avatar, field, add); chrome.append(picker);
      const tabs = node("div", "companion-tabs"); tabs.setAttribute("role", "tablist"); tabs.setAttribute("aria-label", "伙伴配置子页");
      PAGES.forEach(([key, caption], index) => {
        const button = node("button", "", caption); button.type = "button"; button.dataset.companionPage = key;
        button.id = `companion-tab-${key}`; button.setAttribute("role", "tab"); button.setAttribute("aria-controls", "companion-page");
        button.setAttribute("aria-selected", String(key === this.page)); button.tabIndex = key === this.page ? 0 : -1;
        button.addEventListener("click", () => this.switchPage(key));
        button.addEventListener("keydown", event => {
          if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
          event.preventDefault(); const next = event.key === "Home" ? 0 : event.key === "End" ? PAGES.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + PAGES.length) % PAGES.length;
          this.switchPage(PAGES[next][0]); $("companion-tab-" + PAGES[next][0]).focus();
        }); tabs.append(button);
      });
      chrome.append(tabs); this.pane = node("div", "companion-page"); this.pane.id = "companion-page";
      this.pane.setAttribute("role", "tabpanel"); this.pane.setAttribute("aria-labelledby", `companion-tab-${this.page}`);
      content.append(chrome, this.pane); this.renderPage();
    }
    switchPage(page) {
      if (page === this.page) return;
      this.rememberScroll(); this.page = page;
      this.root.querySelectorAll("[data-companion-page]").forEach(button => {
        const selected = button.dataset.companionPage === page;
        button.setAttribute("aria-selected", String(selected)); button.tabIndex = selected ? 0 : -1;
      });
      this.pane.setAttribute("aria-labelledby", `companion-tab-${page}`); this.renderPage();
    }
    renderPage() {
      this.serial++; this.actions = []; this.actionState = "loading"; this.pane.replaceChildren();
      if (this.page === "profile") this.renderProfile();
      if (this.page === "assets") this.renderAssets();
      if (this.page === "behavior") this.renderBehavior();
      if (this.page === "voice") {
        this.heading("角色声音", "为当前伙伴选择状态语音。朗读回答与语音服务仍在左侧「语音模块」配置。");
        this.voiceAssets.renderMappings(this.pane);
      }
      this.pane.scrollTop = this.scroll.get(`${this.owner}/${this.page}`) || 0;
    }
    addCharacter() {
      const draft = this.draft(); this.rememberScroll();
      draft.character_profiles[draft.active_character] = structuredClone(draft.character);
      const names = new Set(Object.values(draft.character_profiles).map(profile => profile.name)); let number = 1;
      while (names.has(`新的伙伴${number}`)) number++;
      draft.character = structuredClone(draft.character_template || {name: "", persona: "", greeting: "你好，今天想一起学习什么？", avatar: "", animation_pack: "", animations: {idle: "", thinking: "", speaking: "", touch: ""}, animation_map: {idle: "idle", thinking: "sit", speaking: "idle", touch: "interact", move: "move", sit: "sit", sleep: "sleep"}, voice_map: {}});
      draft.character.name = `新的伙伴${number}`; this.prepare(draft.character);
      draft.active_character = `custom-${crypto.randomUUID()}`; draft.character_profiles[draft.active_character] = structuredClone(draft.character);
      this.owner = null; this.page = "profile"; this.render(this.root); $("character-setting-name").focus();
    }
    heading(title, description) { this.pane.append(node("h3", "settings-section-title", title), node("p", "settings-section-description", description)); }
    group(title, description) {
      const section = node("section", "companion-group"); section.append(node("h4", "companion-group-title", title));
      if (description) section.append(node("p", "field-help", description));
      const fields = node("div", "setting-fields"); section.append(fields); this.pane.append(section); return fields;
    }
    field(label, id, input, help = "") {
      const field = node("div", "setting-field"); const caption = node("label", "setting-label", label); caption.htmlFor = id; input.id = id;
      field.append(caption, input); if (help) field.append(node("p", "field-help", help)); return field;
    }
    number(label, id, object, key, min, max, help = "", {nullable = false} = {}) {
      const input = node("input"); input.type = "number"; input.min = min; input.max = max; input.step = key === "pet_height" ? "1" : "any"; input.value = object[key] ?? "";
      if (!nullable) input.required = true;
      input.addEventListener("input", () => { object[key] = input.value === "" && nullable ? null : input.value === "" ? "" : Number(input.value); });
      return this.field(label, id, input, help);
    }
    select(label, id, values, value, change, help = "") {
      const input = node("select"); values.forEach(([key, text]) => input.append(option(key, text))); input.value = String(value ?? "");
      input.addEventListener("change", () => change(input.value)); return this.field(label, id, input, help);
    }
    toggle(label, id, object, key, help = "") {
      const wrapper = node("div", "setting-field checkbox-field"); const caption = node("label", "setting-label", label); caption.htmlFor = id;
      const toggle = node("label", "toggle-label"); const input = node("input"); input.type = "checkbox"; input.id = id; input.checked = object[key];
      const state = node("span", "", input.checked ? "已开启" : "已关闭");
      input.addEventListener("change", () => { object[key] = input.checked; state.textContent = input.checked ? "已开启" : "已关闭"; });
      toggle.append(input, node("span", "toggle-track"), state); wrapper.append(caption, toggle); if (help) wrapper.append(node("p", "field-help", help)); return wrapper;
    }
    renderProfile() {
      this.heading("资料与人设", "名字、背景与表达方式仅属于当前伙伴，切换子页会保留未保存的修改。");
      const character = this.draft().character, fields = node("div", "setting-fields");
      fields.append(this.characterField("角色名字", "name", character.name), this.characterField("固定问候语", "greeting", character.greeting)); this.pane.append(fields);
      const nameInput = fields.querySelector('[data-character-key="name"]'); nameInput.addEventListener("input", () => {
        $("character-preset").selectedOptions[0].textContent = character.name || "新的伙伴";
        this.root.querySelector(".companion-picker .avatar").textContent = (character.name || "伴").slice(0, 1);
      });
      const head = node("div", "persona-preview-head"); const label = node("label", "", "角色背景与表达方式"); label.htmlFor = "persona-preview";
      const expand = node("button", "text-button", "展开编辑"); expand.type = "button"; expand.id = "expand-persona"; expand.addEventListener("click", this.expandPersona); head.append(label, expand);
      const text = node("textarea", "persona-preview"); text.id = "persona-preview"; text.value = character.persona || ""; text.placeholder = "直接填写角色设定，或导入本地文件…";
      text.addEventListener("input", () => { character.persona = text.value; });
      const drop = node("div", "persona-import"); drop.id = "persona-dropzone"; const caption = node("span", "", "拖入角色文件，或从本地导入"); caption.append(node("small", "", "Markdown / TXT / DOCX"));
      const upload = node("button", "", "导入文件"); upload.type = "button"; upload.id = "import-persona";
      const file = node("input"); file.id = "persona-file"; file.type = "file"; file.accept = ".md,.txt,.docx"; file.hidden = true;
      upload.addEventListener("click", () => file.click()); file.addEventListener("change", () => this.importPersona(file.files?.[0]));
      ["dragenter", "dragover"].forEach(type => drop.addEventListener(type, event => { event.preventDefault(); drop.classList.add("dragover"); }));
      ["dragleave", "drop"].forEach(type => drop.addEventListener(type, event => { event.preventDefault(); drop.classList.remove("dragover"); if (type === "drop") this.importPersona(event.dataTransfer.files?.[0]); }));
      drop.append(caption, upload, file); this.pane.append(head, text, drop, node("p", "field-help", "角色设定只影响表达与背景，不改变 Agent 工具权限。"));
    }
    renderAssets() {
      this.heading("素材管理", "选择本地动画包，或从 PRTS 勾选基建与战斗动作下载。动作设置只使用实际安装的清单。");
      const fields = node("div", "setting-fields"); const character = this.draft().character;
      fields.append(this.characterField("头像路径", "avatar", character.avatar, "text", true));
      const pack = this.petAssets.packField(this.characterField("动画包目录", "animation_pack", character.animation_pack, "text", true));
      fields.append(pack); this.pane.append(fields);
      const installed = node("section", "companion-group"); installed.append(node("h4", "companion-group-title", "已安装动作"));
      this.actionNote = node("p", "field-help asset-help"); this.actionInventory = node("div", "companion-action-inventory"); installed.append(this.actionNote, this.actionInventory); this.pane.append(installed);
      const legacy = node("details", "appearance-group companion-legacy"); legacy.append(node("summary", "", "GIF 与静态素材"), node("p", "field-help", "动画包留空时使用这里的 GIF 或 PNG 帧目录；素材全空时沿用静态立绘。"));
      const gifs = node("div", "setting-fields"); [["idle", "待机 GIF"], ["thinking", "思考 GIF"], ["speaking", "说话 GIF"], ["touch", "互动 GIF"]].forEach(([key, label]) => gifs.append(this.characterField(label, `animations.${key}`, character.animations[key])));
      legacy.append(gifs); this.pane.append(legacy); this.petAssets.progress(); this.refreshActions();
    }
    refreshAssets() {
      if (!this.draft() || !this.root?.isConnected) return;
      const input = $("character-setting-animation_pack"); if (input) input.value = this.draft().character.animation_pack || "";
      this.petAssets.closeMenu(); this.petAssets.progress(); if (["assets", "behavior"].includes(this.page)) this.refreshActions();
    }
    actionSelect(id, value, change, emptyLabel = null) {
      const select = node("select"); select.id = id; select.dataset.actionSelect = "true"; if (emptyLabel) select.dataset.emptyLabel = emptyLabel;
      select.dataset.currentAction = value || ""; this.fillActions(select); select.addEventListener("change", () => { select.dataset.currentAction = select.value; change(select.value); }); return select;
    }
    fillActions(select) {
      const value = select.dataset.currentAction || ""; select.replaceChildren();
      if (select.dataset.emptyLabel) select.append(option("", select.dataset.emptyLabel));
      this.actions.forEach(action => select.append(option(action.id, action.label === action.id ? action.id : `${action.label} · ${action.id}`)));
      if (value && !this.actions.some(action => action.id === value)) {
        const missing = option(value, `${value}（${this.actionState === "loading" ? "正在核对清单" : "不可用 / 不执行"}）`); missing.disabled = true; select.append(missing);
      }
      if (!value && !select.dataset.emptyLabel) select.prepend(option("", this.actionState === "loading" ? "正在读取动作…" : "没有可用动作"));
      select.value = value;
    }
    async refreshActions() {
      const serial = ++this.serial, draft = this.draft(), character = draft.character, path = character.animation_pack?.trim();
      this.actions = []; this.actionState = path ? "loading" : "empty";
      const paint = () => {
        if (!this.pane?.isConnected) return;
        this.pane.querySelectorAll("[data-action-select]").forEach(select => this.fillActions(select));
        if (this.addAction) this.addAction.disabled = !this.actions.length;
        if (this.actionNote?.isConnected) this.actionNote.textContent = !path ? "尚未选择动画包。自由动作需要动画包；已有动作配置会保留。" : this.actionState === "loading" ? "正在读取动画包清单…" : this.actionState === "error" ? this.actionError : `清单中有 ${this.actions.length} 个动作。缺失的旧动作保留配置，当前不可用。`;
        if (this.actionInventory?.isConnected) { this.actionInventory.replaceChildren(); this.actions.forEach(action => this.actionInventory.append(node("span", "companion-action-chip", `${action.id} · ${action.count ?? "?"} 帧`))); }
      };
      paint(); if (!path) return;
      try {
        const result = await this.api(`/api/assets/actions?path=${encodeURIComponent(path)}`);
        if (serial !== this.serial || this.draft() !== draft || draft.character !== character || character.animation_pack?.trim() !== path) return;
        this.actions = (result.actions || []).filter(action => action.id); this.actionState = "ready"; paint();
      } catch (error) {
        if (serial !== this.serial || this.draft() !== draft || draft.character !== character) return;
        this.actionState = "error"; this.actionError = `无法读取动画包：${error.message}。请到素材管理检查目录与清单。`; paint();
      }
    }
    renderBehavior() {
      this.heading("行为与动作", "只调整当前伙伴。聊天、点击与拖动会优先响应，自由活动在空闲时继续。");
      const character = this.draft().character, behavior = character.behavior, opening = character.opening;
      const daily = this.group("日常行为", "按权重随机选择动作；数字越大，被选中的机会越多。自由活动需要动画包。");
      daily.append(this.toggle("空闲时随机活动", "behavior-enabled", behavior, "enabled"));
      const height = this.number("这位伙伴的高度（像素）", "character-setting-pet_height", character, "pet_height", 0, 900, `0 为继承公共高度（当前 ${this.global("PET_HEIGHT", 360)} 像素）；独立设置范围为 100–900。`);
      height.querySelector("input").addEventListener("input", event => { const value = Number(event.target.value); event.target.setCustomValidity(value > 0 && value < 100 ? "请选择 0（继承），或 100–900 像素。" : ""); }); daily.append(height);
      this.actionNote = node("p", "field-help asset-help"); this.actionNote.classList.add("wide"); daily.append(this.actionNote);
      const pool = node("div", "behavior-action-pool wide"); const poolHead = node("div", "behavior-action-head"); poolHead.append(node("span", "", "参与随机选择的动作"), node("span", "", "权重"));
      this.poolRows = node("div", "behavior-action-rows"); pool.append(poolHead, this.poolRows);
      behavior.actions.forEach(action => this.appendActionRow(action));
      this.addAction = node("button", "text-button", "+ 添加动作"); this.addAction.type = "button"; this.addAction.id = "add-behavior-action";
      this.addAction.addEventListener("click", () => {
        if (behavior.actions.length >= 64) { this.toast("随机动作池最多支持 64 个动作。"); return; }
        const available = this.actions.find(action => !behavior.actions.some(current => current.name === action.id));
        if (!available) { this.toast("清单中的动作已全部加入。"); return; }
        const entry = {name: available.id, weight: 1}; behavior.actions.push(entry); this.appendActionRow(entry);
      }); pool.append(this.addAction); daily.append(pool);
      [["动作间隔下限（毫秒）", "interval_min_ms", 1000, 600000], ["动作间隔上限（毫秒）", "interval_max_ms", 1000, 600000], ["睡眠时长下限（毫秒）", "sleep_min_ms", 1000, 300000], ["睡眠时长上限（毫秒）", "sleep_max_ms", 1000, 300000]].forEach(([label, key, min, max]) => daily.append(this.number(label, `behavior-${key}`, behavior, key, min, max)));
      daily.append(this.toggle("移动动作时允许走动", "behavior-walk_enabled", behavior, "walk_enabled", "关闭后仍可原地播放移动动画。"));
      daily.append(this.number("走动速度（像素 / 秒）", "behavior-walk_speed_px_s", behavior, "walk_speed_px_s", 5, 200), this.number("单次走动参考距离（像素）", "behavior-walk_distance_px", behavior, "walk_distance_px", 10, 1000, "按当前动作的完整循环向上对齐，可能略多走一段；脚步与位移一起结束，到屏幕边缘会折返。"));
      const arrival = this.group("登场表现", "问候开关、生成方式与延迟可以继承公共默认值。登场动作从当前动画包选择。");
      const inheritedEnabled = this.global("PET_OPENING_GREETING_ENABLED", true);
      const enabledLabel = inheritedEnabled === true || ["true", "1", "yes"].includes(String(inheritedEnabled).toLowerCase()) ? "开启" : "关闭";
      arrival.append(this.select("启动问候", "opening-enabled", [["", `继承公共设置（${enabledLabel}）`], ["true", "开启"], ["false", "关闭"]], opening.enabled === null ? "" : String(opening.enabled), value => { opening.enabled = value === "" ? null : value === "true"; }));
      const mode = this.global("PET_OPENING_MODE", "memory") === "fixed" ? "固定问候语" : "依据记忆生成";
      arrival.append(this.select("问候方式", "opening-mode", [["", `继承公共设置（${mode}）`], ["memory", "依据会话记忆生成"], ["fixed", "使用角色固定问候语"]], opening.mode, value => { opening.mode = value; }));
      arrival.append(this.number("登场延迟（毫秒）", "opening-delay_ms", opening, "delay_ms", 0, 60000, `留空继承公共延迟（当前 ${this.global("PET_OPENING_GREETING_DELAY_MS", 1200)} 毫秒）。`, {nullable: true}));
      arrival.append(this.field("登场动作", "opening-action", this.actionSelect("opening-action", opening.action, value => { opening.action = value; }, "沿用待机")));
      arrival.append(this.select("登场动作播放方式", "opening-playback", [["once", "完整播放一次"], ["during", "问候显示期间循环"]], opening.playback, value => { opening.playback = value; }));
      const responses = this.group("状态响应", "聊天、点击、拖动等状态使用下列动作。缺失动作会保留原值，并标记不可用。");
      [["idle", "待机时"], ["thinking", "思考时"], ["speaking", "说话时"], ["touch", "点击时"], ["move", "拖动时"], ["sit", "坐下时"], ["sleep", "闲置睡觉时"]].forEach(([key, label]) => {
        responses.append(this.field(label, `animation-map-${key}`, this.actionSelect(`animation-map-${key}`, character.animation_map[key] || "idle", value => { character.animation_map[key] = value; })));
      }); this.refreshActions();
    }
    appendActionRow(entry) {
      const behavior = this.draft().character.behavior, row = node("div", "behavior-action-row");
      const select = this.actionSelect(`behavior-action-${crypto.randomUUID()}`, entry.name, value => { entry.name = value; }); select.setAttribute("aria-label", "随机动作");
      const weight = node("input"); weight.type = "number"; weight.min = 1; weight.max = 100; weight.step = "any"; weight.required = true; weight.value = entry.weight; weight.setAttribute("aria-label", "动作权重");
      weight.addEventListener("input", () => { entry.weight = weight.value === "" ? "" : Number(weight.value); });
      const remove = node("button", "text-button", "移除"); remove.type = "button"; remove.setAttribute("aria-label", `移除 ${entry.name}`);
      remove.addEventListener("click", () => { behavior.actions.splice(behavior.actions.indexOf(entry), 1); row.remove(); });
      row.append(select, weight, remove); this.poolRows.append(row);
    }
    validate() {
      const draft = this.draft();
      const profiles = {...draft.character_profiles, [draft.active_character]: draft.character};
      for (const character of Object.values(profiles)) {
        const height = Number(character.pet_height || 0);
        if (!Number.isInteger(height) || (height !== 0 && (height < 100 || height > 900))) throw Error(`${character.name}：高度请选择 0，或 100–900 像素。`);
        const behavior = character.behavior; if (!behavior) continue;
        for (const prefix of ["interval", "sleep"]) if (Number(behavior[`${prefix}_min_ms`]) > Number(behavior[`${prefix}_max_ms`])) throw Error(`${character.name}：${prefix === "interval" ? "动作间隔" : "睡眠时长"}下限不能大于上限。`);
        if (new Set(behavior.actions.map(action => action.name)).size !== behavior.actions.length) throw Error(`${character.name}：同一动作只需添加一次，请合并重复项的权重。`);
      }
    }
  };
})();
