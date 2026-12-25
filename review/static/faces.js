import { el, getJson, monthText, notice, picture, postJson } from './app.js';

const ROLES = [
  ['child', '孩子'],
  ['mom', '妈妈'],
  ['dad', '爸爸'],
  ['grandparent', '祖辈'],
  ['family', '家人'],
  ['other', '不是'],
];
const SMALL_GROUP = 5;
const ROWS_PER_BATCH = 30;
const FACES_PER_MONTH = 36;

export async function showFaces(page, signal) {
  const data = await getJson('/api/groups', signal);
  const { groups } = data;
  for (const group of groups) group.saved = group.role;
  if (!groups.length) {
    page.replaceChildren(el('p', { className: 'message' }, '还没有找到人脸。等照片整理好以后再来看看。'));
    return;
  }

  const summary = el('section', { className: 'summary' });
  const list = el('section', { className: 'groups' });
  const more = el('div', { className: 'more' });
  const small = groups.filter((g) => g.faces < SMALL_GROUP).length;
  const onlyOpen = el('input', { type: 'checkbox', onchange: restart });
  const withSmall = el('input', { type: 'checkbox', onchange: restart });
  page.replaceChildren(
    summary,
    el(
      'div',
      { className: 'tools' },
      el('p', {}, '这一组是谁？点一下就记住，再点一下取消。孩子小时候和现在可能分在好几组，都点“孩子”就行。'),
      el('label', {}, onlyOpen, '只看还没认的'),
      small ? el('label', {}, withSmall, `也显示不到 ${SMALL_GROUP} 张脸的小组（${small} 组）`) : null,
    ),
    list,
    more,
  );

  let shown = [];
  let next = 0;
  const watcher = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && addRows(), {
    rootMargin: '1200px',
  });
  signal.addEventListener('abort', () => watcher.disconnect());

  function restart() {
    shown = groups.filter((g) => (withSmall.checked || g.faces >= SMALL_GROUP) && !(onlyOpen.checked && g.role));
    next = 0;
    list.replaceChildren();
    if (!shown.length) list.append(el('p', { className: 'message' }, '这里的都认完了。'));
    addRows();
  }

  function addRows() {
    list.append(...shown.slice(next, next + ROWS_PER_BATCH).map(row));
    next += ROWS_PER_BATCH;
    // Observing again makes the watcher fire once more if the end is still near the screen.
    watcher.disconnect();
    if (next < shown.length) watcher.observe(more);
  }

  function row(group) {
    const open = () => openGroup(group);
    return el(
      'article',
      { className: 'group' },
      el(
        'div',
        { className: 'group-head' },
        el(
          'div',
          {},
          el('h2', {}, group.name || '没起名字'),
          el('p', {}, `${group.photos} 张照片 · ${group.faces} 张脸 · ${range(group)}`),
        ),
        roleButtons(group),
      ),
      el(
        'button',
        { className: 'faces', onclick: open, ariaLabel: '按月份看这一组' },
        ...group.samples.map((id) => picture(`/image/face/${id}`, '没有图')),
        el('span', { className: 'open-hint' }, '按月份看 ›'),
      ),
    );
  }

  function roleButtons(group) {
    const buttons = ROLES.map(([role, text]) =>
      el('button', { className: `role ${role}`, onclick: () => setRole(group, group.role === role ? null : role) }, text),
    );
    const box = el('div', { className: 'roles' }, ...buttons);
    const paint = () => {
      if (!box.isConnected && box.dataset.used) return group.painters.delete(paint);
      box.dataset.used = 'yes';
      buttons.forEach((b, i) => (b.ariaPressed = String(ROLES[i][0] === group.role)));
    };
    (group.painters ??= new Set()).add(paint);
    paint();
    return box;
  }

  async function setRole(group, role) {
    const change = (group.change = Symbol());
    group.role = role;
    group.painters.forEach((paint) => paint());
    try {
      data.timeline = (await postJson('/api/role', { group: group.id, role })).timeline;
      group.saved = role;
    } catch (error) {
      // Go back to what is really stored, unless a newer click is already on its way.
      if (group.change === change) group.role = group.saved;
      group.painters.forEach((paint) => paint());
      notice(`没有记住：${error.message}`);
    }
    if (!signal.aborted) paintSummary();
  }

  function paintSummary() {
    const mine = groups.filter((g) => g.role === 'child').sort((a, b) => (a.first ?? '').localeCompare(b.first ?? ''));
    const months = data.timeline;
    if (!mine.length || !months.length) {
      summary.replaceChildren(
        el('h1', {}, '孩子的照片'),
        el('p', { className: 'hint' }, '还没有选。在下面找到孩子的脸，点“孩子”，这里就会按月份排出来。'),
      );
      return;
    }
    const total = months.reduce((sum, m) => sum + m.photos, 0);
    const empty = months.filter((m) => !m.photos).length;
    const top = Math.max(...months.map((m) => m.photos));
    const scroll = summary.querySelector('.chips')?.scrollLeft ?? 0;
    const chips = el(
      'div',
      { className: 'chips' },
      ...mine.map((g) =>
        el(
          'div',
          { className: 'chip' },
          el(
            'button',
            { className: 'chip-open', onclick: () => openGroup(g), ariaLabel: '按月份看这一组' },
            picture(g.samples.length ? `/image/face/${g.samples[g.samples.length >> 1]}` : null, '没有图'),
            el('span', {}, el('b', {}, g.name || '没起名字'), range(g)),
          ),
          el('button', { className: 'chip-remove', title: '取消“孩子”', onclick: () => setRole(g, null) }, '取消'),
        ),
      ),
    );
    summary.replaceChildren(
      el(
        'h1',
        {},
        '孩子的照片',
        el(
          'small',
          {},
          `已选 ${mine.length} 组，共 ${total} 张。${empty ? `有 ${empty} 个月还没有孩子的照片。` : '每个月都有。'}`,
        ),
      ),
      el('div', { className: 'months' }, ...months.map((m, i) => monthBar(m, i, top))),
      chips,
    );
    chips.scrollLeft = scroll;
  }

  function monthBar({ month, photos }, index, top) {
    const [year, m] = month.split('-').map(Number);
    const bar = el('span', { className: 'bar' });
    bar.style.height = photos ? `${Math.max(3, (photos / top) * 40)}px` : '';
    const text = `${monthText(month)}：${photos ? `${photos} 张` : '没有照片'}`;
    return el(
      'div',
      { className: photos ? 'month' : 'month empty', title: text, ariaLabel: text, role: 'img' },
      el('span', { className: 'count' }, String(photos)),
      bar,
      el('span', { className: 'tick' }, `${m}`),
      el('span', { className: 'year' }, index === 0 || m === 1 ? `${year}年` : ''),
    );
  }

  async function openGroup(group) {
    const body = el('div', { className: 'group-months' }, el('p', { className: 'message' }, '正在打开…'));
    const dialog = el(
      'dialog',
      { className: 'group-view', onclose: () => dialog.remove() },
      el(
        'div',
        { className: 'group-head' },
        el('button', { className: 'back', onclick: () => dialog.close() }, '‹ 返回'),
        el('div', {}, el('h2', {}, group.name || '没起名字'), el('p', {}, `${group.faces} 张脸 · ${range(group)}`)),
        roleButtons(group),
      ),
      body,
    );
    document.body.append(dialog);
    signal.addEventListener('abort', () => dialog.close());
    dialog.showModal();
    try {
      const { months } = await getJson(`/api/groups/${group.id}/months`, signal);
      body.replaceChildren(...months.map(monthSection));
      if (!months.length) body.append(el('p', { className: 'message' }, '这一组没有可以看的脸。'));
    } catch (error) {
      body.replaceChildren(el('p', { className: 'message' }, error.message));
    }
  }

  restart();
  paintSummary();
}

function monthSection({ month, faces }) {
  const tiles = (ids) => ids.map((id) => picture(`/image/face/${id}`, '没有图'));
  const grid = el('div', { className: 'face-grid' }, ...tiles(faces.slice(0, FACES_PER_MONTH)));
  const rest = faces.slice(FACES_PER_MONTH);
  const more = rest.length
    ? el('button', { onclick: () => (grid.append(...tiles(rest)), more.remove()) }, `再看 ${rest.length} 张`)
    : null;
  return el('section', {}, el('h3', {}, monthText(month), el('small', {}, `${faces.length} 张脸`)), grid, more);
}

function range({ first, last }) {
  return first === last ? monthText(first) : `${monthText(first)} – ${monthText(last)}`;
}
