import { ageText, dateText, el, getJson, nextRow, notice, picture, postJson, settled } from './app.js';

const MARKS = [
  ['ban', '不要用', '1'],
  ['no_ai', '别给 AI 看', '2'],
  ['star', '一定要', '3'],
];
const SEEN_KEY = 'gf-seen';
const SEEN_AFTER_MS = 800;

export async function showCandidates(page, signal) {
  const { items } = await getJson('/api/candidates', signal);
  if (!items.length) {
    page.replaceChildren(
      el(
        'div',
        { className: 'message' },
        el('h1', {}, '还没有候选照片'),
        el('p', {}, '先在“谁是孩子”里认好孩子。电脑挑出照片以后，这里会按孩子的月龄排好，再来看就行。'),
        el('a', { href: '#faces', className: 'button' }, '去认人'),
      ),
    );
    return;
  }

  const seen = new Set(readSeen());
  const undoStack = [];
  let current = 0;
  let viewer = null;

  const overall = el('p', {});
  const undoButton = el('button', { onclick: undo, disabled: true }, '撤销上一步（Z）');
  const months = [];
  items.forEach((item, index) => {
    item.index = index;
    item.saved = item.marks;
    item.pending = 0;
    if (months.at(-1)?.month !== item.month) months.push({ month: item.month, items: [] });
    item.group = months.at(-1);
    item.group.items.push(item);
  });

  // A photo counts as looked at once it has been well inside the screen for a moment.
  const timers = new Map();
  const watcher = new IntersectionObserver(
    (entries) => {
      for (const { target, isIntersecting } of entries) {
        clearTimeout(timers.get(target));
        if (isIntersecting) timers.set(target, setTimeout(() => markSeen(items[target.dataset.index]), SEEN_AFTER_MS));
      }
    },
    { threshold: 0.7 },
  );
  signal.addEventListener('abort', () => {
    watcher.disconnect();
    timers.forEach(clearTimeout);
    viewer?.close();
  });

  const jump = el('nav', { className: 'month-list', ariaLabel: '按月龄跳转' });
  const sections = months.map((group) => {
    group.progress = el('span', { className: 'progress' });
    group.jump = el('button', { onclick: () => select(group.items[0].index) });
    jump.append(group.jump);
    return el(
      'section',
      { className: 'candidate-month' },
      el('h2', {}, ageText(group.month), group.progress),
      el('div', { className: 'cards' }, ...group.items.map(card)),
    );
  });
  page.replaceChildren(
    el(
      'div',
      { className: 'tools candidate-tools' },
      overall,
      el('p', { className: 'keys' }, '方向键移动　1 不要用　2 别给 AI 看　3 一定要　回车看大图'),
      undoButton,
    ),
    el('div', { className: 'candidate-layout' }, jump, el('div', {}, ...sections)),
  );
  months.forEach(paintProgress);
  paintOverall();
  items[0].card.classList.add('current');
  addEventListener('keydown', onKey, { signal });

  function card(item) {
    item.card = el(
      'article',
      { className: 'card' },
      el(
        'button',
        { className: 'photo', ariaLabel: '看大图', onclick: () => (select(item.index), openViewer()) },
        photo(item),
        item.kind === 'photo' ? null : el('span', { className: 'badge' }, item.kind === 'video' ? '视频' : '实况'),
      ),
      el('p', {}, dateText(item), el('span', { className: 'ok-tag' }, '已放行')),
      markButtons(item),
    );
    item.card.dataset.index = item.index;
    paintItem(item);
    watcher.observe(item.card);
    return item.card;
  }

  function markButtons(item) {
    const buttons = MARKS.map(([mark, text]) => {
      const button = el('button', { className: `mark ${mark}`, onclick: () => toggle(item, mark) }, text);
      button.dataset.mark = mark;
      return button;
    });
    return el('div', { className: 'marks' }, ...buttons);
  }

  function paintItem(item) {
    for (const root of [item.card, viewer?.item === item ? viewer : null]) {
      root?.querySelectorAll('.mark').forEach((b) => (b.ariaPressed = String(item.marks.includes(b.dataset.mark))));
      root?.classList.toggle('banned', item.marks.includes('ban'));
      root?.classList.toggle('released', item.marks.includes('ok'));
    }
  }

  function toggle(item, mark) {
    if (item.index !== current) select(item.index, false);
    // Decide from what the owner sees at the moment of the click, not after earlier saves finish.
    const on = !item.marks.includes(mark);
    const optimistic = item.marks.filter((m) => m !== mark && !(on && excludes(mark, m)));
    item.marks = on ? [...optimistic, mark] : optimistic;
    paintItem(item);
    markSeen(item);
    return save(item, on ? { add: [mark] } : { remove: [mark] }, true);
  }

  async function save(item, change, canUndo) {
    item.pending += 1;
    let failed = false;
    try {
      const result = await postJson('/api/mark', { media: item.media, ...change });
      item.saved = result.marks;
      if (canUndo && (result.added.length || result.removed.length)) undoStack.push({ item, ...result });
    } catch (error) {
      failed = true;
      notice(`没有记住：${error.message}`);
    }
    item.pending -= 1;
    if (!item.pending) item.marks = item.saved;
    paintItem(item);
    paintProgress(item.group);
    undoButton.disabled = !undoStack.length;
    return !failed;
  }

  let undoing = false;
  async function undo() {
    // Wait for the saves already on their way, so undo always means the last click.
    if (undoing) return;
    undoing = true;
    try {
      await settled();
      const last = undoStack.pop();
      if (!last) return;
      select(last.item.index);
      const saved = await save(last.item, { add: last.removed, remove: last.added }, false);
      if (!saved) undoStack.push(last);
    } finally {
      undoing = false;
      undoButton.disabled = !undoStack.length;
    }
  }

  function select(index, scroll = true) {
    items[current].card.classList.remove('current');
    current = index;
    const { card } = items[current];
    card.classList.add('current');
    if (scroll) card.scrollIntoView({ block: 'center' });
    if (viewer) paintViewer();
  }

  function openViewer() {
    if (viewer) return;
    viewer = el('dialog', { className: 'viewer', onclose: () => (viewer.remove(), (viewer = null)) });
    document.body.append(viewer);
    paintViewer();
    viewer.showModal();
  }

  function paintViewer() {
    const item = items[current];
    viewer.item = item;
    viewer.replaceChildren(
      el('div', { className: 'viewer-photo' }, photo(item)),
      el(
        'div',
        { className: 'viewer-bar' },
        el('button', { onclick: () => step(-1), disabled: current === 0 }, '‹ 上一张'),
        el('span', {}, `${ageText(item.month)} · ${dateText(item)}`),
        markButtons(item),
        el('button', { onclick: () => step(1), disabled: current === items.length - 1 }, '下一张 ›'),
        el('button', { onclick: () => viewer.close() }, '关闭'),
      ),
    );
    paintItem(item);
    markSeen(item);
  }

  function step(by) {
    const next = Math.min(items.length - 1, Math.max(0, current + by));
    if (next !== current) select(next);
  }

  function stepRow(direction) {
    const next = nextRow(items.map((item) => item.card), current, direction);
    if (next !== null) select(next);
  }

  function onKey(event) {
    if (event.altKey || event.ctrlKey || (event.metaKey && event.key !== 'z') || event.shiftKey) return;
    const mark = MARKS.find(([, , key]) => key === event.key);
    if (event.repeat && (mark || event.key === 'z')) return;
    if (mark) toggle(items[current], mark[0]);
    else if (event.key.toLowerCase() === 'z') undo();
    else if (event.key === 'ArrowRight') step(1);
    else if (event.key === 'ArrowLeft') step(-1);
    else if (event.key === 'ArrowDown') viewer ? step(1) : stepRow(1);
    else if (event.key === 'ArrowUp') viewer ? step(-1) : stepRow(-1);
    // Enter on a focused button must still press that button.
    else if (event.key === 'Enter' && !viewer && !event.target.closest('button, a')) openViewer();
    else return;
    event.preventDefault();
  }

  function markSeen(item) {
    const key = seenKey(item);
    if (seen.has(key)) return;
    seen.add(key);
    try {
      localStorage.setItem(SEEN_KEY, JSON.stringify([...seen]));
    } catch {
      // Progress is a convenience; decisions are stored by the server.
    }
    paintProgress(item.group);
    paintOverall();
  }

  function paintProgress(group) {
    const looked = group.items.filter((i) => seen.has(seenKey(i))).length;
    const marks = MARKS.map(([mark, text]) => [text, group.items.filter((i) => i.marks.includes(mark)).length]);
    group.progress.textContent = [
      `看过 ${looked} / ${group.items.length}`,
      ...marks.filter(([, n]) => n).map(([text, n]) => `${text} ${n}`),
    ].join(' · ');
    const done = looked === group.items.length;
    group.jump.replaceChildren(ageText(group.month), el('small', {}, done ? '看完了' : `${looked} / ${group.items.length}`));
    group.jump.classList.toggle('done', done);
  }

  function paintOverall() {
    overall.textContent = `一共 ${items.length} 张，看过 ${items.filter((i) => seen.has(seenKey(i))).length} 张`;
  }
}

function excludes(a, b) {
  return (a === 'ban' && (b === 'star' || b === 'ok')) || (a === 'star' && b === 'ban');
}

function photo(item) {
  const missing = item.kind === 'video' ? '这段视频还没有预览图' : '这张照片还没有预览图';
  return picture(item.image ? `/image/photo/${item.media}` : null, missing);
}

/** A picture that only had a placeholder counts as new once its real preview exists. */
function seenKey(item) {
  return `${item.media}${item.image ? '' : '-'}`;
}

function readSeen() {
  try {
    const value = JSON.parse(localStorage.getItem(SEEN_KEY));
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}
