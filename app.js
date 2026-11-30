// PC 대시보드가 일정앱 "보기용" 목록에 올린 자료를 보여 주고, 메모는 "탭메모" 목록으로 보냅니다.
// 안전품질 목록·등록·수정은 safety.js, 이슈 등록·수정·완료는 issues.js, 회의록 작성은 notes.js 에 있습니다.
// 자료와 토큰은 이 기기의 브라우저에만 저장합니다. 일정앱에서 읽은 값은 모두 글자로만 화면에 넣습니다.
const API = 'https://api.ticktick.com/open/v1';
const VIEW_LIST = '보기용', MEMO_LIST = '탭메모', MEMO_NAME = '📝탭메모';
const $ = id => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const add = (parent, ...kids) => { parent.append(...kids.filter(Boolean)); return parent; };
const button = (text, run, cls) => { const b = el('button', cls, text); b.type = 'button'; b.onclick = run; return b; };
const load = (key, fallback) => { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } };
const save = (key, value) => { try { value === null ? localStorage.removeItem(key) : localStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; } };

let token = load('viewer-token', '');
let data = load('viewer-data', null);
let fetched = load('viewer-fetched', '');
let memos = load('viewer-memos', []);
let tab = load('viewer-tab', 'equip');
let byFloor = load('viewer-by-floor', false);
const filter = {floor: '', state: '', group: '', open: true, words: '', noteType: '', archive: false};
let busy = false, sending = false, shown = null, tried = 0, fixing = null;

const pad = n => String(n).padStart(2, '0');
const today = () => { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; };
const short = day => { if (!day) return ''; const [y, m, d] = day.split('-').map(Number); return y === new Date().getFullYear() ? `${m}/${d}` : `${String(y).slice(2)}/${m}/${d}`; };

function say(text){ $('message').textContent = text || ''; $('message').hidden = !text; }

// ---------------------------------------------------------------- 일정앱
class Failed extends Error { constructor(message, status){ super(message); this.status = status; } }
async function tick(method, path, body){
  let response;
  try {
    response = await fetch(API + path, {method, cache: 'no-store', headers: {Authorization: `Bearer ${token}`, ...(body ? {'Content-Type': 'application/json'} : {})},
      body: body ? JSON.stringify(body) : undefined});
  } catch { throw new Failed('인터넷에 연결하지 못했어요.', 0); }
  if (response.status === 401) throw new Failed('일정앱 토큰이 올바르지 않거나 만료됐어요.', 401);
  if (response.status === 429) throw new Failed('일정앱 요청이 너무 많아요. 잠시 뒤에 다시 눌러 주세요.', 429);
  if (!response.ok) throw new Failed(`일정앱이 오류를 돌려줬어요. (${response.status})`, response.status);
  const text = await response.text();
  try { return text.trim() ? JSON.parse(text) : null; }
  catch { throw new Failed('일정앱의 답을 읽지 못했어요.', response.status); }
}
const word = name => String(name || '').replace(/[^0-9A-Za-z가-힣]/g, '');
const findList = (lists, name) => (lists || []).find(p => !p.closed && word(p.name) === name);

