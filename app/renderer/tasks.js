// The Tasks tab: view to-dos and tick them off. Adding and deleting happen in chat
// ("add a task…", "delete the … task"), where Herbie asks before deleting.

import { emptyTasksText, taskRows } from './chat-view.js';
import { h } from './dom.js';

const $ = (id) => document.getElementById(id);

/**
 * @param {object} deps
 * @param {(name: string, body?: object, params?: object) => Promise<object>} deps.call
 * @param {(text: string, opts?: object) => void} deps.say
 */
export function createTasks({ call, say }) {
  const el = {
    list: $('tk-list'),
    empty: $('tk-empty'),
    error: $('tk-error'),
    filters: [...document.querySelectorAll('#tk-filter button')],
  };
  const state = { visible: false, filter: 'open', loading: false };

  async function load() {
    const wanted = state.filter;
    const res = await call('tasks', undefined, { status: wanted });
    if (wanted !== state.filter) return; // the user switched while we waited
    el.error.textContent = res.ok ? '' : res.error;
    if (res.ok) draw(taskRows(res.data.tasks));
  }

  function draw(rows) {
    el.empty.classList.toggle('hidden', rows.length > 0);
    el.empty.textContent = rows.length ? '' : emptyTasksText(state.filter);
    el.list.replaceChildren(...rows.map(row));
  }

  function row(task) {
    const box = h('input', {
      type: 'checkbox',
      'aria-label': `${task.done ? 'Reopen' : 'Mark done'}: ${task.title}`,
      onchange: () => toggle(task, box.checked),
    });
    box.checked = task.done;
    const due = task.due
      ? h('span', { class: task.overdue ? 'due overdue' : 'due', text: due_text(task) })
      : null;
    return h(
      'li',
      { class: task.done ? 'task done' : 'task' },
      box,
      h('span', { class: 'task-main' }, h('span', { class: 'task-title', text: task.title }), due),
    );
  }

  // Overdue is spelled out, not just coloured.
  const due_text = (task) => (task.overdue ? `${task.due} · overdue` : task.due);

  async function toggle(task, done) {
    const res = await call('taskDone', { done }, { id: task.id });
    el.error.textContent = res.ok ? '' : res.error;
    if (res.ok && done) say('Ticked off! Nice.', { kind: 'task', ms: 2500 });
    await load();
  }

  for (const button of el.filters) {
    button.addEventListener('click', () => {
      state.filter = button.dataset.filter;
      sync();
      load();
    });
  }

  function sync() {
    for (const button of el.filters) {
      button.setAttribute('aria-checked', String(button.dataset.filter === state.filter));
    }
  }

  return {
    show() {
      if (state.visible) return;
      state.visible = true;
      sync();
      load();
    },
    hide() {
      state.visible = false;
    },
    /** A task changed elsewhere (chat, another window): reload if it's on screen. */
    changed() {
      if (state.visible) load();
    },
  };
}
