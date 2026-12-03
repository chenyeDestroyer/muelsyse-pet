/* 项目目录只组织会话，不接管消息、草稿或模型执行。 */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  class SessionSidebar {
    constructor({ icon, mutate, createSession, toast, chooseDirectory }) {
      Object.assign(this, { icon, mutate, createSession, toast, chooseDirectory });
      this.data = { projects: [], sessions: [], activeId: null, archived: false, busy: false };
      this.collapsed = Object.create(null);
      try {
        const saved = JSON.parse(localStorage.getItem("pet.project-collapse.v1") || "{}");
        if (saved && typeof saved === "object" && !Array.isArray(saved)) {
          for (const [key, value] of Object.entries(saved)) if (typeof value === "boolean") this.collapsed[key] = value;
        }
      } catch { /* 存储被禁用或内容损坏时仍能使用目录。 */ }
      $("new-project").addEventListener("click", () => this.openProject("create"));
      $("session-list").addEventListener("click", (event) => this.onClick(event));
      $("project-form").addEventListener("submit", (event) => this.submitProject(event));
      $("move-session-form").addEventListener("submit", (event) => this.submitMove(event));
      $("project-rename-action").addEventListener("click", () => this.openProject("rename", this.project));
      $("project-dissolve-action").addEventListener("click", () => this.openProject("dissolve", this.project));
      $("project-location-choose").addEventListener("click", () => this.pickDirectory());
    }
    async pickDirectory() {
      if (this.projectSaving || this.pickingDirectory || this.mode !== "create") return;
      this.pickingDirectory = true; $("project-location-choose").disabled = true;
      try {
        const result = await this.chooseDirectory();
        if (result.parent_dir && this.mode === "create" && $("project-dialog").open) $("project-location-input").value = result.parent_dir;
      } catch (error) { $("project-error").textContent = error.message; }
      finally { this.pickingDirectory = false; $("project-location-choose").disabled = false; }
    }
    button(className, label, markup = "") {
      const node = document.createElement("button"); node.type = "button"; node.className = className;
      node.setAttribute("aria-label", label); node.title = label;
      if (markup) node.innerHTML = markup;
      return node;
    }
    expandProject(projectId) {
      this.collapsed[projectId || "ungrouped"] = false;
      try { localStorage.setItem("pet.project-collapse.v1", JSON.stringify(this.collapsed)); } catch { /* 可选偏好。 */ }
    }
    render({ projects, sessions, activeId, archived, busy }) {
      this.data = { projects, sessions, activeId, archived, busy };
      const query = $("session-search").value.trim().toLocaleLowerCase();
      const category = sessions.filter((session) => !!session.archived === archived);
      $("session-count").textContent = String(category.length).padStart(2, "0");
      $("show-current").setAttribute("aria-pressed", String(!archived));
      $("show-archived").setAttribute("aria-pressed", String(archived));
      const list = $("session-list"), scroll = list.scrollTop;
      const focused = list.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
      list.replaceChildren();
      const groups = [...projects, { project_id: null, name: "未分组" }];
      groups.forEach((project) => {
        const key = project.project_id || "ungrouped";
        const children = category.filter((session) => (session.project_id ?? null) === project.project_id);
        const matchedProject = project.name.toLocaleLowerCase().includes(query);
        const visible = children.filter((session) => matchedProject || (session.title || "新会话").toLocaleLowerCase().includes(query));
        if ((archived && !children.length) || (query && !matchedProject && !visible.length)) return;
        const group = document.createElement("section"); group.className = "project-group"; group.dataset.projectId = key;
        const heading = document.createElement("div"); heading.className = "project-heading";
        const expanded = !!query || !this.collapsed[key];
        const toggle = this.button("project-toggle", `${expanded ? "收起" : "展开"} ${project.name}`, this.icon("chevron"));
        toggle.dataset.projectToggle = key; toggle.dataset.focusKey = `toggle:${key}`;
        toggle.setAttribute("aria-expanded", String(expanded)); toggle.setAttribute("aria-controls", `project-children-${key}`);
        const name = document.createElement("span"); name.textContent = project.name;
        const count = document.createElement("small"); count.textContent = String(visible.length);
        toggle.append(name, count); heading.append(toggle);
        if (!archived) {
          const add = this.button("project-action", `在 ${project.name} 中新建会话`, this.icon("plus"));
          add.dataset.projectNew = project.project_id || ""; add.dataset.focusKey = `new:${key}`; heading.append(add);
        }
        if (project.project_id) {
          const more = this.button("project-action", `管理项目 ${project.name}`); more.textContent = "···";
          more.dataset.projectManage = project.project_id; more.dataset.focusKey = `manage:${key}`; heading.append(more);
        }
        const body = document.createElement("div"); body.className = "project-children"; body.id = `project-children-${key}`; body.hidden = !expanded;
        visible.forEach((session) => body.append(this.sessionRow(session)));
        if (!visible.length) { const empty = document.createElement("p"); empty.className = "project-empty"; empty.textContent = "暂无会话"; body.append(empty); }
        group.append(heading, body); list.append(group);
      });
      if (!list.children.length) { const empty = document.createElement("div"); empty.className = "empty-list"; empty.textContent = query ? "没有找到匹配的项目或会话" : "还没有归档会话。"; list.append(empty); }
      list.scrollTop = scroll;
      if (focused) [...list.querySelectorAll("[data-focus-key]")].find((node) => node.dataset.focusKey === focused)?.focus({ preventScroll: true });
      const current = sessions.find((session) => session.session_id === activeId);
      $("session-title").textContent = current?.title || "新会话";
      const target = projects.find((project) => project.project_id === current?.project_id)?.name || "未分组";
      $("session-project-name").textContent = target;
      $("session-project-name").title = target;
      $("session-title").title = current?.title || "新会话";
      $("rename-current-session").disabled = !current;
      $("new-session").title = `在 ${target} 中新建会话`;
      $("new-session").setAttribute("aria-label", `新会话，在 ${target} 中创建`);
    }
    sessionRow(session) {
      const title = session.title || "新会话", id = session.session_id;
      const row = document.createElement("div"); row.className = `session-row${id === this.data.activeId ? " active" : ""}`;
      const select = this.button("session-select", title, this.icon("chat"));
      const label = document.createElement("span"); label.textContent = title; select.append(label);
      select.dataset[session.archived ? "previewArchive" : "session"] = id;
      if (id === this.data.activeId) select.setAttribute("aria-current", "page");
      const rename = this.button("session-rename", `重命名${title}`, this.icon("edit")); rename.dataset.rename = id;
      const move = this.button("session-move", `移动 ${title} 到项目`, this.icon("arrow")); move.dataset.moveSession = id;
      const archive = this.button("session-archive", `${session.archived ? "恢复" : "归档"} ${title}`);
      archive.dataset.archive = id; archive.textContent = session.archived ? "恢复" : "归档";
      archive.title = session.archived ? "恢复到聊天列表" : "归档会话，保留全部历史";
      archive.disabled = !session.archived && this.data.busy;
      [select, rename, move, archive].forEach((button, index) => { button.dataset.focusKey = `session:${id}:${index}`; });
      row.append(select, rename, move, archive); return row;
    }
    onClick(event) {
      const toggle = event.target.closest("[data-project-toggle]");
      if (toggle) {
        if ($("session-search").value.trim()) return; // 搜索的展开状态不覆盖平时的折叠习惯。
        const key = toggle.dataset.projectToggle; this.collapsed[key] = !this.collapsed[key];
        try { localStorage.setItem("pet.project-collapse.v1", JSON.stringify(this.collapsed)); } catch { /* 可选偏好。 */ }
        this.render(this.data); return;
      }
      const add = event.target.closest("[data-project-new]");
      if (add) { const id = add.dataset.projectNew || null; this.createSession(id); return; }
      const manage = event.target.closest("[data-project-manage]");
      if (manage) { this.openProject("manage", this.data.projects.find((item) => item.project_id === manage.dataset.projectManage)); return; }
      const move = event.target.closest("[data-move-session]"); if (move) this.openMove(move.dataset.moveSession);
    }
    openProject(mode, project = null) {
      if (this.projectSaving || (mode !== "create" && !project)) return;
      this.mode = mode; this.project = project;
      $("project-dialog-title").textContent = ({ create: "新建项目", rename: "重命名项目", manage: "管理项目", dissolve: "解散项目" })[mode];
      $("project-name-field").hidden = !["create", "rename"].includes(mode);
      $("project-name-input").required = ["create", "rename"].includes(mode);
      $("project-name-input").value = project?.name || "";
      $("project-location-field").hidden = mode !== "create";
      $("project-location-input").value = "";
      $("project-actions").hidden = mode !== "manage";
      $("project-save").hidden = mode === "manage";
      $("project-save").textContent = mode === "dissolve" ? "解散并保留全部会话" : "保存";
      $("project-error").textContent = "";
      const all = this.data.sessions.filter((session) => session.project_id === project?.project_id);
      $("project-description").textContent = mode === "dissolve"
        ? `解散“${project.name}”后，${all.filter((s) => !s.archived).length} 个普通会话和 ${all.filter((s) => s.archived).length} 个归档会话都会移到未分组。全部聊天历史、附件和归档状态均保留。`
        : mode === "manage" ? project.name : "项目用来整理相关会话，不会改变当前聊天。";
      if (project) $("project-description").textContent += ` 保存位置：${project.storage_path || "应用默认目录"}。重命名不会移动文件；解散会保留磁盘资料，但不再关联这些会话。`;
      if (!$("project-dialog").open) $("project-dialog").showModal();
      if (["create", "rename"].includes(mode)) { $("project-name-input").focus(); $("project-name-input").select(); }
      else if (mode === "dissolve") $("project-cancel").focus();
      else $("project-rename-action").focus();
    }
    async submitProject(event) {
      event.preventDefault(); if (this.projectSaving || this.pickingDirectory || this.mode === "manage") return;
      const name = $("project-name-input").value.trim();
      if (this.mode !== "dissolve" && !name) { $("project-error").textContent = "请输入项目名称。"; $("project-name-input").focus(); return; }
      this.projectSaving = true; $("project-save").disabled = true;
      try {
        const mode = this.mode, id = this.project?.project_id;
        const body = mode === "dissolve" ? {} : { name };
        if (mode === "create") body.parent_dir = $("project-location-input").value.trim();
        const payload = await this.mutate(mode === "create" ? "/api/projects" : `/api/projects/${encodeURIComponent(id)}`, { method: mode === "create" ? "POST" : mode === "dissolve" ? "DELETE" : "PATCH", body });
        if (payload.project?.project_id && mode === "create") { this.collapsed[payload.project.project_id] = false; this.render(this.data); }
        $("project-dialog").close(); this.toast(mode === "dissolve" ? "项目已解散，全部会话已保留在未分组。" : "项目已保存。");
      } catch (error) { $("project-error").textContent = error.message; }
      finally { this.projectSaving = false; $("project-save").disabled = false; }
    }
    openMove(id) {
      if (this.moveSaving) return;
      const session = this.data.sessions.find((item) => item.session_id === id); if (!session) return;
      this.moveId = id; $("move-session-description").textContent = `将“${session.title || "新会话"}”移动到：`;
      const select = $("move-project-select"); select.replaceChildren();
      [{ project_id: null, name: "未分组" }, ...this.data.projects].forEach((project) => {
        const option = document.createElement("option"); option.value = project.project_id || ""; option.textContent = project.name; select.append(option);
      });
      select.value = session.project_id || ""; $("move-session-error").textContent = "";
      $("move-session-dialog").showModal(); select.focus();
    }
    async submitMove(event) {
      event.preventDefault(); if (this.moveSaving) return;
      this.moveSaving = true; $("move-session-save").disabled = true;
      try {
        const destination = $("move-project-select").value || null;
        await this.mutate(`/api/sessions/${encodeURIComponent(this.moveId)}`, { method: "PATCH", body: { project_id: destination } });
        this.expandProject(destination);
        this.render(this.data);
        $("move-session-dialog").close(); this.toast("会话已移动，聊天历史保持不变。");
      } catch (error) { $("move-session-error").textContent = error.message; }
      finally { this.moveSaving = false; $("move-session-save").disabled = false; }
    }
  }
  window.SessionSidebar = SessionSidebar;
})();