// "#view1 올림번호 n/전체 시각" 다음 줄부터가 자료. 한 번에 올린 것이 모두 있는 가장 새 묶음을 씀
async function decode(tasks){
  const groups = new Map();
  for (const task of tasks) {
    const lines = String(task.content || '').split('\n');
    const at = lines.findIndex(line => line.startsWith('#view1 '));
    if (at < 0) continue;
    const [, key, part, when] = lines[at].trim().split(/\s+/);
    const [n, total] = String(part).split('/').map(Number);
    const id = `${when} ${key}`;
    if (!groups.has(id)) groups.set(id, {total, parts: new Map()});
    groups.get(id).parts.set(n, lines.slice(at + 1).join('').replace(/\s+/g, ''));
  }
  const whole = [...groups.keys()].sort().reverse().find(id => groups.get(id).parts.size === groups.get(id).total);
  if (!whole) throw new Failed(groups.size ? 'PC에서 올리는 중이거나 일부만 올라왔어요. 잠시 뒤에 [동기화]를 다시 눌러 주세요.' : 'PC 대시보드에서 [올리기]를 먼저 눌러 주세요.', 404);
  const group = groups.get(whole);
  const packed = Array.from({length: group.total}, (_, i) => group.parts.get(i + 1)).join('');
  const bytes = Uint8Array.from(atob(packed), c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  const result = JSON.parse(await new Response(stream).text());
  if (result.v !== 1) throw new Failed('PC와 앱의 버전이 달라요.', 409);
  return result;
}

async function refresh(){
  if (busy || !token) return;
  busy = true; tried = Date.now(); $('refresh').disabled = true; $('refresh').textContent = '동기화 중…'; say('');
  try {
    await sendAll();
    const lists = await tick('GET', '/project');
    const list = findList(lists, VIEW_LIST);
    if (!list) throw new Failed('PC 대시보드에서 [올리기]를 먼저 눌러 주세요.', 404);
    const content = await tick('GET', `/project/${encodeURIComponent(list.id)}/data`);
    data = await decode((content && content.tasks) || []);
    const now = new Date();
    fetched = `${short(today())} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
    dropReflected();
    dropReflectedSafety();
    dropReflectedIssues();
    dropReflectedNotes();
    dropReflectedNoteEdits();
    if (!save('viewer-data', data) || !save('viewer-fetched', fetched)) say('이 기기에 저장하지 못했어요. 인터넷이 없으면 내용이 보이지 않을 수 있어요.');
  } catch (e) {
    if (e.status === 401) { say(''); showSetup(e.message); }
    else say(data ? `${e.message} 마지막으로 불러온 내용을 보여 줘요.`
      : e.status === 404 ? `${e.message} 안전품질·이슈 등록과 회의록 작성은 지금도 할 수 있어요.` : e.message);
  }
  busy = false; $('refresh').disabled = false; $('refresh').textContent = '동기화';
  draw();
}

// ---------------------------------------------------------------- 메모
// 보내기는 한 번에 하나씩 차례로 (같은 것이 두 번 가지 않게)
let queue = Promise.resolve(), flying = 0;
function sendAll(){
  flying++;
  const run = queue.catch(() => {}).then(async () => { await sendMemos(); await sendSafety(); await sendIssues(); await sendNotes(); await sendNoteEdits(); });
  queue = run;
  return run.finally(() => { flying--; });
}
const memoMark = m => `[탭 ${Number(m.day.slice(5, 7))}/${Number(m.day.slice(8))} ${m.clock}] ${m.text.split('\n')[0].trim()}`;
function reflected(m){
  if (!data) return false;
  if (m.kind === 'equip') return !!data.equips.find(e => e.id === m.id)?.notes.some(n => n[1].includes(memoMark(m)));
  if (m.kind === 'safety') return !!data.safety.find(s => s.id === m.id)?.note.includes(memoMark(m));
  return !!data.issues.find(i => i.id === m.id)?.detail.includes(memoMark(m));
}
function dropReflected(){ const left = memos.filter(m => !(m.sent && reflected(m))); if (left.length !== memos.length) { memos = left; save('viewer-memos', memos); } }
async function sendMemos(){
  if (sending || !token || !memos.some(m => !m.sent)) return;
  sending = true;
  try {
    let list = findList(await tick('GET', '/project'), MEMO_LIST);
    if (!list) list = await tick('POST', '/project', {name: MEMO_NAME, kind: 'TASK'});
    for (const m of memos.filter(x => !x.sent)) {
      // 메모마다 고유 번호를 넣어, 같은 것이 두 번 가도 PC에는 한 번만 붙음
      m.tried = true; save('viewer-memos', memos);
      await tick('POST', '/task', {projectId: list.id, title: `[메모] ${m.label}`.slice(0, 200),
        content: `#memo ${m.kind} ${m.id} ${m.day} ${m.clock} ${m.uid}\n${m.text}`});
      m.sent = true; save('viewer-memos', memos);
    }
  } finally { sending = false; }
}
async function addMemo(){
  const text = $('d-text').value.replace(/\r/g, '').trim();
  if (!text || !shown) return;
  const now = new Date(), random = crypto.getRandomValues(new Uint8Array(8));
  const memo = {uid: [...random].map(b => b.toString(16).padStart(2, '0')).join(''), kind: shown.kind, id: shown.id, label: shown.label,
    text, day: today(), clock: `${pad(now.getHours())}:${pad(now.getMinutes())}`, sent: false};
  const old = fixing && memos.includes(fixing) && !fixing.sent && !fixing.tried && fixing.kind === shown.kind && fixing.id === shown.id ? fixing : null;
  const before = old && old.text;
  if (old) old.text = text; else memos.push(memo);
  if (!save('viewer-memos', memos)) { if (old) old.text = before; else memos.pop(); alert('이 기기에 저장하지 못했어요. 메모를 다른 곳에 복사해 두세요.'); return; }
  fixing = null;
  $('d-text').value = ''; drawMemos(); draw();
  try { await sendAll(); say(''); }
  catch (e) { say(`메모는 이 기기에 저장했어요. 연결되면 보내요. (${e.message})`); }
  drawMemos(); draw();
}
const memosFor = (kind, id) => memos.filter(m => m.kind === kind && m.id === id);
function drawMemos(){
  if (!shown) return;
  const list = memosFor(shown.kind, shown.id);
  $('d-memos').replaceChildren(...list.map(m => {
    const box = el('div', 'memo' + (m.sent ? '' : ' waiting'), m.text);
    add(box, el('small', '', `${short(m.day)} ${m.clock} · ${m.sent ? '보냄 · PC 반영 전' : '보내기 전 (연결되면 보내요)'}`));
    if (!m.sent && !m.tried) add(box, button('고치기', () => { fixing = m; $('d-text').value = m.text; $('d-text').focus(); }));
    if (!m.sent) add(box, button('지우기', () => { memos = memos.filter(x => x !== m); save('viewer-memos', memos); drawMemos(); draw(); }));
    return box;
  }));
}

