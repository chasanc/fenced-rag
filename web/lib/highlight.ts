const norm = (s: string) => s.toLowerCase().replace(/\s+/g, " ").trim();

/** Best effort: a text fragment is "cited" if it sits inside the snippet, or contains its opening words. */
export function inSnippet(text: string, snippet: string | undefined, min = 8): boolean {
  if (!snippet) return false;
  const t = norm(text);
  const s = norm(snippet);
  return t.length >= min && (s.includes(t) || t.includes(s.slice(0, 40)));
}

export const escapeHtml = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/** Wraps matching text nodes of a (server-sanitized) HTML string in <mark>, and adds base styling. */
export function markHtml(html: string, snippet: string | undefined): string {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
  const hits: Text[] = [];
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (inSnippet(n.textContent ?? "", snippet)) hits.push(n as Text);
  }
  for (const node of hits) {
    const mark = doc.createElement("mark");
    node.replaceWith(mark);
    mark.append(node);
  }
  const style = doc.createElement("style");
  style.textContent =
    "body{font:15px/1.6 system-ui,sans-serif;margin:16px;color:#111}table{border-collapse:collapse}" +
    "td,th{border:1px solid #ccc;padding:4px 8px}mark{background:#fde68a}";
  doc.head.append(style);
  return doc.documentElement.outerHTML;
}
