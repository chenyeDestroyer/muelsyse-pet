/* 设置页的素材控制器：任务状态与表单草稿分开，轮询不会重建正在编辑的表单。 */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  window.PetAssets = class {
    constructor({api, toast, icon, draft, render, refreshActions}) {
      Object.assign(this, {api, toast, icon, draft, render, refreshActions});
      this.task = null; this.probe = null; this.busy = false; this.serial = 0; this.selectionBySkin = new Map();
      $("prts-operator-input").addEventListener("input", () => {
        this.probe = null; this.selectionBySkin.clear(); $("prts-options").hidden = true; $("prts-dialog-status").textContent = ""; this.buttons();
      });
      $("prts-skin-select").addEventListener("change", () => this.actions());
      $("prts-clear-all").addEventListener("click", () => this.selectActions(null, false));
      $("prts-read-actions").addEventListener("click", () => this.read());
      $("prts-form").addEventListener("submit", event => {event.preventDefault(); this.download();});
      document.addEventListener("click", event => { if (!event.target.closest(".asset-path-control")) this.closeMenu(); });
      document.addEventListener("keydown", event => { if(event.key === "Escape") this.closeMenu(); });
    }
    closeMenu() { if ($("asset-path-menu")) $("asset-path-menu").hidden = true; $("asset-path-toggle")?.setAttribute("aria-expanded", "false"); }
    renderCharacters() {
      const draft = this.draft(), select = $("character-preset"); select.replaceChildren();
      for(const [id, profile] of Object.entries(draft.character_profiles)) {
        const option = document.createElement("option"); option.value = id; option.textContent = profile.name || "新的伙伴"; select.append(option);
      }
      select.value = draft.active_character;
      const label = document.querySelector('label[for="character-preset"]'), head = document.createElement("div"); head.className = "character-heading-row";
      label.replaceWith(head); head.append(label);
      const add = document.createElement("button"); add.type = "button"; add.id = "add-character"; add.className = "button secondary character-add"; add.innerHTML = `${this.icon("plus")}添加桌宠`;
      add.addEventListener("click", () => {
        draft.character_profiles[draft.active_character] = structuredClone(draft.character);
        const names = new Set(Object.values(draft.character_profiles).map(p => p.name)); let n = 1;
        while(names.has(`新的伙伴${n}`)) n++;
        const id = `custom-${crypto.randomUUID()}`;
        draft.character = {name:`新的伙伴${n}`, persona:"", greeting:"你好，今天想一起学习什么？", avatar:"", animation_pack:"",
          animations:{idle:"",thinking:"",speaking:"",touch:""},
          animation_map:{idle:"idle",thinking:"sit",speaking:"idle",touch:"interact",move:"move",sit:"sit",sleep:"sleep"}};
        draft.character_profiles[id] = structuredClone(draft.character); draft.active_character = id;
        this.render(); $("character-setting-name").focus();
      }); head.append(add);
    }
    packField(wrapper) {
      const label = wrapper.querySelector("label"), input = wrapper.querySelector("input"), head = document.createElement("div"); head.className = "asset-package-head";
      label.replaceWith(head); head.append(label);
      const fetch = document.createElement("button"); fetch.type = "button"; fetch.id = "open-prts"; fetch.className = "asset-prts-button"; fetch.textContent = "从PRTS获取";
      fetch.addEventListener("click", () => {$("prts-dialog").showModal(); $("prts-operator-input").focus();}); head.append(fetch);
      const control = document.createElement("div"); control.className = "asset-path-control"; input.replaceWith(control); control.append(input);
      control.insertAdjacentHTML("beforeend", `<button type="button" id="asset-path-toggle" class="asset-path-toggle" aria-label="选择资源目录" aria-expanded="false">${this.icon("chevron")}</button><div id="asset-path-menu" class="asset-path-menu" hidden></div>`);
      const toggle = control.querySelector("button"), menu = control.querySelector(".asset-path-menu");
      toggle.addEventListener("click", async () => {
        menu.hidden = !menu.hidden; toggle.setAttribute("aria-expanded", String(!menu.hidden)); if(menu.hidden) return;
        try {await this.packs();} catch(error) {this.toast(error.message,true);}
      });
      // 不在输入事件里重建页面，否则会丢失输入焦点。完成编辑后刷新动作。
      input.addEventListener("change", () => this.refresh());
      wrapper.insertAdjacentHTML("beforeend", '<div id="asset-progress" class="asset-progress" hidden><div class="asset-progress-head"><span id="asset-progress-message"></span><span id="asset-progress-value"></span></div><progress id="asset-progress-bar" max="100" value="0" aria-label="素材下载进度"></progress><button type="button" id="asset-cancel" class="text-button">取消任务</button></div>');
      wrapper.querySelector("#asset-cancel").addEventListener("click", async () => {
        if(this.task) try {await this.api(`/api/assets/prts/${this.task.id}/cancel`,{method:"POST",body:{}});} catch(error) {this.toast(error.message,true);}
      }); return wrapper;
    }
    progress(task = this.task) {
      this.task = task; if(!$("asset-progress")) return;
      $("asset-progress").hidden = !task; if(!task) return;
      $("asset-progress").classList.toggle("error", task.status === "error");
      $("asset-progress-message").textContent = task.error || task.message;
      $("asset-progress-value").textContent = task.status === "running" ? `${task.progress}%` : "";
      $("asset-progress-bar").hidden = task.status !== "running"; $("asset-progress-bar").value = task.progress;
      $("asset-cancel").hidden = task.status !== "running";
    }
    async packs() {
      const data = await this.api("/api/assets/operators"), menu = $("asset-path-menu"); if(!menu) return; menu.replaceChildren();
      for(const name of data.operators) {
        const button = document.createElement("button"); button.type = "button"; button.textContent = name;
        button.addEventListener("click", () => {this.draft().character.animation_pack = `assets/operators/${name}`; this.render();}); menu.append(button);
      }
      if(!data.operators.length) {const p = document.createElement("p"); p.className = "field-help"; p.textContent = "暂无已安装动画包"; menu.append(p);}
    }
    async refresh() {
      // 新伙伴子页统一管理清单；异步任务只刷新动作选项，避免重建输入框。
      if (this.refreshActions) return this.refreshActions();
      this.progress(); const serial = ++this.serial, draft = this.draft(), path = draft.character.animation_pack; if(!path) return;
      try {
        const data = await this.api(`/api/assets/actions?path=${encodeURIComponent(path)}`);
        if(serial !== this.serial || draft !== this.draft() || draft.character.animation_pack !== path) return;
        document.querySelectorAll('[id^="animation-map-"]').forEach(select => {
          const key = select.id.slice(14), current = draft.character.animation_map[key]; select.replaceChildren();
          for(const action of data.actions) {const option = document.createElement("option"); option.value = action.id; option.textContent = action.label; select.append(option);}
          if(!data.actions.some(a => a.id === current)) {const option = document.createElement("option"); option.value = current; option.textContent = `${current}（缺失时回退待机）`; select.prepend(option);}
          select.value = current;
        });
      } catch(error) {if(serial === this.serial && document.querySelector(".asset-help")) document.querySelector(".asset-help").textContent = `无法读取动画包：${error.message}。请检查路径与清单。`;}
    }
    buttons() {
      $("prts-read-actions").disabled = this.busy; $("prts-operator-input").disabled = this.busy; $("prts-skin-select").disabled = this.busy;
      const selections = this.selections(), count = selections.reduce((total, item) => total + item.actions.length, 0);
      $("prts-download-submit").disabled = this.busy || !this.probe || !count;
      $("prts-selection-count").textContent = `已选 ${count} 个动作`;
      $("prts-clear-all").disabled = this.busy || !count;
      $("prts-action-list").querySelectorAll("input, button").forEach(control => {control.disabled = this.busy;});
    }
    skin() { return this.probe?.skins.find(skin => skin.name === $("prts-skin-select").value); }
    models() {
      const skin = this.skin();
      // 旧查询结果只有基建 actions；有 models 时只展示真正查询到的模型。
      const models = skin?.models ?? (skin ? [{id:"基建", label:"基建", category:"base", actions:skin.actions || []}] : []);
      return models.map(model => ({...model, actions:(model.actions || []).filter(action => action.id && String(action.id).trim().toLowerCase() !== "default")}));
    }
    selections() {
      const selected = this.selectionBySkin.get($("prts-skin-select").value);
      return this.models().map(model => ({model:model.id, actions:model.actions.filter(action => selected?.get(model.id)?.has(action.id)).map(action => action.id)})).filter(item => item.actions.length);
    }
    selectActions(modelId, checked) {
      if(this.busy) return;
      const selected = this.selectionBySkin.get($("prts-skin-select").value); if(!selected) return;
      for(const model of this.models()) if(modelId === null || model.id === modelId) selected.set(model.id, new Set(checked ? model.actions.map(action => action.id) : []));
      this.actions();
    }
    actions() {
      const skin = this.skin(), models = this.models(), list = $("prts-action-list"); list.replaceChildren();
      if(!skin) {this.buttons(); return;}
      if(!this.selectionBySkin.has(skin.name)) this.selectionBySkin.set(skin.name, new Map(models.map(model => [model.id, new Set(model.category === "base" ? model.actions.map(action => action.id) : [])])));
      const selected = this.selectionBySkin.get(skin.name);
      for(const model of models) {
        const group = document.createElement("fieldset"), legend = document.createElement("legend"), tools = document.createElement("div"), items = document.createElement("div");
        group.className = "prts-model-group"; group.dataset.model = model.id; tools.className = "prts-model-tools"; items.className = "prts-action-items";
        const modelLabel = model.label || model.id;
        legend.textContent = model.category === "battle" && modelLabel !== "战斗" ? `战斗 · ${modelLabel}` : modelLabel;
        group.append(legend,tools,items); list.append(group);
        for(const [caption, checked] of [["全选本组",true],["清空本组",false]]) {
          const button = document.createElement("button"); button.type = "button"; button.className = "text-button"; button.textContent = caption;
          button.addEventListener("click", () => this.selectActions(model.id, checked)); tools.append(button);
        }
        for(const action of model.actions) {
          const label = document.createElement("label"), box = document.createElement("input"), caption = document.createElement("span");
          box.type = "checkbox"; box.value = action.id; box.dataset.model = model.id; box.checked = selected.get(model.id).has(action.id); label.classList.toggle("checked",box.checked);
          caption.textContent = action.label && action.label !== action.id ? `${action.label} · ${action.id}` : action.id;
          label.append(box,caption); items.append(label);
          if(Number.isFinite(action.count)) {const count = document.createElement("small"); count.textContent = `${action.count} 帧`; label.append(count);}
          box.addEventListener("change", () => {
            const chosen = selected.get(model.id); if(box.checked) chosen.add(action.id); else chosen.delete(action.id);
            label.classList.toggle("checked",box.checked); this.buttons();
          });
        }
        if(!model.actions.length) {const empty = document.createElement("p"); empty.className = "field-help"; empty.textContent = "该模型暂无可下载动作。"; items.append(empty);}
      }
      if(!models.length) {const empty = document.createElement("p"); empty.className = "field-help"; empty.textContent = "该时装暂无可下载模型。"; list.append(empty);}
      this.buttons();
    }
    async wait(id, probing = false) {
      for(;;) {
        const task = await this.api(`/api/assets/prts/${encodeURIComponent(id)}`); this.progress(task);
        if(probing) $("prts-dialog-status").textContent = task.error || task.message;
        if(task.status !== "running") {if(task.status !== "complete") throw Error(task.error || task.message); return task;}
        await new Promise(resolve => setTimeout(resolve,700));
      }
    }
    async read() {
      if(this.busy) return; this.busy = true; this.probe = null; this.selectionBySkin.clear(); $("prts-options").hidden = true; this.buttons();
      try {
        const data = await this.api("/api/assets/prts/probe", {method:"POST",body:{name:$("prts-operator-input").value.trim()}});
        const task = await this.wait(data.task_id,true); this.probe = task.result; $("prts-options").hidden = false; $("prts-skin-select").replaceChildren();
        for(const skin of this.probe.skins) {const option = document.createElement("option"); option.value = skin.name; option.textContent = skin.name; $("prts-skin-select").append(option);} this.actions();
      } catch(error) {$("prts-dialog-status").textContent = error.message;}
      finally {this.busy = false; this.buttons();}
    }
    async download() {
      if(this.busy || !this.probe || !this.draft()) return;
      const selections = this.selections(); if(!selections.length) return;
      const body = {name:this.probe.title,skin:$("prts-skin-select").value};
      if(this.skin().models) body.selections = selections; else body.actions = selections[0].actions;
      const ownerDraft = this.draft(), owner = ownerDraft.active_character; this.busy = true; this.buttons();
      try {
        const data = await this.api("/api/assets/prts",{method:"POST",body}); $("prts-dialog").close();
        const task = await this.wait(data.task_id), draft = this.draft();
        if(draft === ownerDraft && draft.character_profiles[owner]) {
          draft.character_profiles[owner].animation_pack = `assets/operators/${task.target}`;
          if(draft.active_character === owner) draft.character.animation_pack = `assets/operators/${task.target}`;
          this.render();
          this.toast("下载完成。已选择动画包，请保存设置。");
        } else this.toast("下载完成。可在素材管理的资源目录中选择新动画包。");
      } catch(error) {this.toast(error.message,true);}
      finally {this.busy = false; this.buttons(); this.progress();}
    }
  };
})();
