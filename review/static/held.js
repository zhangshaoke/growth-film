import { ageText, dateText, el, getJson, nextRow, notice, picture, postJson, settled } from './app.js';

const LABELS = { unclothed: '光身子', medical: '医院', bath: '洗澡' };
// A second Enter right after the first is a slip, and would let a month through that nobody looked at.
const RELEASE_PAUSE_MS = 700;

export async function showHeld(page, signal) {
  const { items } = await getJson('/api/held', signal);
  if (!items.length) {
    page.replaceChildren(done());
    return;
  }

  // Per photo: banned = marked 不用; gone = finished, no longer on the page.
  const months = [];
  const undoStack = [];
  let label = null;
  let current = 0;
  let viewer = null;
  let lastRelease = 0;
  let busy = false;

  items.forEach((item, index) => {
    Object.assign(item, { index, banned: false, saved: false, pending: 0, gone: false });
    if (months.at(-1)?.month !== item.month) months.push({ month: item.month, items: [] });
    item.group = months.at(-1);
    item.group.items.push(item);
  });

  const left = el('p', {});
  const filters = el('div', { className: 'filters' });
  const undoButton = el('button', { onclick: undo, disabled: true }, '撤销上一步（Z）');
  const jump = el('nav', { className: 'month-list', ariaLabel: '按月龄跳转' });
  const finished = el('div', { hidden: true });
  const sections = months.map((group) => {
    group.jump = el('button', { onclick: () => select(shown(group)[0].index) });
    jump.append(group.jump);
    group.left = el('span', { className: 'progress' });
    group.button = el('button', { className: 'release', onclick: () => release(group) });
    group.section = el(
      'section',
      { className: 'held-month' },
      el('div', { className: 'held-head' }, el('h2', {}, ageText(group.month), group.left), group.button),
      el('div', { className: 'cards small' }, ...group.items.map(card)),
    );
    return group.section;
  });
  const tools = el(
    'div',
    { className: 'tools candidate-tools' },
    left,
    filters,
    el('p', { className: 'keys' }, '点照片＝不用，再点一下取消　方向键移动　空格 不用　F 看大图　回车 其余放行'),
    undoButton,
  );
  page.replaceChildren(
    tools,
    el('div', { className: 'candidate-layout held' }, jump, el('div', {}, ...sections, finished)),
  );
  // The toolbar wraps in a narrow window, and the month headings stick right below it.
  const resized = new ResizeObserver(() => page.style.setProperty('--bar', `${tools.offsetHeight}px`));
  resized.observe(tools);
  signal.addEventListener('abort', () => resized.disconnect());
  paint();
  items[0].card.classList.add('current');
  addEventListener('keydown', onKey, { signal });
  signal.addEventListener('abort', () => viewer?.close());

  function visible(item) {
    return !item.gone && (!label || item.label === label);
  }

  function shown(group) {
    return group.items.filter(visible);
  }

  function open(item) {
    return !item.gone && !item.banned;
  }

  function card(item) {
    item.card = el(
      'article',
      { className: 'card' },
      el(
        'button',
        {
          className: 'photo',
          // Arrow keys move between photos, so space and Enter must never land on a focused photo.
          tabIndex: -1,
          title: '不用',
          onclick: (event) => {
            event.currentTarget.blur();
            select(item.index, false);
            toggle(item);
          },
        },
        picture(item.image ? `/image/thumb/${item.media}` : null, '没有图'),
        el('span', { className: 'badge' }, LABELS[item.label] ?? '其他'),
        el('span', { className: 'ban-tag' }, '不用'),
      ),
      el(
        'p',
        {},
        dateText(item),
        el('button', { className: 'enlarge', tabIndex: -1, onclick: () => (select(item.index, false), openViewer()) }, '放大'),
      ),
    );
    return item.card;
  }

  function paint() {
    for (const item of items) {
      item.card.hidden = !visible(item);
      item.card.classList.toggle('banned', item.banned);
    }
    for (const group of months) {
      const here = shown(group);
      const waiting = here.filter(open).length;
      group.section.hidden = group.jump.hidden = !here.length;
      group.left.textContent = `还剩 ${waiting} 张`;
      group.button.textContent = waiting ? `其余放行（${waiting} 张${label ? LABELS[label] : ''}）` : '看完了，下一个月';
      group.jump.replaceChildren(ageText(group.month), el('small', {}, String(waiting)));
    }
    const waiting = items.filter(open);
    left.textContent = `还剩 ${waiting.length} 张`;
    filters.replaceChildren(
      ...[[null, '全部'], ...Object.entries(LABELS)].map(([key, text]) => {
        const count = key ? waiting.filter((i) => i.label === key).length : waiting.length;
        return el('button', { ariaPressed: String(label === key), onclick: () => setLabel(key) }, `${text} ${count}`);
      }),
    );
    const none = !items.some(visible);
    finished.hidden = !none;
    if (none) finished.replaceChildren(label && waiting.length ? el('p', { className: 'message' }, `${LABELS[label]}的都看完了。`) : done());
    undoButton.disabled = !undoStack.length;
    viewer?.classList.toggle('banned', items[current].banned);
  }

  function setLabel(key) {
    label = key;
    paint();
    if (!visible(items[current])) selectFirst(items[current].group);
    else select(current, true, 'start');
  }

  /** Go to the first photo still shown after this month, or start again from the top. */
  function selectFirst(group) {
    const next = items.find((i) => visible(i) && i.month > group.month) ?? items.find(visible);
    if (next) select(next.index, true, 'start');
  }

  function select(index, scroll = true, block = 'nearest') {
    items[current].card.classList.remove('current');
    current = index;
    const item = items[current];
    item.card.classList.add('current');
    if (scroll) (block === 'start' ? item.group.section : item.card).scrollIntoView({ block });
    if (viewer) paintViewer();
  }

  function step(by) {
    for (let i = current + by; items[i]; i += by) if (visible(items[i])) return select(i);
  }

  function stepRow(direction) {
    const next = nextRow(items.map((item) => item.card), current, direction);
    if (next !== null) select(next);
  }

  function toggle(item) {
    if (!visible(item)) return;
    return setBanned(item, !item.banned, true);
  }

  async function setBanned(item, banned, canUndo) {
    item.banned = banned;
    item.pending += 1;
    paint();
    let saved = true;
    try {
      const result = await postJson('/api/mark', { media: item.media, [banned ? 'add' : 'remove']: ['ban'] });
      item.saved = result.marks.includes('ban');
      if (canUndo) undoStack.push({ undo: () => setBanned(item, !banned, false), items: [item] });
    } catch (error) {
      saved = false;
      notice(`没有记住：${error.message}`);
    }
    item.pending -= 1;
    if (!item.pending) {
      item.banned = item.saved;
      // Its month may have been finished meanwhile; a photo without a decision must come back.
      if (!item.banned && !saved) item.gone = false;
    }
    paint();
    return saved;
  }

  async function release(group) {
    if (busy || Date.now() - lastRelease < RELEASE_PAUSE_MS) return;
    busy = true;
    try {
      const here = shown(group);
      // A photo that could not be shown has not been looked at, so it stays.
      const unseen = here.filter((i) => open(i) && i.card.querySelector('.missing'));
      const media = here.filter((i) => open(i) && !unseen.includes(i)).map((i) => i.media);
      const released = media.length
        ? new Set((await postJson('/api/release', { month: group.month, media })).released)
        : new Set();
      const finishedNow = here.filter((i) => released.has(i.media) || i.banned);
      finishedNow.forEach((i) => (i.gone = true));
      if (finishedNow.length) undoStack.push({ undo: () => undoRelease([...released]), items: finishedNow });
      if (unseen.length) notice(`有 ${unseen.length} 张没有图，先留着没放行。`);
      else if (released.size < media.length) notice('有几张刚刚变了，请刷新页面再看一下。');
      paint();
      selectFirst(group);
    } catch (error) {
      notice(`没有记住：${error.message}`);
    } finally {
      busy = false;
      lastRelease = Date.now();
    }
  }

  async function undoRelease(media) {
    try {
      if (media.length) await postJson('/api/release/undo', { media });
      return true;
    } catch (error) {
      notice(`没有撤销：${error.message}`);
      return false;
    }
  }

  async function undo() {
    if (busy) return;
    busy = true;
    try {
      // Wait for the saves already on their way, so undo always means the last step.
      await settled();
      const last = undoStack.pop();
      if (!last) return;
      if (await last.undo()) {
        last.items.forEach((i) => (i.gone = false));
        if (!last.items.some(visible)) label = null;
        paint();
        select(last.items[0].index, true, last.items.length > 1 ? 'start' : 'nearest');
      } else {
        undoStack.push(last);
        paint();
      }
    } finally {
      busy = false;
    }
  }

  function openViewer() {
    if (viewer || !visible(items[current])) return;
    viewer = el('dialog', { className: 'viewer', onclose: () => (viewer.remove(), (viewer = null)) });
    document.body.append(viewer);
    paintViewer();
    viewer.showModal();
  }

  function paintViewer() {
    const item = items[current];
    const button = (text, onclick) => el('button', { tabIndex: -1, onclick }, text);
    const ban = button('不用（空格）', () => toggle(item));
    ban.className = 'mark ban';
    viewer.replaceChildren(
      el('div', { className: 'viewer-photo' }, picture(item.image ? `/image/photo/${item.media}` : null, '没有图')),
      el(
        'div',
        { className: 'viewer-bar' },
        button('‹ 上一张', () => step(-1)),
        el('span', {}, `${ageText(item.month)} · ${dateText(item)} · ${LABELS[item.label] ?? '其他'}`),
        ban,
        button('下一张 ›', () => step(1)),
        button('关闭', () => viewer.close()),
      ),
    );
    viewer.classList.toggle('banned', item.banned);
  }

  function onKey(event) {
    if (event.altKey || event.ctrlKey || event.shiftKey || (event.metaKey && event.key !== 'z')) return;
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    // Buttons reached with the Tab key keep their own space and Enter.
    if ((key === ' ' || key === 'Enter') && !viewer && event.target.closest('button, a')) return;
    const once = { ' ': () => toggle(items[current]), z: undo, f: () => (viewer ? viewer.close() : openViewer()) };
    // Enter does nothing in the enlarged view, where the rest of the month is out of sight.
    once.Enter = () => !viewer && visible(items[current]) && release(items[current].group);
    const moves = {
      ArrowRight: () => step(1),
      ArrowLeft: () => step(-1),
      ArrowDown: () => (viewer ? step(1) : stepRow(1)),
      ArrowUp: () => (viewer ? step(-1) : stepRow(-1)),
    };
    if (key in moves) moves[key]();
    else if (key in once) event.repeat || once[key]();
    else return;
    event.preventDefault();
  }
}

function done() {
  return el(
    'div',
    { className: 'message' },
    el('h1', {}, '没有要看的了'),
    el('p', {}, '电脑觉得不适合用的照片会先拦在这里，等你看一眼。现在一张都没有。'),
  );
}
