import { showCandidates } from './candidates.js';
import { showFaces } from './faces.js';
import { showHeld } from './held.js';

const pages = { faces: showFaces, candidates: showCandidates, held: showHeld };
let leave = null;

async function open() {
  const name = location.hash.slice(1) in pages ? location.hash.slice(1) : 'faces';
  leave?.abort();
  const visit = (leave = new AbortController());
  for (const link of document.querySelectorAll('nav a')) {
    link.ariaCurrent = link.dataset.page === name ? 'page' : null;
  }
  const page = document.getElementById('page');
  page.replaceChildren(el('p', { className: 'message' }, '正在打开…'));
  scrollTo(0, 0);
  try {
    await pages[name](page, visit.signal);
  } catch (error) {
    if (visit.signal.aborted) return;
    page.replaceChildren(
      el('div', { className: 'message' }, el('p', {}, error.message), el('button', { onclick: open }, '再试一次')),
    );
  }
}

/** Create an element. Text children are always inserted as text, never as HTML. */
export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null));
  return node;
}

/** A picture that loads only when it is near the screen, with a plain-words placeholder. */
export function picture(src, missing) {
  const box = el('span', { className: 'picture' });
  const placeholder = () => {
    box.classList.add('missing');
    box.replaceChildren(missing);
  };
  if (src) box.append(el('img', { loading: 'lazy', decoding: 'async', alt: '', onerror: placeholder, src }));
  else placeholder();
  return box;
}

export function monthText(month) {
  if (!month) return '时间不清楚';
  const [y, m] = month.split('-').map(Number);
  return `${y}年${m}月`;
}

export function ageText(months) {
  if (months < 0) return '出生前';
  if (months === 0) return '刚出生';
  const years = Math.floor(months / 12);
  const rest = months % 12;
  if (!years) return `${rest} 个月`;
  return rest ? `${years} 岁 ${rest} 个月` : `${years} 岁`;
}

export function dateText(item) {
  const [y, m, d] = item.taken_at.slice(0, 10).split('-').map(Number);
  return `${y}年${m}月${d}日${item.date_unsure ? '（日期可能不准）' : ''}`;
}

/** The card nearest below or above the current one, also across months. Returns its index or null. */
export function nextRow(cards, current, direction) {
  const at = (card) => card.getBoundingClientRect();
  const from = at(cards[current]);
  let best = null;
  for (let i = current + direction; cards[i]; i += direction) {
    if (!cards[i].offsetParent) continue;
    const box = at(cards[i]);
    if (Math.abs(box.top - from.top) < 5) continue;
    if (best && Math.abs(box.top - best.top) >= 5) break;
    const distance = Math.abs(box.left - from.left);
    if (!best || distance < best.distance) best = { index: i, top: box.top, distance };
  }
  return best?.index ?? null;
}

let noticeTimer;
export function notice(text) {
  const box = document.getElementById('notice');
  box.textContent = text;
  // A popover opened now sits above an open dialog.
  box.hidePopover();
  box.showPopover();
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => box.hidePopover(), 5000);
}

export async function getJson(url, signal) {
  return readJson(await fetch(url, { signal }).catch(offline));
}

// One change at a time, in click order, so quick clicks cannot overtake each other.
let queue = Promise.resolve();
export function postJson(url, body) {
  const result = queue.then(async () =>
    readJson(
      await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }).catch(offline),
    ),
  );
  queue = result.catch(() => {});
  return result;
}

/** Resolves once every change made so far has been answered. */
export function settled() {
  return queue;
}

function offline() {
  throw new Error('连不上了。请看看启动页面的那个窗口是不是关掉了。');
}

async function readJson(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error ?? '出了点问题，请再试一次。');
  return data;
}

addEventListener('hashchange', open);
open();