// ---------------------------------------------------------------- 화면
const matches = (words, ...values) => !words || values.join(' ').toLowerCase().includes(words.toLowerCase());
function cell(row, content, cls){ const td = el('td', cls); if (content instanceof Node) td.append(content); else td.textContent = content ?? ''; row.append(td); return td; }
function table(headers, rows){
  const t = el('table'), head = el('tr');
  add(head, ...headers.map(h => el('th', '', h)));
  add(t, add(el('thead'), head), add(el('tbody'), ...rows));
  return add(el('div', 'scroll'), t);
}
function openRow(cells, run){
  const row = el('tr'); row.tabIndex = 0; row.onclick = run;
  row.onkeydown = ev => { if (ev.key === 'Enter') run(); };
  cells(row); return row;
}
const waitingTag = (kind, id) => { const n = memosFor(kind, id).length; return n ? el('span', 'tag', `탭 메모 ${n}`) : null; };

function stageText([plan, actual]){
  if (actual) return el('span', 'ok', `✓ ${short(actual)}`);
  if (plan === '-') return el('span', 'dim', '해당없음');
  if (!plan) return el('span', 'dim', '미정');
  return el('span', plan < today() ? 'bad' : '', short(plan) + (plan < today() ? ' 지연' : ''));
}
// 대시보드와 같은 기준: 입고 전인데 입고예정일이나 입고검사 예정일이 요청일보다 늦으면 "늦음"
function isLate(e){ const later = [e.av, e.si[0] === '-' ? '' : e.si[0]].filter(Boolean).sort().pop(); return !e.si[1] && !!e.rq && !!later && later > e.rq; }
function equipRow(e){
  return openRow(row => {
    cell(row, e.gong);
    cell(row, add(el('span'), el('span', '', e.name || '(이름 없음)'), waitingTag('equip', e.id)), 'wide');
    cell(row, byFloor ? e.kind : e.floor);
    cell(row, e.qty); cell(row, e.vendor); cell(row, e.scope);
    cell(row, short(e.rq));
    cell(row, add(el('span', isLate(e) ? 'bad' : '', short(e.av) || (e.rq ? '미정' : '')), isLate(e) ? el('span', 'tag bad', '늦음') : null));
    cell(row, stageText(e.fi)); cell(row, stageText(e.si));
    cell(row, e.notes.length ? `${short(e.notes[0][0])} ${e.notes[0][1]}${e.notes.length > 1 ? ` 외 ${e.notes.length - 1}건` : ''}` : '', 'wide');
  }, () => openDetail('equip', e.id, `${e.name || '(이름 없음)'} · ${e.floor || '층 미정'}`, [
    ['공종', e.gong], ['종류', e.kind], ['층', e.floor], ['수량', e.qty], ['Vendor', e.vendor], ['Scope', e.scope], ['MR No.', e.mr], ['PO No.', e.po],
    ['입고요청일', e.rq], ['입고예정일', e.av], ['공장검사', stageText(e.fi)], ['입고검사', stageText(e.si)]], ['비고 기록', e.notes.map(([d, t]) => [short(d), t])]));
}
function drawEquip(){
  const list = data.equips.filter(e => (!filter.floor || (e.floor || '미지정') === filter.floor)
    && matches(filter.words, e.name, e.vendor, e.scope, e.gong, e.kind, e.floor, e.mr, e.po, ...e.notes.map(n => n[1])));
  const key = byFloor ? 'floor' : 'kind', order = byFloor ? data.floors : data.kinds;
  const slabs = byFloor && !filter.words ? data.slabs.filter(s => !filter.floor || s[0] === filter.floor) : [];
  const names = [...new Set([...order, ...list.map(e => e[key] || '미지정'), ...slabs.map(s => s[0])])];
  const groups = names.map(name => {
    const inside = list.filter(e => (e[key] || '미지정') === name), top = slabs.filter(s => s[0] === name);
    if (!inside.length && !top.length) return null;
    const rows = [...top.map(([, part, start, end]) => {
      const row = el('tr', 'slab'), td = el('td', '', `${part}   시작 ${short(start) || '미정'}  ~  마지막 ${short(end) || '미정'}`);
      td.colSpan = 11; row.append(td); return row;
    }), ...inside.map(equipRow)];
    return add(el('section', 'group'), el('h2', '', `${name} (${inside.length})`),
      table(['공종', '기자재명', byFloor ? '종류' : '층', '수량', 'Vendor', 'Scope', '입고요청', '입고예정', '공장검사', '입고검사', '비고'], rows));
  }).filter(Boolean);
  return groups.length ? groups : [el('p', 'empty', '보여 줄 장비가 없어요.')];
}
// 구분이 생기기 전의 PC 가 올린 자료는 모두 안전
const safetyGroup = s => s.group || '안전';
const safetyLabel = s => `${safetyGroup(s)}-${s.no}`;
function drawIssue(){
  const list = (data ? data.issues : []).filter(i => (!filter.open || i.status !== '완료') && matches(filter.words, i.title, i.vendor, i.floor, i.location, i.owner, i.category, i.action, i.detail));
  const fresh = newOps().filter(op => { const f = currentNew(op); return matches(filter.words, f.title, f.vendor, f.floor, f.location, f.owner, f.detail); });
  if (!list.length && !fresh.length) return [el('p', 'empty', '보여 줄 이슈가 없어요.')];
  const columns = (row, f, status, title) => {
    cell(row, status, status === '완료' ? 'ok' : ''); cell(row, f.urgency, f.urgency === '긴급' ? 'bad' : '');
    cell(row, title, 'wide');
    cell(row, f.vendor); cell(row, [f.floor, f.location].filter(Boolean).join(' '), 'wide'); cell(row, f.owner);
    cell(row, short(f.due), f.due && f.due < today() && status !== '완료' ? 'bad' : '');
    cell(row, f.action, 'wide');
  };
  const added = fresh.map(op => openRow(row => {
    const f = currentNew(op), last = newEdits(op).pop();
    columns(row, f, f.doing ? '조치중' : '미해결', add(el('span'), el('span', '', f.title),
      el('span', 'tag' + (op.error ? ' bad' : ''), op.error ? '보내지 못함' : op.sent ? '새 이슈 · PC 반영 전' : '새 이슈 · 보내기 전'),
      last ? el('span', 'tag' + (last.error ? ' bad' : ''), last.error ? '수정 보내지 못함' : last.sent ? '수정 보냄' : '수정 보내기 전') : null));
  }, () => openNewIssue(op)));
  const rows = list.map(i => openRow(row => {
    const mine = opsFor(i), last = mine[mine.length - 1];
    columns(row, i, i.status, add(el('span'), el('span', '', i.title), waitingTag('issue', i.id),
      last ? el('span', 'tag' + (last.error ? ' bad' : ''), last.error ? '보내지 못함' : `${OP_WORD[last.type]} ${last.sent ? '보냄' : '보내기 전'}`) : null));
  }, () => openIssueDetail(i)));
  return [table(['상태', '긴급도', '이슈', '업체', '위치', '담당', '기한', '조치'], [...added, ...rows])];
}
const issueFields = (f, status) => [['상태', status], ['긴급도', f.urgency], ['기한', f.due], ['업체', f.vendor], ['층', f.floor], ['위치', f.location],
  ['분류', f.category], ['원인', f.cause], ['담당', f.owner], ['조치', f.action], ['상세 내용', f.detail]];
