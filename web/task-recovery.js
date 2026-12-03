/* 只管理任务抽屉的展开；继续、重跑和发送仍由 app.js 处理。 */
(() => {
  'use strict';
  class TaskRecoveryDock {
    constructor(dock, toggle, panel) {
      this.dock = dock; this.toggle = toggle; this.panel = panel;
      this.sessionId = null; this.mode = ''; this.timer = null;
      this.keyboardReading = false;
      document.addEventListener('keydown', event => {
        if (event.key === 'Tab') this.keyboardReading = true;
      });
      dock.addEventListener('pointerenter', event => {
        if (event.pointerType !== 'touch') this.setOpen(true);
      });
      dock.addEventListener('pointerleave', () => this.scheduleClose());
      // 点击总是展开，避免悬停先展开后，第一次点击反而关掉。
      toggle.addEventListener('click', () => this.setOpen(true));
      dock.addEventListener('focusin', () => this.setOpen(true));
      dock.addEventListener('focusout', () => this.scheduleClose());
      document.addEventListener('pointerdown', event => {
        this.keyboardReading = false;
        if (!dock.contains(event.target)) this.setOpen(false);
      });
      dock.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
          event.preventDefault(); event.stopPropagation();
          toggle.focus(); this.setOpen(false);
        }
      });
    }
    setOpen(open) {
      clearTimeout(this.timer);
      open = Boolean(open && !this.dock.hidden);
      this.panel.hidden = !open;
      this.toggle.setAttribute('aria-expanded', String(open));
      this.dock.classList.toggle('is-open', open);
    }
    scheduleClose() {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => {
        const focus = document.activeElement;
        const keyboardReading = this.keyboardReading && this.dock.contains(focus);
        if (!this.dock.matches(':hover') && !keyboardReading) this.setOpen(false);
      }, 180);
    }
    update({available, count, sessionId, mode}) {
      const changedSession = this.sessionId !== sessionId;
      const changedMode = this.mode !== mode;
      this.sessionId = sessionId; this.mode = mode;
      this.dock.hidden = !available;
      this.toggle.setAttribute('aria-label', mode ? '查看当前任务选择' : `查看任务记录（${count}项）`);
      if (changedSession || !available) this.setOpen(false);
      // 系统要求用户选择关联任务时展开，不能把必要的选择悄悄藏起来。
      if (available && mode && changedMode) this.setOpen(true);
    }
  }
  window.TaskRecoveryDock = TaskRecoveryDock;
})();
