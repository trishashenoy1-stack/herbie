// Chat: the small box beside Herbie, and the Chat tab's log. Replies appear in his speech
// bubble; long ones also open the Chat tab. Destructive requests come back as a question
// with Yes/No buttons in his bubble.

import {
  confirmBody,
  readMs,
  replyPlan,
  statusHint,
  THINKING_LINE,
  visibleMessages,
} from './chat-view.js';
import { h } from './dom.js';

const $ = (id) => document.getElementById(id);
const IDLE_CLOSE_MS = 30_000;

/**
 * @param {object} deps
 * @param {(name: string, body?: object, params?: object) => Promise<object>} deps.call
 * @param {(text: string, opts?: object) => void} deps.say
 * @param {(kind?: string) => void} deps.hush
 * @param {(on: boolean) => void} deps.setThinking  Herbie looks busy while the model works
 * @param {(tab: string) => void} deps.openTab      open the panel on a tab
 * @param {() => void} deps.focusWindow             take keyboard focus
 * @param {() => void} deps.openPanel               the box's menu button
 * @param {() => void} [deps.onToggle]              the box opened or closed
 */
export function createChat({
  call,
  say,
  hush,
  setThinking,
  openTab,
  focusWindow,
  openPanel,
  onToggle = () => {},
}) {
  const el = {
    box: $('chat-box'),
    input: $('chat-input'),
    more: $('chat-more'),
    hint: $('chat-hint'),
    log: $('chat-log'),
    form: $('chat-form'),
    input2: $('chat-input2'),
    hint2: $('chat-hint2'),
  };
  const state = { open: false, tabVisible: false, waiting: false, messages: [], idle: null };

  // ---------------------------------------------------------------- box

  function open() {
    state.open = true;
    el.box.classList.remove('hidden');
    focusWindow();
    el.input.focus();
    refreshStatus();
    touch();
    onToggle();
  }

  /** The panel's Chat tab has its own input, so the small box can go (unless mid-sentence). */
  function closeIfEmpty() {
    if (state.open && !el.input.value.trim()) close();
  }

  function close() {
    state.open = false;
    clearTimeout(state.idle);
    el.box.classList.add('hidden');
    el.input.blur();
    onToggle();
  }

  /** Close the box after a quiet spell, unless there's something half-typed or pending. */
  function touch() {
    clearTimeout(state.idle);
    state.idle = setTimeout(() => {
      if (state.open && !state.waiting && !el.input.value.trim()) close();
    }, IDLE_CLOSE_MS);
  }

  async function refreshStatus() {
    const res = await call('chatStatus');
    const hint = res.ok ? statusHint(res.data) : null;
    for (const node of [el.hint, el.hint2]) node.textContent = hint ?? '';
  }

  // ---------------------------------------------------------------- sending

  function setWaiting(on) {
    state.waiting = on;
    setThinking(on);
    for (const input of [el.input, el.input2]) input.disabled = on;
    if (!on && state.open) el.input.focus();
  }

  function push(role, content, kind) {
    state.messages.push({ role, content, kind });
    renderLog();
  }

  async function send(raw) {
    const text = raw.trim();
    if (!text || state.waiting) return;
    el.input.value = '';
    el.input2.value = '';
    push('user', text);
    setWaiting(true);
    say(THINKING_LINE, { kind: 'thinking', sticky: true });
    let res;
    try {
      res = await call('chat', { message: text });
    } catch (err) {
      console.error(err);
      res = { ok: false, error: 'Something went wrong talking to the backend.' };
    }
    setWaiting(false);
    hush('thinking');
    if (!res.ok) {
      push('assistant', res.error, 'error');
      say(res.error, { kind: 'error' });
    } else {
      present(res.data);
    }
    touch();
  }

  function present(result) {
    push('assistant', result.reply, result.kind);
    if (result.kind === 'confirm' && result.confirm) {
      ask(result.confirm);
      return;
    }
    show(result.reply, result.kind === 'error' ? 'error' : 'reply');
    if (result.problem) refreshStatus();
  }

  function show(reply, kind = 'reply') {
    const plan = replyPlan(reply);
    say(plan.text, { kind, ms: readMs(plan.text) });
    if (plan.expand) openTab('chat');
  }

  /** Yes/No in the bubble. Nothing destructive has run yet. */
  function ask(confirm) {
    say(confirm.prompt, {
      kind: 'confirm',
      sticky: true,
      actions: [
        { label: 'Yes', danger: true, run: () => answer(confirm, true) },
        { label: 'No', primary: true, run: () => answer(confirm, false) },
      ],
    });
  }

  async function answer(confirm, approve) {
    if (state.waiting) return;
    hush('confirm');
    setWaiting(true);
    let res;
    try {
      res = await call('chatConfirm', confirmBody(confirm, approve));
    } catch (err) {
      console.error(err);
      res = { ok: false, error: 'Something went wrong talking to the backend.' };
    }
    setWaiting(false);
    if (!res.ok) {
      say(res.error, { kind: 'error' });
      return;
    }
    push('assistant', res.data.reply, res.data.kind);
    show(res.data.reply);
  }

  // ---------------------------------------------------------------- Chat tab

  async function loadHistory() {
    const res = await call('chatHistory');
    if (!res.ok) return;
    state.messages = res.data.messages.map((m) => ({ role: m.role, content: m.content }));
    renderLog();
  }

  function renderLog() {
    if (!state.tabVisible) return;
    const items = visibleMessages(state.messages).map((m) =>
      h(
        'li',
        { class: `msg ${m.role === 'user' ? 'me' : 'herbie'}${m.kind === 'error' ? ' err' : ''}` },
        h('span', { class: 'sr-only', text: m.role === 'user' ? 'You: ' : 'H.E.R.B.I.E.: ' }),
        m.content,
      ),
    );
    if (!items.length) {
      items.push(h('li', { class: 'muted', text: 'Nothing yet today. Say hi!' }));
    }
    el.log.replaceChildren(...items);
    el.log.scrollTop = el.log.scrollHeight;
  }

  // ---------------------------------------------------------------- wiring

  el.box.addEventListener('submit', (e) => {
    e.preventDefault();
    send(el.input.value);
  });
  el.form.addEventListener('submit', (e) => {
    e.preventDefault();
    send(el.input2.value);
  });
  el.input.addEventListener('input', touch);
  el.more.addEventListener('click', () => {
    close();
    openPanel();
  });

  return {
    open,
    close,
    closeIfEmpty,
    isOpen: () => state.open,
    loadHistory,
    show() {
      state.tabVisible = true;
      renderLog();
      refreshStatus();
    },
    hide() {
      state.tabVisible = false;
    },
    /** Only for the dev hook / screenshots. */
    state,
  };
}
