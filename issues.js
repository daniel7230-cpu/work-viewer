// 태블릿에서 이슈 등록·수정·완료. 일정앱의 이슈 목록에 대시보드와 같은 양식으로 적으면
// PC 대시보드가 가져갑니다. 연결이 없으면 이 기기에 두었다가 연결되면 보냅니다.
const ISSUE_FIELDS = [['vendor', '업체'], ['floor', '층'], ['location', '위치'], ['category', '분류'], ['cause', '원인'], ['owner', '담당'], ['action', '조치']];
const ISSUE_LINE = /^\s*(상태|업체|층|위치|분류|원인|담당|조치)\s*[:：](.*)$/;
const PRIORITY = {'긴급': 5, '보통': 0, '낮음': 1};
const ISSUE_LIST_NAMES = ['이슈', 'issue', 'issues', '이슈관리', '현장이슈'];
// PC 가 올린 자료가 없을 때 쓰는 대시보드의 처음 목록
const FIRST_CHOICES = {categories: ['간섭', '안전', '품질', '자재', '도면', '기계'], causes: ['시공사', '발주처', '설계', '타공종', '자재 공급']};
const EDIT_KEYS = ['title', 'due', 'urgency', 'doing', ...ISSUE_FIELDS.map(f => f[0]), 'detail'];
const KEY_NAME = {title: '이슈 내용', due: '기한', urgency: '긴급도', doing: '상태', detail: '상세 내용', ...Object.fromEntries(ISSUE_FIELDS)};
let ops = load('viewer-issues', []);
let editing = null;

const keepOps = () => save('viewer-issues', ops);
const oneLine = value => String(value || '').replace(/\s*\n\s*/g, ' ').trim().slice(0, 500);
const cleanDetail = value => String(value || '').replace(/\r/g, '').split('\n').map(line => line.replace(/\s+$/, ''))
  .map(line => (ISSUE_LINE.test(line) ? '· ' + line.trim() : line)).join('\n').trim().slice(0, 3000);
