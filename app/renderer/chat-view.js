// Pure display logic for chat, tasks and notices: no DOM, so it is unit-tested.

/** A reply this long (or this many lines) is shortened in the bubble and shown in full in
 *  the panel's Chat tab. */
export const LONG_REPLY = Object.freeze({ chars: 150, lines: 3, bubbleChars: 110 });

function clip(text, limit) {
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit);
  const space = cut.lastIndexOf(' ');
  return `${(space > limit * 0.6 ? cut.slice(0, space) : cut).replace(/[\s,;:.-]+$/, '')}…`;
}

/**
 * How to show a reply: `text` for the speech bubble, `expand` true when the panel's Chat
 * tab should open with the whole thing.
 */
export function replyPlan(reply) {
  const text = String(reply ?? '').trim();
  const lineCount = text.split('\n').filter((l) => l.trim()).length;
  if (text.length <= LONG_REPLY.chars && lineCount <= LONG_REPLY.lines) {
    return { text, expand: false };
  }
  const firstLine = text.split('\n').find((l) => l.trim()) ?? text;
  return { text: clip(firstLine.trim(), LONG_REPLY.bubbleChars), expand: true };
}

/** How long a bubble stays up: enough to read it, never forever. */
export function readMs(text) {
  return Math.min(15_000, Math.max(4_000, 2_500 + String(text).length * 55));
}

/** What to tell the user when /chat/status says the model can't be used, else null. */
export function statusHint(status) {
  if (!status || status.ok || !status.problem) return null;
  return (
    {
      ollama_down: "Ollama isn't running. Open the Ollama app, or run `ollama serve`.",
      model_missing: `I don't have my brain yet. Run: ollama pull ${status.model ?? 'qwen3:8b'}`,
    }[status.problem] ?? 'Ollama had a problem. Check that it is running.'
  );
}

export const THINKING_LINE = 'Thinking…';

/** Yes/No for a confirmation. `confirm` is { id, prompt } from /chat. */
export function confirmBody(confirm, approve) {
  return { id: confirm.id, approve: Boolean(approve) };
}

// ---------------------------------------------------------------- reminders & due tasks

/** The bubble for a reminder event. A late one (the app was closed) says so. */
export function reminderNotice(event) {
  const late = event.late_seconds ?? 0;
  const message = String(event.message ?? '').trim() || "Time's up!";
  let text = `Ding! ${message}`;
  if (late >= 90) text = `Sorry, I'm late: ${message} (${agoText(late)})`;
  return { key: `reminder:${event.id}`, kind: 'reminder', text, taskId: null };
}

export function taskNotice(task) {
  const overdue = task.overdue ? ' (overdue)' : '';
  return {
    key: `task:${task.id}`,
    kind: 'task',
    text: `Heads up: "${task.title}" is due${overdue}.`,
    taskId: task.id,
  };
}

export function agoText(seconds) {
  const m = Math.round(seconds / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h} h ago` : `${Math.floor(h / 24)} days ago`;
}

/** Add a notice to the queue unless it's already waiting or on screen. */
export function enqueueNotice(queue, active, notice) {
  const seen = (n) => n && n.key === notice.key;
  return seen(active) || queue.some(seen) ? queue : [...queue, notice];
}

// ---------------------------------------------------------------- tasks tab

/** Rows for the Tasks tab, in the order given by the backend (soonest due first). */
export function taskRows(tasks) {
  return tasks.map((t) => ({
    id: t.id,
    title: t.title,
    done: Boolean(t.done),
    due: t.due_label ?? null,
    overdue: Boolean(t.overdue) && !t.done,
  }));
}

export function emptyTasksText(filter) {
  return filter === 'done'
    ? 'Nothing ticked off yet.'
    : 'No open tasks. Ask me to add one, like "add a task: read chapter 3 by Friday".';
}

// ---------------------------------------------------------------- chat log

/** Keep the log short: only the latest messages are drawn. */
export function visibleMessages(messages, limit = 40) {
  return messages.slice(-limit);
}