function openIssueDetail(i){
  const mine = opsFor(i), finishing = mine.some(op => op.type === 'done' && !op.error);
  const boxes = mine.map(opBox);
  if (i.status !== '완료' && !finishing) {
    boxes.push(i.task ? add(el('div', 'acts'), button('수정', () => openIssueForm(i)),
      button('완료 처리', async () => {
        if (!confirm(`'${i.title}' 이슈를 완료 처리할까요?`)) return;
        $('detail').close();
        await queueIssue({type: 'done', task: i.task, label: i.title});
      }, 'primary'))
      : el('p', 'dim', '이 이슈는 PC에서 일정앱 이슈 목록과 맞춘 뒤 [올리기]를 다시 눌러야 고칠 수 있어요.'));
  }
  openDetail('issue', i.id, i.title, [...issueFields(i, i.status), ['등록일', i.created], ['완료일', i.doneAt]], null, boxes);
}
function openNewIssue(op){
  const f = currentNew(op), canFix = !op.sent || op.error || op.taskId;
  openDetail('new', op.uid, f.title, issueFields(f, f.doing ? '조치중' : '미해결'), null,
    [opBox(op), ...newEdits(op).map(opBox), ...(canFix ? [add(el('div', 'acts'), button('수정', () => openIssueForm(null, op)))] : [])]);
}

