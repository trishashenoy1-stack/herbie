import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  agoText,
  confirmBody,
  emptyTasksText,
  enqueueNotice,
  LONG_REPLY,
  readMs,
  replyPlan,
  reminderNotice,
  statusHint,
  taskNotice,
  taskRows,
  visibleMessages,
} from '../renderer/chat-view.js';

test('short replies stay in the bubble', () => {
  assert.deepEqual(replyPlan('Paused the music!'), { text: 'Paused the music!', expand: false });
  assert.deepEqual(replyPlan('  hi  '), { text: 'hi', expand: false });
});

test('long replies are shortened in the bubble and expand into the panel', () => {
  const long = 'Here is a long answer about integration by parts, '.repeat(6);
  const plan = replyPlan(long);
  assert.equal(plan.expand, true);
  assert.ok(plan.text.length <= LONG_REPLY.bubbleChars + 1);
  assert.ok(plan.text.endsWith('…'));
  assert.ok(long.startsWith(plan.text.slice(0, 20)));
});

test('many short lines also expand, and the bubble shows the first line', () => {
  const plan = replyPlan('3 tasks:\n#1 sheet\n#2 milk\n#3 call mum');
  assert.equal(plan.expand, true);
  assert.equal(plan.text, '3 tasks:');
});

test('a short reply of exactly the limit is not expanded', () => {
  assert.equal(replyPlan('x'.repeat(LONG_REPLY.chars)).expand, false);
  assert.equal(replyPlan('x'.repeat(LONG_REPLY.chars + 1)).expand, true);
});

test('empty replies do not crash', () => {
  assert.deepEqual(replyPlan(undefined), { text: '', expand: false });
});

test('bubbles stay up long enough to read, but not forever', () => {
  assert.equal(readMs('Hi!'), 4000);
  assert.ok(readMs('x'.repeat(100)) > 4000);
  assert.equal(readMs('x'.repeat(5000)), 15000);
});

test('status hints tell the user the fix', () => {
  assert.equal(statusHint({ ok: true, problem: null }), null);
  assert.equal(statusHint(null), null);
  assert.match(
    statusHint({ ok: false, problem: 'ollama_down' }),
    /Ollama isn't running.*ollama serve/,
  );
  assert.match(
    statusHint({ ok: false, problem: 'model_missing', model: 'qwen3:8b' }),
    /ollama pull qwen3:8b/,
  );
  assert.match(statusHint({ ok: false, problem: 'error' }), /problem/);
});

test('confirm answers carry the question id', () => {
  assert.deepEqual(confirmBody({ id: 7, prompt: 'Delete?' }, true), { id: 7, approve: true });
  assert.deepEqual(confirmBody({ id: 7 }, 0), { id: 7, approve: false });
});

test('reminder lines: on time, default text and late', () => {
  assert.equal(
    reminderNotice({ id: 1, message: 'stretch', late_seconds: 0 }).text,
    'Ding! stretch',
  );
  assert.equal(reminderNotice({ id: 1, message: '' }).text, "Ding! Time's up!");
  const late = reminderNotice({ id: 2, message: 'stretch', late_seconds: 1800 });
  assert.match(late.text, /late.*stretch.*30 min ago/);
  assert.equal(late.key, 'reminder:2');
});

test('due task lines', () => {
  const n = taskNotice({ id: 4, title: 'ODE sheet', overdue: false });
  assert.equal(n.text, 'Heads up: "ODE sheet" is due.');
  assert.equal(n.taskId, 4);
  assert.match(taskNotice({ id: 4, title: 'x', overdue: true }).text, /overdue/);
});

test('agoText', () => {
  assert.equal(agoText(600), '10 min ago');
  assert.equal(agoText(7200), '2 h ago');
  assert.equal(agoText(3 * 86400), '3 days ago');
});

test('notices are queued once, not repeated', () => {
  const a = reminderNotice({ id: 1, message: 'a' });
  const b = reminderNotice({ id: 2, message: 'b' });
  let queue = enqueueNotice([], null, a);
  queue = enqueueNotice(queue, null, a); // already waiting
  assert.equal(queue.length, 1);
  assert.deepEqual(
    enqueueNotice(queue, a, b).map((n) => n.key),
    ['reminder:1', 'reminder:2'],
  );
  assert.equal(enqueueNotice([], a, a).length, 0); // already on screen
  assert.equal(enqueueNotice([], null, a).length, 1);
});

test('task rows: overdue only for open tasks', () => {
  const rows = taskRows([
    { id: 1, title: 'a', done: false, due_label: 'Mon Dec 21', overdue: true },
    { id: 2, title: 'b', done: true, due_label: null, overdue: true },
    { id: 3, title: 'c', done: false },
  ]);
  assert.deepEqual(
    rows.map((r) => r.overdue),
    [true, false, false],
  );
  assert.equal(rows[0].due, 'Mon Dec 21');
  assert.equal(rows[2].due, null);
});

test('empty task lists say what to do', () => {
  assert.match(emptyTasksText('open'), /add a task/);
  assert.match(emptyTasksText('done'), /Nothing ticked off/);
});

test('the chat log shows only the latest messages', () => {
  const messages = Array.from({ length: 100 }, (_, i) => ({ content: String(i) }));
  assert.equal(visibleMessages(messages).length, 40);
  assert.equal(visibleMessages(messages).at(-1).content, '99');
  assert.equal(visibleMessages(messages, 5)[0].content, '95');
});
