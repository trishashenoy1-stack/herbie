// The Stats tab: today, streak, daily goal, 7-day chart, per-subject breakdown, history
// with edit and delete. Pure formatting lives in stats-view.js.

import {
  editBody,
  goalProgress,
  historyRow,
  shortDuration,
  statLines,
  streakText,
  subjectRows,
  toLocalInput,
  weekBars,
} from './stats-view.js';

const PAGE = 10;
const $ = (id) => document.getElementById(id);

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'style') throw new Error('Set styles via node.style (CSP blocks style="")');
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

/**
 * @param {object} deps
 * @param {(name: string, body?: object, params?: object) => Promise<object>} deps.call
 * @param {(text: string, opts?: object) => void} deps.say  Herbie's speech bubble
 * @param {(kind?: string) => void} deps.hush
 */
export function createStats({ call, say, hush }) {
  const el = {
    root: $('stats-tab'),
    today: $('st-today'),
    goalFill: $('st-goal-fill'),
    goalText: $('st-goal-text'),
    streak: $('st-streak'),
    best: $('st-best'),
    goal: $('st-goal'),
    week: $('st-week'),
    weekTable: $('st-week-table'),
    tip: $('st-tip'),
    subjects: $('st-subjects'),
    subjectRange: queryAll('#st-subject-range button'),
    history: $('st-history'),
    historyEmpty: $('st-history-empty'),
    more: $('st-more'),
    error: $('st-error'),
  };

  const state = {
    visible: false,
    summary: null,
    subjectDays: 7,
    items: [],
    nextOffset: null,
    editingId: null,
    loading: false,
  };

  // ---------------------------------------------------------------- data

  async function refresh() {
    if (!state.visible || state.loading) return;
    state.loading = true;
    const [summary, history] = await Promise.all([
      call('statsSummary', undefined, state.subjectDays ? { subject_days: state.subjectDays } : {}),
      call('history', undefined, { limit: Math.max(PAGE, state.items.length), offset: 0 }),
    ]);
    state.loading = false;
    if (!summary.ok || !history.ok) {
      showError((summary.ok ? history : summary).error);
      return;
    }
    showError('');
    state.summary = summary.data;
    state.items = history.data.items;
    state.nextOffset = history.data.next_offset;
    render();
  }

  async function loadMore() {
    if (state.nextOffset === null) return;
    const res = await call('history', undefined, { limit: PAGE, offset: state.nextOffset });
    if (!res.ok) return showError(res.error);
    state.items = state.items.concat(res.data.items);
    state.nextOffset = res.data.next_offset;
    renderHistory();
  }

  /** Live update from a tick: today's total and its bar, without refetching. */
  function live(today) {
    const s = state.summary;
    if (!s || !state.visible) return;
    if (today.date !== s.today) return void refresh(); // midnight passed
    s.today_seconds = today.seconds;
    s.goal_minutes = today.goal_minutes;
    s.week[s.week.length - 1].seconds = today.seconds;
    renderToday();
    renderWeek();
  }

  function showError(message) {
    el.error.textContent = message ?? '';
  }

  // ---------------------------------------------------------------- render

  function render() {
    if (!state.summary) return;
    renderToday();
    renderWeek();
    renderSubjects();
    renderHistory();
  }

  function renderToday() {
    const s = state.summary;
    const progress = goalProgress(s.today_seconds, s.goal_minutes);
    el.today.textContent = shortDuration(s.today_seconds);
    el.goalFill.style.width = `${progress.percent}%`;
    el.goalFill.classList.toggle('met', progress.met);
    el.goalText.textContent = progress.text;
    const streak = streakText(s.streak);
    el.streak.textContent = streak.current;
    el.best.textContent = streak.best;
    if (document.activeElement !== el.goal) el.goal.value = String(s.goal_minutes);
  }

  function renderWeek() {
    const s = state.summary;
    const { bars, goalHeight } = weekBars(s.week, s.goal_minutes, s.today);
    if (el.week.querySelectorAll('.col').length !== bars.length) buildWeek(bars.length);
    el.week.style.setProperty('--goal-frac', String(goalHeight / 100));
    el.week.querySelector('.goal-label').textContent = `goal ${s.goal_minutes} m`;
    el.week.querySelectorAll('.col').forEach((col, i) => {
      const bar = bars[i];
      col.dataset.title = bar.title;
      col.setAttribute('aria-label', bar.title);
      col.querySelector('.bar').style.height = `${bar.height}%`;
      col.querySelector('.bar').classList.toggle('empty', bar.minutes === 0);
      const label = col.querySelector('.day');
      label.textContent = bar.label;
      label.classList.toggle('today', bar.isToday);
    });
    // Screen-reader table with the same numbers.
    el.weekTable.replaceChildren(
      h('tr', {}, h('th', { text: 'Day' }), h('th', { text: 'Focused minutes' })),
      ...bars.map((b) =>
        h('tr', {}, h('td', { text: b.title.split(':')[0] }), h('td', { text: String(b.minutes) })),
      ),
    );
  }

  function buildWeek(n) {
    const plot = el.week.querySelector('.plot');
    plot.querySelectorAll('.col').forEach((c) => c.remove());
    for (let i = 0; i < n; i++) {
      const col = h(
        'div',
        { class: 'col', tabindex: '0', role: 'listitem' },
        h('div', { class: 'bar' }),
        h('span', { class: 'day' }),
      );
      col.addEventListener('pointerenter', () => showTip(col));
      col.addEventListener('focus', () => showTip(col));
      col.addEventListener('pointerleave', hideTip);
      col.addEventListener('blur', hideTip);
      plot.append(col);
    }
  }

  function showTip(col) {
    el.tip.textContent = col.dataset.title;
    el.tip.classList.remove('hidden');
    const box = el.week.getBoundingClientRect();
    const c = col.getBoundingClientRect();
    const tipWidth = el.tip.offsetWidth;
    const center = c.left - box.left + c.width / 2;
    el.tip.style.left = `${Math.min(Math.max(center - tipWidth / 2, 0), box.width - tipWidth)}px`;
  }

  function hideTip() {
    el.tip.classList.add('hidden');
  }

  function renderSubjects() {
    for (const button of el.subjectRange) {
      const days = button.dataset.days === 'all' ? null : Number(button.dataset.days);
      button.setAttribute('aria-checked', String(days === state.subjectDays));
    }
    const rows = subjectRows(state.summary.subjects);
    if (!rows.length) {
      el.subjects.replaceChildren(h('li', { class: 'muted', text: 'Nothing finished yet.' }));
      return;
    }
    el.subjects.replaceChildren(
      ...rows.map((r) =>
        h(
          'li',
          { class: r.other ? 'other' : '' },
          h('span', { class: 'name', text: r.subject, title: r.subject }),
          h('span', { class: 'track' }, fill(r.width)),
          h('span', { class: 'value', text: r.duration }),
        ),
      ),
    );
  }

  function renderHistory() {
    const now = new Date();
    el.historyEmpty.classList.toggle('hidden', state.items.length > 0);
    el.history.replaceChildren(
      ...state.items.map((s) => (s.id === state.editingId ? editRow(s) : historyItem(s, now))),
    );
    el.more.classList.toggle('hidden', state.nextOffset === null);
  }

  function historyItem(session, now) {
    const row = historyRow(session, now);
    return h(
      'li',
      { class: 'hrow' },
      h(
        'div',
        { class: 'hmain' },
        h('span', { class: 'hsubject', text: row.subject, title: row.subject }),
        h('span', { class: 'hwhen', text: row.when }),
      ),
      h('span', { class: 'hdur', text: row.duration }),
      h('button', {
        type: 'button',
        class: 'link',
        text: 'Edit',
        'aria-label': `Edit ${row.subject}, ${row.when}`,
        onclick: () => {
          state.editingId = session.id;
          renderHistory();
        },
      }),
      h('button', {
        type: 'button',
        class: 'link danger',
        text: 'Delete',
        'aria-label': `Delete ${row.subject}, ${row.when}`,
        onclick: () => confirmDelete(session),
      }),
    );
  }

  function editRow(session) {
    const subject = h('input', {
      maxlength: '200',
      value: session.subject,
      'aria-label': 'Subject',
    });
    const start = h('input', {
      type: 'datetime-local',
      step: '60',
      value: toLocalInput(session.started_at),
      'aria-label': 'Start',
    });
    const end = h('input', {
      type: 'datetime-local',
      step: '60',
      value: toLocalInput(session.ended_at),
      'aria-label': 'End',
    });
    const error = h('p', { class: 'error', role: 'alert' });
    const cancel = () => {
      state.editingId = null;
      renderHistory();
    };
    const save = async () => {
      const result = editBody(session, {
        subject: subject.value,
        start: start.value,
        end: end.value,
      });
      if (result.error) return void (error.textContent = result.error);
      if (result.unchanged) return cancel();
      const res = await call('editSession', result.body, { id: session.id });
      if (!res.ok) return void (error.textContent = res.error);
      state.editingId = null; // stats_changed from the backend triggers the refresh
    };
    return h(
      'li',
      { class: 'hedit' },
      h('label', {}, h('span', { text: 'Subject' }), subject),
      h('label', {}, h('span', { text: 'Start' }), start),
      h('label', {}, h('span', { text: 'End' }), end),
      error,
      h(
        'div',
        { class: 'actions' },
        h('button', { type: 'button', class: 'primary', text: 'Save', onclick: save }),
        h('button', { type: 'button', text: 'Cancel', onclick: cancel }),
      ),
    );
  }

  // Deleting needs a "yes" in Herbie's speech bubble (CLAUDE.md).
  function confirmDelete(session) {
    say(statLines.confirmDelete(session, new Date()), {
      kind: 'confirm',
      actions: [
        {
          label: 'Yes, delete',
          danger: true,
          run: async () => {
            hush('confirm');
            const res = await call('deleteSession', undefined, { id: session.id });
            if (!res.ok) say(res.error, { kind: 'error' });
          },
        },
        { label: 'Keep it', run: () => hush('confirm') },
      ],
    });
  }

  // ---------------------------------------------------------------- input

  for (const button of el.subjectRange) {
    button.addEventListener('click', () => {
      state.subjectDays = button.dataset.days === 'all' ? null : Number(button.dataset.days);
      refresh();
    });
  }

  el.more.addEventListener('click', loadMore);

  el.goal.addEventListener('change', async () => {
    const minutes = Number(el.goal.value);
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) {
      showError('Daily goal must be a whole number from 1 to 1440.');
      return;
    }
    const res = await call('saveSettings', { daily_goal_minutes: minutes });
    showError(res.ok ? '' : res.error);
  });

  return {
    /** Called on every render; only the first call after hide() fetches. */
    show() {
      if (state.visible) return;
      state.visible = true;
      el.root.classList.remove('hidden');
      refresh();
    },
    hide() {
      if (!state.visible) return;
      state.visible = false;
      state.editingId = null;
      el.root.classList.add('hidden');
      hideTip();
    },
    /** Something changed on the backend (session ended, edit, delete, goal). */
    changed() {
      if (state.visible) refresh();
    },
    live,
  };
}

// Widths go through CSSOM: the page's CSP blocks inline style="" attributes.
function fill(percent) {
  const bar = h('span', { class: 'fill' });
  bar.style.width = `${percent}%`;
  return bar;
}

function queryAll(selector) {
  return [...document.querySelectorAll(selector)];
}