function openDetail(kind, id, label, fields, history, extra){
  shown = {kind, id, label}; fixing = null;
  $('d-ops').replaceChildren(...(extra || []));
  $('d-memo-area').hidden = kind === 'new'; $('d-save').hidden = kind === 'new';
  $('d-title').textContent = label;
  $('d-fields').replaceChildren(...fields.filter(([, v]) => v !== '' && v !== undefined).flatMap(([name, value]) => {
    const dd = el('dd'); if (value instanceof Node) dd.append(value); else dd.textContent = value;
    return [el('dt', '', name), dd];
  }));
  $('d-history').replaceChildren(...(history && history[1].length ? [el('h3', '', history[0]), ...history[1].map(([when, text]) => add(el('div', 'memo', text), el('small', '', when)))] : []));
  $('d-text').value = ''; drawMemos(); $('detail').showModal();
}

function pick(label, values, current, run){
  const s = el('select'); s.setAttribute('aria-label', label);
  s.append(new Option(`${label} 전체`, ''), ...values.map(v => new Option(v, v)));
  s.value = values.includes(current) ? current : ''; s.onchange = () => run(s.value); return s;
}
function segment(options, current, run){
  const box = el('span', 'seg');
  for (const [text, value] of options) { const b = button(text, () => run(value)); b.setAttribute('aria-pressed', value === current); box.append(b); }
  return box;
}
function drawBars(){
  const counts = data ? {equip: data.equips.length, safety: data.safety.length, issue: data.issues.filter(i => i.status !== '완료').length,
    ...(data.notes ? {note: data.notes.filter(n => !closedNote(n)).length} : {})} : {};
  $('tabs').replaceChildren(...[['equip', '기계설치'], ['safety', '안전품질'], ['issue', '이슈'], ['note', '회의록']].map(([key, name]) => {
    const b = button(key in counts ? `${name} ${counts[key]}` : name, () => { tab = key; save('viewer-tab', tab); filter.words = ''; draw(); });
    b.setAttribute('aria-pressed', tab === key); return b;
  }));
  const search = el('input'); search.type = 'search'; search.id = 'search'; search.placeholder = '검색'; search.setAttribute('aria-label', '검색'); search.value = filter.words;
  search.oninput = () => { filter.words = search.value.trim(); drawView(); };
  const register = button('+ 이슈 등록', () => openIssueForm(null), 'primary');
  const record = button('+ 안전품질 등록', () => openSafetyForm(null), 'primary');
  const bar = tab === 'note' ? [...(data && data.notes ? [
      segment([['전체', ''], ['주간', '주간'], ['안건', '안건'], ['메모', '메모']], filter.noteType, v => { filter.noteType = v; draw(); }),
      segment([['진행', false], ['보관함', true]], filter.archive, v => { filter.archive = v; draw(); })] : []),
    search, button('+ 회의록 작성', () => openNoteForm(null), 'primary')]
    : !data ? (tab === 'issue' ? [search, register] : tab === 'safety' ? [search, record] : []) : tab === 'equip' ? [
    segment([['종류별', false], ['층별', true]], byFloor, v => { byFloor = v; save('viewer-by-floor', v); draw(); }),
    pick('층', [...new Set([...data.floors, ...data.equips.map(e => e.floor || '미지정')])], filter.floor, v => { filter.floor = v; draw(); }), search]
    : tab === 'safety' ? [segment([['전체', ''], ['안전', '안전'], ['품질', '품질']], filter.group, v => { filter.group = v; draw(); }),
      pick('확인 상태', [...new Set(data.safety.map(s => s.confirm))], filter.state, v => { filter.state = v; draw(); }), search, record]
    : [segment([['미해결', true], ['완료 포함', false]], filter.open, v => { filter.open = v; draw(); }), search, register];
  $('filters').replaceChildren(...bar);
}
function drawView(){
  $('view').replaceChildren(...(tab === 'note' ? drawNotes() : tab === 'issue' ? drawIssue() : tab === 'safety' ? drawSafety()
    : !data ? [el('p', 'empty', 'PC 대시보드에서 [올리기]를 하면 보여요. 안전품질·이슈 등록과 회의록 작성은 지금도 할 수 있어요.')]
    : drawEquip()));
}
function draw(){
  const waiting = memos.filter(m => !m.sent).length, held = ops.filter(op => !op.sent && !op.error).length;
  const unsent = notes.filter(n => (!n.sent || n.next) && !n.error).length + noteOps.filter(op => !op.sent && !op.error).length;
  const records = safetyOps.filter(op => !op.sent && !op.error).length;
  $('stamp').textContent = [data ? `PC에서 올린 시각 ${data.at.slice(5, 16).replace('-', '/')} · 불러온 시각 ${fetched}` : 'PC에서 올린 자료 없음',
    waiting && `보내기 전 메모 ${waiting}`, records && `보내기 전 안전품질 ${records}`, held && `보내기 전 이슈 ${held}`, unsent && `보내기 전 회의록 ${unsent}`].filter(Boolean).join(' · ');
  drawBars(); drawView();
}

