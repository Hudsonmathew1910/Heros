// Renders Markdown by building DOM nodes directly, so a file's contents can never become HTML.
import { createElement } from './ui.js';

const SAFE_LINK = /^(?:https?:\/\/|mailto:)/i;
const INLINE = /(`+)([\s\S]*?)\1|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\s][^*]*)\*|_([^_\s][^_]*)_|~~([^~]+)~~|!\[([^\]]*)\]\(([^)\s]+)[^)]*\)|\[([^\]]+)\]\(([^)\s]+)[^)]*\)|(https?:\/\/[^\s<>()]+)/g;

function link(text, href) {
  if (!SAFE_LINK.test(href)) return document.createTextNode(text);
  const anchor = createElement('a', {
    text,
    attributes: { href, target: '_blank', rel: 'noopener noreferrer' },
  });
  return anchor;
}

function appendInline(parent, text) {
  let cursor = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > cursor) parent.append(text.slice(cursor, match.index));
    const [whole, , code, boldA, boldB, italicA, italicB, strike, imageAlt, imageUrl, linkText, linkUrl, bareUrl] = match;
    if (code !== undefined) {
      parent.append(createElement('code', { text: code }));
    } else if (boldA !== undefined || boldB !== undefined) {
      const strong = createElement('strong');
      appendInline(strong, boldA ?? boldB);
      parent.append(strong);
    } else if (italicA !== undefined || italicB !== undefined) {
      const emphasis = createElement('em');
      appendInline(emphasis, italicA ?? italicB);
      parent.append(emphasis);
    } else if (strike !== undefined) {
      parent.append(createElement('del', { text: strike }));
    } else if (imageUrl !== undefined) {
      // The page's security policy blocks other sites' images, so show what it is instead.
      parent.append(link(`[image: ${imageAlt || imageUrl}]`, imageUrl));
    } else if (linkUrl !== undefined) {
      parent.append(link(linkText, linkUrl));
    } else if (bareUrl !== undefined) {
      parent.append(link(bareUrl, bareUrl));
    } else {
      parent.append(whole);
    }
    cursor = match.index + whole.length;
  }
  if (cursor < text.length) parent.append(text.slice(cursor));
}

function inlineElement(tag, text) {
  const element = createElement(tag);
  appendInline(element, text);
  return element;
}

const isTableDivider = (line) => /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(line) && line.includes('-');
const tableCells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((cell) => cell.trim());

function buildList(lines, ordered) {
  const list = createElement(ordered ? 'ol' : 'ul');
  lines.forEach((line) => {
    const text = line.replace(/^\s*(?:[-*+]|\d+[.)])\s+/, '');
    const task = /^\[( |x|X)\]\s+(.*)$/.exec(text);
    if (task) {
      const item = createElement('li');
      const box = createElement('input', { attributes: { type: 'checkbox', disabled: '' } });
      box.checked = task[1].toLowerCase() === 'x';
      item.append(box, ' ');
      appendInline(item, task[2]);
      list.append(item);
    } else {
      list.append(inlineElement('li', text));
    }
  });
  return list;
}

export function renderMarkdown(source) {
  const fragment = document.createDocumentFragment();
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  let index = 0;

  const takeWhile = (test) => {
    const taken = [];
    while (index < lines.length && test(lines[index])) {
      taken.push(lines[index]);
      index += 1;
    }
    return taken;
  };

  while (index < lines.length) {
    const line = lines[index];
    const fence = /^\s*(```+|~~~+)/.exec(line);
    const heading = /^(#{1,6})\s+(.*?)\s*#*$/.exec(line);
    if (!line.trim()) {
      index += 1;
    } else if (fence) {
      index += 1;
      const body = takeWhile((current) => !current.trim().startsWith(fence[1]));
      index += 1;
      const pre = createElement('pre');
      pre.append(createElement('code', { text: body.join('\n') }));
      fragment.append(pre);
    } else if (heading) {
      fragment.append(inlineElement(`h${heading[1].length}`, heading[2]));
      index += 1;
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      fragment.append(createElement('hr'));
      index += 1;
    } else if (/^\s*>/.test(line)) {
      const body = takeWhile((current) => /^\s*>/.test(current)).map((current) => current.replace(/^\s*>\s?/, ''));
      const quote = createElement('blockquote');
      quote.append(renderMarkdown(body.join('\n')));
      fragment.append(quote);
    } else if (/^\s*[-*+]\s+/.test(line)) {
      fragment.append(buildList(takeWhile((current) => /^\s*[-*+]\s+/.test(current)), false));
    } else if (/^\s*\d+[.)]\s+/.test(line)) {
      fragment.append(buildList(takeWhile((current) => /^\s*\d+[.)]\s+/.test(current)), true));
    } else if (line.includes('|') && index + 1 < lines.length && isTableDivider(lines[index + 1])) {
      const header = tableCells(line);
      index += 2;
      const rows = takeWhile((current) => current.includes('|') && current.trim());
      const table = createElement('table');
      const head = createElement('tr');
      header.forEach((cell) => head.append(inlineElement('th', cell)));
      const thead = createElement('thead');
      thead.append(head);
      const tbody = createElement('tbody');
      rows.forEach((row) => {
        const element = createElement('tr');
        tableCells(row).forEach((cell) => element.append(inlineElement('td', cell)));
        tbody.append(element);
      });
      table.append(thead, tbody);
      fragment.append(table);
    } else {
      const body = takeWhile((current) => current.trim()
        && !/^\s*(```|~~~|#{1,6}\s|>|[-*+]\s|\d+[.)]\s)/.test(current));
      if (body.length === 0) {
        body.push(line);
        index += 1;
      }
      fragment.append(inlineElement('p', body.join(' ')));
    }
  }
  return fragment;
}