// 일정앱에서 고친 글에 붙는 역슬래시를 지움 (파일 경로가 있는 줄은 그대로)
const unescapeMarks = text => String(text || '').replace(/\r\n/g, '\n').split('\n')
  .map(line => (/[A-Za-z]:\\(?!\\)/.test(line) ? line : line.replace(/\\([!-\/:-@\[-`{-~])/g, '$1'))).join('\n');

function compose(f){
  const lines = ISSUE_FIELDS.map(([key, name]) => `${name}: ${f[key] || ''}`);
  lines.push('상태: ' + (f.doing ? '조치중' : '미해결'));
  if (f.detail) lines.push('', f.detail);
  return lines.join('\n');
}
// 대시보드와 같은 방식으로 일정앱 항목을 읽음
function readTask(task){
  const f = Object.fromEntries(ISSUE_FIELDS.map(([key]) => [key, ''])), rest = [];
  const names = Object.fromEntries(ISSUE_FIELDS.map(([key, name]) => [name, key]));
  let doing = false;
  for (const line of unescapeMarks(task[task.kind === 'CHECKLIST' ? 'desc' : 'content']).split('\n')) {
    const found = ISSUE_LINE.exec(line);
    if (!found) { rest.push(line); continue; }
    const value = found[2].trim();
    if (found[1] === '상태') {
      const word = value.replace(/ /g, '');
      if (word === '조치중' || word === '진행중') doing = true;
      else if (!['', '미해결', '완료'].includes(word)) rest.push('· ' + line.trim());
    } else if (value) { const key = names[found[1]]; f[key] = f[key] ? `${f[key]} / ${value}` : value; }
  }
  const priority = task.priority || 0;
  return {...f, title: (task.title || '').trim(), due: dueOf(task), urgency: priority >= 5 ? '긴급' : priority === 1 ? '낮음' : '보통',
    doing, detail: cleanDetail(rest.join('\n'))};
}
function dueOf(task){
  const text = task.dueDate || task.startDate;
  if (!text) return '';
  const when = new Date(String(text).replace(/([+-]\d\d)(\d\d)$/, '$1:$2'));
  return isNaN(when) ? '' : `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}`;
}
function dueFields(day){
  if (!day) return {startDate: null, dueDate: null};
  const [y, m, d] = day.split('-').map(Number), shift = -new Date(y, m - 1, d).getTimezoneOffset();
  const stamp = `${day}T00:00:00${shift >= 0 ? '+' : '-'}${pad(Math.floor(Math.abs(shift) / 60))}${pad(Math.abs(shift) % 60)}`;
  return {startDate: stamp, dueDate: stamp, isAllDay: true, timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone};
}

// PC 가 올린 이슈에, 이 기기에서 보냈지만 아직 올라오지 않은 변경을 겹쳐 본 모습
const fromData = i => ({...Object.fromEntries(ISSUE_FIELDS.map(([key]) => [key, i[key] || ''])), title: i.title, due: i.due || '',
  urgency: i.urgency || '보통', doing: i.status === '조치중', detail: i.detail || ''});
const opsFor = i => ops.filter(op => op.type !== 'new' && i.task && op.task.id === i.task.id);
const current = i => opsFor(i).filter(op => op.type === 'edit' && !op.error).reduce((f, op) => ({...f, ...op.changes}), fromData(i));
const newOps = () => ops.filter(op => op.type === 'new' && !(op.taskId && data && data.issues.some(i => i.task && i.task.id === op.taskId)));
// 새로 등록한 이슈에 이어서 고친 것까지 겹쳐 본 모습
const newEdits = op => ops.filter(o => o.type === 'edit' && op.taskId && o.task.id === op.taskId);
const currentNew = op => newEdits(op).filter(o => !o.error).reduce((f, o) => ({...f, ...o.changes}), op.fields);
function opState(op){
  if (op.error) return `보내지 못함: ${op.error}`;
  return op.sent ? '보냄 · PC 반영 전' : '보내기 전 (연결되면 보내요)';
}
const OP_WORD = {new: '등록', edit: '수정', done: '완료 처리'};

// PC 에서 올린 자료에 반영된 것은 목록에서 뺌
function dropReflectedIssues(){
  const left = ops.filter(op => {
    if (!op.sent || op.error || !data) return true;
    if (data.at > op.sentAt) return false;   // 보낸 뒤에 PC 가 다시 올림 (올리기 전에 이슈를 먼저 맞춤)
    const found = data.issues.find(i => i.task && i.task.id === (op.taskId || op.task.id));
    if (op.type === 'new') return !found;
    if (!found) return true;
    if (op.type === 'done') return found.status !== '완료';
    const now = fromData(found);
    return !Object.entries(op.changes).every(([key, value]) => now[key] === value);
  });
  if (left.length !== ops.length) { ops = left; keepOps(); }
}

class Refused extends Error {}
async function issueTarget(){
  if (data && data.issueList) return data.issueList;
  // PC 에서 올린 자료가 없으면 이름으로 찾음
  const found = ((await tick('GET', '/project')) || []).find(p => !p.closed && ISSUE_LIST_NAMES.includes(word(p.name).toLowerCase()));
  if (!found) throw new Refused('일정앱에 "이슈" 목록이 없어요.');
  return found.id;
}
async function sendOne(op){
  if (op.type === 'new') {
    const target = await issueTarget();
    const make = () => ({title: op.fields.title, content: compose(op.fields), priority: PRIORITY[op.fields.urgency] || 0,
      ...(op.fields.due ? dueFields(op.fields.due) : {})});
    let made = null;
    if (op.tried) {   // 지난번에 보냈는데 답을 못 받았을 수 있어, 같은 것이 있는지 먼저 확인
      const there = await tick('GET', `/project/${encodeURIComponent(target)}/data`);
      for (const body of [op.attempt, op.previous, make()].filter(Boolean)) {
        made = ((there && there.tasks) || []).find(t => t.title === body.title && t.content === body.content);
        if (made) { op.attempt = body; break; }
      }
    }
    if (!made) {
      op.tried = true; op.attempt = make(); keepOps();
      made = await tick('POST', '/task', {projectId: target, ...op.attempt});
    }
    if (!made || !made.id) throw new Failed('일정앱에 등록한 결과를 확인하지 못했어요.', 0);
    // 보내는 사이(또는 지난번에 보낸 뒤) 고친 내용이 있으면 이어서 반영
    for (let latest = make(); JSON.stringify(latest) !== JSON.stringify(op.attempt); latest = make()) {
      op.previous = op.attempt; op.attempt = latest; keepOps();
      made = {...made, ...(latest.dueDate ? {} : dueFields('')), ...latest, projectId: made.projectId || target};
      await tick('POST', `/task/${encodeURIComponent(made.id)}`, made);
    }
    op.taskId = made.id; op.project = made.projectId || target;
    return;
  }
  const path = `/project/${encodeURIComponent(op.task.project || await issueTarget())}/task/${encodeURIComponent(op.task.id)}`;
  const task = await tick('GET', path);
  if (!task || !task.id || task.deleted) throw new Refused('일정앱에서 삭제된 이슈예요.');
  if (op.type === 'done') {
    if (!task.status) await tick('POST', `${path}/complete`);
    return;
  }
  if (task.status) throw new Refused('이미 완료 처리된 이슈예요.');
  const there = readTask(task);
  const clash = Object.keys(op.changes).filter(key => there[key] !== op.base[key] && there[key] !== op.changes[key]);
  if (clash.length) throw new Refused(`다른 곳에서 먼저 바뀌었어요 (${clash.map(k => KEY_NAME[k]).join(', ')}). [동기화]한 뒤 다시 고쳐 주세요.`);
  const next = {...there, ...op.changes}, body = {...task};
  if ('title' in op.changes) body.title = next.title;
  if (Object.keys(op.changes).some(k => !['title', 'due', 'urgency'].includes(k))) body[task.kind === 'CHECKLIST' ? 'desc' : 'content'] = compose(next);
  if ('urgency' in op.changes) body.priority = PRIORITY[next.urgency] || 0;
  if ('due' in op.changes) Object.assign(body, dueFields(next.due));
  await tick('POST', `/task/${encodeURIComponent(task.id)}`, body);
}
async function sendIssues(){
  for (const op of ops.filter(o => !o.sent && !o.error)) {
    try { await sendOne(op); op.sent = true; op.sentAt = stampNow(); }
    catch (e) {
      if (e instanceof Refused) op.error = e.message;
      else if (e.status === 404) op.error = '일정앱에서 이슈를 찾지 못했어요.';
      else throw e;   // 연결 문제: 다음에 다시
    }
    keepOps();
  }
}
const stampNow = () => { const d = new Date(); return `${today()} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
const newId = () => [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(16).padStart(2, '0')).join('');

async function queueIssue(op){
  ops.push({uid: newId(), sent: false, error: '', ...op});
  if (!keepOps()) { ops.pop(); alert('이 기기에 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.'); return false; }
  draw();
  try { await sendAll(); say(''); }
  catch (e) { say(`이 기기에 저장했어요. 연결되면 보내요. (${e.message})`); }
  draw();
  return true;
}
function removeOp(op){
  if (!confirm(op.sent ? '목록에서만 지워요. 이미 보낸 내용은 그대로예요. 지울까요?' : '보내지 않은 내용을 지울까요?')) return;
  ops = ops.filter(o => o !== op); keepOps(); $('detail').close(); draw();
}
const opBox = op => {
  const what = op.type === 'edit' ? Object.keys(op.changes).map(k => KEY_NAME[k]).join(', ') : '';
  const box = add(el('div', 'memo' + (op.sent && !op.error ? '' : ' waiting'), `${OP_WORD[op.type]}${what ? ` (${what})` : ''}`), el('small', '', opState(op)));
  // 보내지 못한 수정은 적었던 내용을 보여 줌
  if (op.type === 'edit' && op.error) add(box, el('small', '', Object.entries(op.changes)
    .map(([key, value]) => `${KEY_NAME[key]}: ${key === 'doing' ? (value ? '조치중' : '미해결') : value}`).join('\n')));
  if (!op.sent || op.error || op.type === 'new') add(box, button('지우기', () => removeOp(op)));
  return box;
};

// ---------------------------------------------------------------- 입력 창
function fillSelect(id, names, value){
  const all = value && !names.includes(value) ? [...names, value] : names;
  $(id).replaceChildren(new Option('선택 안 함', ''), ...all.map(n => new Option(n, n))); $(id).value = value || '';
}
function openIssueForm(issue, fresh){
  const known = data || {issues: [], equips: [], floors: [], ...FIRST_CHOICES};
  const f = fresh ? currentNew(fresh) : issue ? current(issue) : {title: '', due: '', urgency: '보통', doing: false, detail: '', ...Object.fromEntries(ISSUE_FIELDS.map(([k]) => [k, '']))};
  editing = fresh ? {fresh, base: f, label: f.title} : issue ? {task: issue.task, base: f, label: f.title} : null;
  $('i-head').textContent = editing ? '이슈 수정' : '이슈 등록';
  for (const key of ['title', 'vendor', 'floor', 'location', 'owner', 'action', 'detail', 'due']) $('i-' + key).value = f[key] || '';
  $('i-urgency').value = f.urgency; $('i-doing').value = f.doing ? 'doing' : 'open';
  fillSelect('i-category', known.categories || [], f.category); fillSelect('i-cause', known.causes || [], f.cause);
  const options = (id, values) => $(id).replaceChildren(...[...new Set(values.filter(Boolean))].map(v => new Option(v, v)));
  options('l-vendor', [...known.issues.map(i => i.vendor), ...known.equips.map(e => e.vendor)]);
  options('l-floor', [...known.floors, ...known.issues.map(i => i.floor)]);
  options('l-owner', known.issues.map(i => i.owner));
  $('i-error').textContent = '';
  if ($('detail').open) $('detail').close();
  $('issue').showModal(); if (!editing) $('i-title').focus();
}
function readForm(){
  const f = {title: oneLine($('i-title').value).slice(0, 200), due: $('i-due').value, urgency: $('i-urgency').value, doing: $('i-doing').value === 'doing',
    detail: cleanDetail($('i-detail').value)};
  for (const [key] of ISSUE_FIELDS) f[key] = oneLine($('i-' + key).value);
  return f;
}
async function submitIssue(ev){
  ev.preventDefault();
  const f = readForm();
  if (!f.title) { $('i-error').textContent = '이슈 내용을 적어 주세요.'; return; }
  if (!editing) { $('issue').close(); await queueIssue({type: 'new', fields: f, label: f.title}); return; }
  const op = editing.fresh;
  if (op && (op.error || !op.sent)) {   // 아직 보내지 않은 새 이슈는 보낼 내용을 바꿈 (보내는 중이었으면 이어서 반영됨)
    if (op.error) Object.assign(op, {sent: false, tried: false, error: ''});
    Object.assign(op, {fields: f, label: f.title});
    $('issue').close();
    if (!keepOps()) alert('이 기기에 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.');
    draw();
    try { await sendAll(); say(''); }
    catch (e) { say(`이 기기에 저장했어요. 연결되면 보내요. (${e.message})`); }
    draw();
    return;
  }
  // 바꾼 칸만 보냄
  const changes = Object.fromEntries(EDIT_KEYS.filter(k => f[k] !== readable(editing.base, k)).map(k => [k, f[k]]));
  const base = Object.fromEntries(Object.keys(changes).map(k => [k, editing.base[k]]));
  $('issue').close();
  const task = op ? {id: op.taskId, project: op.project || (data && data.issueList) || ''} : editing.task;
  if (Object.keys(changes).length) await queueIssue({type: 'edit', task, changes, base, label: editing.label});
}
// 입력 칸에 넣었다가 다시 읽었을 때의 모양 (손대지 않은 칸이 바뀐 것으로 보이지 않게)
function readable(f, key){
  if (key === 'detail') return cleanDetail(f.detail);
  if (key === 'title') return oneLine(f.title).slice(0, 200);
  if (key === 'due' || key === 'urgency' || key === 'doing') return f[key];
  return oneLine(f[key]);
}
const dirtyForm = () => { const f = readForm(), base = editing ? editing.base : null;
  return base ? EDIT_KEYS.some(k => f[k] !== readable(base, k)) : !!(f.title || f.detail || f.location || f.action); };
$('issueForm').onsubmit = submitIssue;
const closeIssue = () => { if (!dirtyForm() || confirm('저장하지 않은 내용이 있어요. 닫을까요?')) $('issue').close(); };
$('i-close').onclick = closeIssue;
$('issue').addEventListener('cancel', ev => { ev.preventDefault(); closeIssue(); });
