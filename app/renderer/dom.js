// Tiny DOM helper. The page's CSP blocks inline style="", so styles go through node.style.

export function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'style') throw new Error('Set styles via node.style (CSP blocks style="")');
    else node.setAttribute(key, value);
  }
  // null/undefined/false are "nothing" (append() would print them as text).
  node.append(
    ...children.filter((child) => child !== null && child !== undefined && child !== false),
  );
  return node;
}
