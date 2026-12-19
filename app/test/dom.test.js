import assert from 'node:assert/strict';
import { test } from 'node:test';

// h() needs a DOM; a tiny stand-in is enough to check which children get appended.
function fakeDocument() {
  return {
    createElement: () => ({
      appended: [],
      append(...nodes) {
        this.appended.push(...nodes);
      },
      setAttribute() {},
      addEventListener() {},
    }),
  };
}

test('null, undefined and false children are skipped, not printed as "null"', async () => {
  globalThis.document = fakeDocument();
  const { h } = await import('../renderer/dom.js');
  const node = h('li', {}, 'a', null, undefined, false, 'b');
  assert.deepEqual(node.appended, ['a', 'b']);
});

test('inline styles are refused (the page CSP blocks them)', async () => {
  globalThis.document = fakeDocument();
  const { h } = await import('../renderer/dom.js');
  assert.throws(() => h('div', { style: 'color: red' }), /node\.style/);
});
