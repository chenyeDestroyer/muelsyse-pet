/* 学习清单的可视化视图。圆点是学习阶段，不是 LangGraph 的执行节点。 */
(() => {
  'use strict';

  const KEYS = ['title', 'objective', 'activity', 'check'];
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const stageCopy = stage => Object.fromEntries(KEYS.map(key => [key, String(stage?.[key] || '')]));
  const sameStage = (left, right) => KEYS.every(key => left?.[key] === right?.[key]);

  class LearningRoutePanel {
    constructor({root, submit, isBusy = () => false, onOpen = () => {}, onClose = () => {}, toast = () => {}}) {
      this.root = root;
      this.submit = submit;
      this.isBusy = isBusy;
      this.onOpen = onOpen;
      this.onClose = onClose;
      this.toast = toast;
      this.sessionId = '';
      this.view = {};
      this.busy = false;
      this.seenPlans = new Set();
      this.edit = null;
      this.pending = null;
      this.actionPending = false;
      this.epoch = 0;
      this.signature = '';
      root.classList.add('learning-route-panel');
      root.setAttribute('aria-label', '学习路线');
      const header = el('header', 'lr-header');
      const heading = el('div', 'lr-heading');
      heading.append(el('span', 'technical lr-eyebrow', 'LEARNING ROUTE'), el('h2', '', '学习路线'));
      const close = el('button', 'lr-close', '×');
      close.type = 'button';
      close.title = '收起学习路线';
      close.setAttribute('aria-label', '收起学习路线');
      close.addEventListener('click', () => this.close());
      header.append(heading, close);
      this.scroll = el('div', 'lr-scroll');
      this.overview = el('section', 'lr-overview');
      this.editor = el('section', 'lr-editor');
      this.editor.hidden = true;
      this.scroll.append(this.overview, this.editor);
      this.tip = el('div', 'lr-tooltip');
      this.tip.id = `${root.id || 'learning-route'}-tooltip`;
      this.tip.setAttribute('role', 'tooltip');
      this.tip.hidden = true;
      this.notice = el('p', 'lr-notice');
      this.notice.setAttribute('role', 'status');
      this.notice.setAttribute('aria-live', 'polite');
      root.replaceChildren(header, this.scroll, this.notice, this.tip);
      this.scroll.addEventListener('scroll', () => this.hideTip());
      root.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
          if (!this.tip.hidden) this.hideTip();
          else if (this.edit) this.leaveEditor();
          else this.close();
        }
      });
      window.addEventListener('resize', () => this.hideTip());
      this.render();
    }

    update(view, sessionId, busy = false) {
      const plan = view?.plan;
      const switched = this.sessionId !== sessionId || this.view?.plan?.plan_id !== plan?.plan_id;
      if (switched) {
        this.epoch += 1;
        this.edit = null;
        this.cancelPending();
        this.actionPending = false;
        this.signature = '';
        this.notice.textContent = '';
        this.hideTip();
      }
      this.view = view || {};
      this.sessionId = sessionId || '';
      this.busy = !!busy;
      this.checkPending();
      const next = JSON.stringify({plan, mode: view?.mode});
      if (next !== this.signature) {
        this.signature = next;
        this.renderOverview();
        if (this.edit) this.refreshEditorStatus();
        else this.showOverview();
      }
      this.setBusy(busy);
      if (plan?.stages?.length && plan.plan_id && !this.seenPlans.has(plan.plan_id)) {
        this.seenPlans.add(plan.plan_id);
        this.open();
      }
    }

    open() {
      this.root.hidden = false;
      this.onOpen();
    }

    toggle() {
      if (this.root.hidden) this.open();
      else this.close();
    }

    close() {
      this.root.hidden = true;
      this.hideTip();
      this.onClose();
    }

    setBusy(busy) {
      this.busy = !!busy;
      const blocked = this.busy || this.actionPending;
      this.overview.querySelectorAll('[data-lr-action]').forEach(button => { button.disabled = blocked; });
      if (this.edit) {
        this.saveButton.disabled = blocked || !!this.pending || this.edit.readonly;
        this.reloadButton.disabled = !!this.pending;
        this.inputs.forEach(input => { input.disabled = !!this.pending; });
      }
    }

    render() {
      this.renderOverview();
      this.showOverview();
    }

    renderOverview() {
      const plan = this.view.plan;
      this.hideTip();
      this.overview.replaceChildren();
      if (!plan?.stages?.length) {
        this.overview.append(el('p', 'lr-empty-title', '每一步，都有方向。'),
          el('p', 'lr-empty', plan?.status === 'collecting'
            ? '继续回答左侧的问题。学习计划生成后，路线会显示在这里。'
            : '在聊天中告诉缪缪你想学什么。一起确定计划后，就能在这里查看进度。'));
        return;
      }
      const summary = el('div', 'lr-plan-summary');
      summary.append(el('p', 'lr-plan-title', plan.title || plan.topic || '我的学习计划'));
      const badge = el('span', 'lr-plan-state', {draft: '待确认', active: '学习中', completed: '已走完整条路线'}[plan.status] || '学习计划');
      summary.append(badge);
      this.overview.append(summary);
      const list = el('ol', 'lr-stations');
      list.setAttribute('aria-label', '按顺序学习的阶段');
      plan.stages.forEach((stage, index) => {
        const current = plan.status === 'active' && index === plan.current_stage;
        const completed = (plan.completed_stage_ids || []).includes(stage.id || `stage-${index}`);
        const item = el('li', `lr-station${current ? ' is-current' : ''}${completed ? ' is-completed' : ''}`);
        const button = el('button', 'lr-station-trigger');
        button.type = 'button';
        button.dataset.stageIndex = String(index);
        button.setAttribute('aria-label', `${stage.title}，${completed ? '已完成，点击查看' : '点击修改学习内容'}`);
        if (current) button.setAttribute('aria-current', 'step');
        button.append(el('span', 'lr-dot'));
        const content = el('span', 'lr-station-content');
        content.append(el('span', 'lr-station-title', stage.title));
        if (current) {
          content.append(el('span', 'lr-station-status', '正在学习'));
          const focus = plan.current_focus;
          const focusText = focus && focus.stage_index === index && focus.text ? focus.text : stage.objective;
          content.append(el('span', 'lr-current-focus', focusText));
        } else if (completed) content.append(el('span', 'lr-station-status', '已完成'));
        button.append(content);
        button.addEventListener('mouseenter', () => this.showTip(stage, button, completed));
        button.addEventListener('mouseleave', () => this.hideTip());
        button.addEventListener('focus', () => this.showTip(stage, button, completed));
        button.addEventListener('blur', () => this.hideTip());
        button.addEventListener('click', () => this.openEditor(index));
        item.append(button);
        list.append(item);
      });
      const goal = el('li', 'lr-station lr-goal');
      const goalButton = el('button', 'lr-station-trigger');
      goalButton.type = 'button';
      goalButton.setAttribute('aria-label', '查看最终学习目标');
      goalButton.append(el('span', 'lr-dot'));
      const goalContent = el('span', 'lr-station-content');
      goalContent.append(el('span', 'lr-station-title', '最终目标'),
        el('span', 'lr-goal-summary', plan.overall_goal || plan.topic || plan.title || '完成学习计划'));
      if (plan.status === 'completed') goalContent.append(el('span', 'lr-station-status', '路线已完成 · 目标待你检验'));
      goalButton.append(goalContent);
      const goalDetail = {title: '最终目标', objective: plan.overall_goal || plan.topic || plan.title || '完成学习计划', inferred: !!plan.overall_goal_inferred};
      goalButton.addEventListener('mouseenter', () => this.showTip(goalDetail, goalButton, false, true));
      goalButton.addEventListener('mouseleave', () => this.hideTip());
      goalButton.addEventListener('focus', () => this.showTip(goalDetail, goalButton, false, true));
      goalButton.addEventListener('blur', () => this.hideTip());
      goalButton.addEventListener('click', () => this.showTip(goalDetail, goalButton, false, true));
      goal.append(goalButton);
      list.append(goal);
      this.overview.append(list);
      const actions = el('div', 'lr-actions');
      if (plan.status === 'draft') {
        actions.append(this.actionButton('确认这份计划', 'confirm', true));
      } else if (plan.status === 'active') {
        actions.append(this.actionButton('开始当前阶段', 'start', true),
          this.actionButton('我已完成此阶段', 'next', false));
      }
      this.overview.append(actions, el('p', 'lr-footnote', this.view.mode === 'chat'
        ? '陪伴模式 · 路线保留，继续学习时再切回学习模式。'
        : '悬停查看 · 点击修改 · 完成后由你确认推进'));
    }

    actionButton(label, operation, primary) {
      const button = el('button', `lr-action${primary ? ' primary' : ''}`, label);
      button.type = 'button';
      const plan = this.view.plan;
      // 闭包绑定画出这个按钮时的版本。旧按钮不能替新阶段执行“完成”。
      const binding = {operation, plan_id: plan.plan_id, revision: plan.revision, stage_index: plan.current_stage};
      const sessionId = this.sessionId;
      button.dataset.lrAction = operation;
      button.addEventListener('click', async () => {
        if (sessionId !== this.sessionId || this.busy || this.actionPending || this.isBusy()) return;
        const epoch = this.epoch;
        this.actionPending = true;
        this.setBusy(this.busy);
        try {
          const accepted = await this.submit(`/plan-action ${JSON.stringify(binding)}`, sessionId);
          if (epoch === this.epoch && !accepted) this.showNotice('没有提交成功，请稍后再试。', true);
        } catch (error) {
          if (epoch === this.epoch) this.showNotice(error.message || '没有提交成功，请稍后再试。', true);
        } finally {
          if (epoch === this.epoch) {
            this.actionPending = false;
            this.setBusy(this.isBusy());
          }
        }
      });
      return button;
    }

    showTip(stage, button, completed, goal = false) {
      if (this.root.hidden || this.edit) return;
      this.tip.replaceChildren(el('strong', '', stage.title));
      [['学习目标', stage.objective], ['学习活动', stage.activity], ['检查方法', stage.check]].forEach(([name, value]) => {
        if (!value) return;
        const row = el('p', 'lr-tip-row');
        row.append(el('span', 'lr-tip-label', goal ? '希望达到' : name), el('span', '', value));
        this.tip.append(row);
      });
      if (!goal) this.tip.append(el('small', '', completed ? '已完成的阶段保留为历史，点击查看。' : '点击站点，修改这个阶段的学习内容。'));
      else if (stage.inferred) this.tip.append(el('small', '', '这份早期计划未单独记录最终能力目标，暂用原学习主题显示。'));
      this.tip.hidden = false;
      const target = button.getBoundingClientRect();
      const bounds = this.root.getBoundingClientRect();
      const height = this.tip.offsetHeight;
      // Fixed 定位让悬停卡片不会被侧栏滚动容器裁切；窄屏放在侧栏内。
      const left = bounds.left >= 280 ? bounds.left - 272 : Math.max(8, bounds.left + 12);
      const top = Math.max(8, Math.min(target.top, window.innerHeight - Math.min(height, window.innerHeight - 16) - 8));
      this.tip.style.left = `${left}px`;
      this.tip.style.top = `${top}px`;
    }

    hideTip() {
      this.tip.hidden = true;
    }

    openEditor(index) {
      const plan = this.view.plan;
      if (!plan?.stages?.[index]) return;
      this.hideTip();
      this.edit = {index, revision: plan.revision, original: stageCopy(plan.stages[index]), readonly: false};
      this.editor.replaceChildren();
      const back = el('button', 'lr-back', '← 返回路线');
      back.type = 'button';
      back.addEventListener('click', () => this.leaveEditor());
      this.editor.append(back, el('h3', '', `第 ${index + 1} 个学习阶段`));
      this.inputs = [];
      const names = {title: '阶段名称', objective: '学习目标', activity: '学习活动', check: '检查方法'};
      // 与后端 Stage 的输入上限一致，避免界面允许保存而后台拒绝。
      const limits = {title: 100, objective: 500, activity: 500, check: 500};
      KEYS.forEach(key => {
        const label = el('label', 'lr-field');
        const input = el(key === 'title' ? 'input' : 'textarea', '');
        input.name = key;
        input.value = this.edit.original[key];
        input.maxLength = limits[key];
        input.required = true;
        if (key !== 'title') input.rows = key === 'activity' ? 5 : 3;
        label.append(el('span', '', names[key]), input);
        this.editor.append(label);
        this.inputs.push(input);
      });
      this.editorHint = el('p', 'lr-editor-hint');
      this.editor.append(this.editorHint);
      const tools = el('div', 'lr-editor-actions');
      this.saveButton = el('button', 'lr-action primary', '保存修改');
      this.saveButton.type = 'button';
      this.saveButton.addEventListener('click', () => this.saveEditor());
      this.reloadButton = el('button', 'lr-action', '重新读取此阶段');
      this.reloadButton.type = 'button';
      this.reloadButton.addEventListener('click', () => this.reloadEditor());
      tools.append(this.saveButton, this.reloadButton);
      this.editor.append(tools);
      this.overview.hidden = true;
      this.editor.hidden = false;
      this.notice.textContent = '';
      this.refreshEditorStatus();
      this.setBusy(this.busy);
    }

    refreshEditorStatus() {
      if (!this.edit) return;
      const plan = this.view.plan;
      const readonly = (plan?.completed_stage_ids || []).includes(plan?.stages?.[this.edit.index]?.id || `stage-${this.edit.index}`);
      this.edit.readonly = readonly || !['draft', 'active'].includes(plan?.status);
      this.inputs.forEach(input => { input.readOnly = this.edit.readonly; });
      this.saveButton.hidden = this.edit.readonly;
      const stale = plan?.revision !== this.edit.revision;
      this.editorHint.textContent = this.edit.readonly ? '这是已完成的学习记录，保留原内容供你回看。'
        : stale ? '计划已有更新。你的输入已保留；请先重新读取此阶段，再整理并保存修改。'
          : '修改只影响这个阶段的安排；当前进度不会自动改变。';
      this.editorHint.classList.toggle('is-stale', stale && !this.edit.readonly);
    }

    reloadEditor() {
      if (this.pending || !this.edit) return;
      const stage = this.view.plan?.stages?.[this.edit.index];
      if (!stage) return;
      const dirty = this.inputs.some(input => input.value !== this.edit.original[input.name]);
      if (dirty && !window.confirm('重新读取会替换此处尚未保存的输入，继续吗？')) return;
      this.edit.original = stageCopy(stage);
      this.edit.revision = this.view.plan.revision;
      this.inputs.forEach(input => { input.value = this.edit.original[input.name]; });
      this.notice.textContent = '';
      this.refreshEditorStatus();
      this.setBusy(this.busy);
    }

    leaveEditor() {
      if (!this.edit) return;
      if (this.pending) {
        this.showNotice('正在等待保存结果，输入会保留在这里。');
        return;
      }
      this.edit = null;
      this.showOverview();
      this.notice.textContent = '';
      this.scroll.scrollTop = 0;
    }

    showOverview() {
      this.overview.hidden = false;
      this.editor.hidden = true;
    }

    async saveEditor() {
      if (!this.edit || this.edit.readonly || this.pending || this.busy || this.isBusy()) return;
      const stage = Object.fromEntries(this.inputs.map(input => [input.name, input.value.trim()]));
      if (KEYS.some(key => !stage[key])) {
        this.showNotice('四项内容都需要填写，方便以后按计划继续学习。', true);
        return;
      }
      if (this.view.plan.revision !== this.edit.revision) {
        this.showNotice('计划已有更新。输入已保留，请先重新读取这个阶段。', true);
        return;
      }
      if (sameStage(stage, this.edit.original)) {
        this.leaveEditor();
        return;
      }
      const epoch = this.epoch;
      const pending = {stage, index: this.edit.index, revision: this.edit.revision, accepted: false};
      this.pending = pending;
      this.setBusy(this.busy);
      this.showNotice('正在提交修改…');
      try {
        const payload = {plan_id: this.view.plan.plan_id, revision: this.edit.revision, index: this.edit.index, stage};
        const accepted = await this.submit(`/plan-edit ${JSON.stringify(payload)}`, this.sessionId);
        if (epoch !== this.epoch || this.pending !== pending) return;
        if (!accepted) {
          this.cancelPending();
          this.showNotice('没有提交成功。输入已保留，可以再次保存。', true);
        } else {
          pending.accepted = true;
          this.showNotice('修改已提交，等待后台确认…');
          // 这里的 view 可能还是提交前的快照。只有新的 update 才能判失败。
          this.checkPending(false);
          if (this.pending === pending) {
            pending.timer = window.setTimeout(() => {
              if (this.pending !== pending || epoch !== this.epoch) return;
              this.cancelPending();
              this.showNotice('暂未读到保存结果。输入已保留，请检查左侧回复或重新读取此阶段。', true);
              this.setBusy(this.isBusy());
            }, 20000);
          }
        }
      } catch (error) {
        if (epoch !== this.epoch || this.pending !== pending) return;
        this.cancelPending();
        this.showNotice(error.message || '没有提交成功。输入已保留，可以再次保存。', true);
      } finally {
        if (epoch === this.epoch) this.setBusy(this.isBusy());
      }
    }

    checkPending(allowFailure = true) {
      const pending = this.pending;
      const plan = this.view.plan;
      if (!pending || !plan) return;
      if (plan.revision > pending.revision && sameStage(stageCopy(plan.stages?.[pending.index]), pending.stage)) {
        this.cancelPending();
        this.edit = null;
        this.showOverview();
        this.showNotice('这个阶段的学习内容已保存。');
        this.toast('学习阶段已保存');
      } else if (allowFailure && pending.accepted && plan.revision > pending.revision) {
        this.cancelPending();
        this.showNotice('计划已有不同的更新。输入已保留，请查看左侧回复，再重新读取此阶段。', true);
      }
    }

    cancelPending() {
      if (this.pending?.timer) window.clearTimeout(this.pending.timer);
      this.pending = null;
    }

    showNotice(text, error = false) {
      this.notice.textContent = text;
      this.notice.classList.toggle('is-error', !!error);
    }
  }

  window.LearningRoutePanel = LearningRoutePanel;
})();