function showSetup(error){
  $('app').hidden = true; $('setup').hidden = false; $('setup-error').textContent = error || '';
  if ($('detail').open) $('detail').close();
}
function showApp(){ $('setup').hidden = true; $('app').hidden = false; draw(); }

$('connect').onsubmit = async ev => {
  ev.preventDefault();
  const typed = $('token').value.trim(), go = ev.target.querySelector('button');
  if (!typed) { $('setup-error').textContent = '토큰을 넣어 주세요.'; return; }
  token = typed; go.disabled = true; $('setup-error').textContent = '';
  try {
    await tick('GET', '/project');
    save('viewer-token', token); $('token').value = ''; showApp(); refresh();
  } catch (e) { token = ''; $('setup-error').textContent = e.message; }
  go.disabled = false;
};
$('refresh').onclick = refresh;
$('options').onclick = () => {
  const waiting = memos.filter(m => !m.sent).length + safetyOps.filter(op => !op.sent).length + ops.filter(op => !op.sent).length + notes.filter(n => !n.sent || n.next).length + noteOps.filter(op => !op.sent).length + Object.keys(editDrafts).length + (load('viewer-draft', null) ? 1 : 0);
  $('s-note').textContent = waiting ? `아직 보내지 않은 메모·안전품질·이슈·회의록이 ${waiting}건 있어요. 지우면 사라져요.` : '연결을 끊으면 이 기기에 저장한 토큰과 자료를 지워요. 일정앱과 PC의 내용은 그대로예요.';
  $('settings').showModal();
};
$('s-close').onclick = () => $('settings').close();
$('s-clear').onclick = () => {
  if (!confirm('이 기기에 저장한 토큰, 자료, 메모를 지울까요?')) return;
  for (const key of ['viewer-token', 'viewer-data', 'viewer-fetched', 'viewer-memos', 'viewer-safety', 'viewer-issues', 'viewer-notes', 'viewer-draft', 'viewer-note-edits', 'viewer-edit-drafts']) save(key, null);
  token = ''; data = null; memos = []; safetyOps = []; ops = []; notes = []; noteOps = []; editDrafts = {}; fetched = ''; $('settings').close(); showSetup('');
};
$('d-close').onclick = () => $('detail').close();
$('d-save').onclick = addMemo;
// 메모를 적던 중에는 뒤로 가기·Esc 로 닫기 전에 확인
$('detail').addEventListener('cancel', ev => { if ($('d-text').value.trim() && !confirm('저장하지 않은 메모가 있어요. 닫을까요?')) ev.preventDefault(); });
$('d-close').onclick = () => { if (!$('d-text').value.trim() || confirm('저장하지 않은 메모가 있어요. 닫을까요?')) $('detail').close(); };
// 앱을 열어 두면 5분마다, 다시 볼 때, 연결됐을 때 알아서 맞춤. 무언가 적는 중이면 화면을 건드리지 않음
const AUTO_MS = 5 * 60 * 1000;
function autoSync(gap){
  if (!token || document.hidden || $('app').hidden || document.querySelector('dialog[open]') || document.activeElement?.id === 'search' || Date.now() - tried < gap) return;
  refresh();
}
setInterval(() => autoSync(AUTO_MS), 30000);
document.addEventListener('visibilitychange', () => autoSync(60000));
addEventListener('online', () => sendAll().then(draw).catch(() => draw()).then(() => autoSync(60000)));
if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js').catch(() => {});
// 처음 화면은 issues.js, safety.js, notes.js 까지 읽은 뒤에 띄움 (notes.js 끝)
