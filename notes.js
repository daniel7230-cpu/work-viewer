// 태블릿에서 회의록 작성과 지난 회의록 보기. 새 회의록은 일정앱 "회의록" 목록에 대시보드와 같은 양식으로 올리면
// PC 가 가져갑니다. 작성은 PC 의 [올리기] 없이도 되고, 쓰는 중인 내용은 이 기기에 계속 저장합니다.
// 지난 회의록은 PC 가 [올리기]로 올린 것을 보여 주고, 고친 칸만 PC 로 보냅니다.
const NOTE_TYPE = {weekly: '주간', topic: '안건', memo: '메모'};
const NOTE_LISTS_NAMES = ['회의록', '회의'];
// 대시보드가 칸 제목으로 알아보는 말. 본문에 같은 모양의 줄이 있으면 앞에 "- " 를 붙여 본문으로 남김
const NOTE_HEADS = new Set(('결정 결정사항 공유 공유전달 전달 전달사항 공유사항 요청 요청협조 협조 협조요청 요청사항 협의검토중 협의검토 협의 검토 검토중 논의 '
  + '미결 미결사항 우려 우려사항 리스크 액션 액션아이템 할일 action actions actionitems 변경이력 이력 회의내용 메모 본문 기타 내용').split(' '));
let notes = load('viewer-notes', []);
let noteEditing = null;

const keepNotes = () => save('viewer-notes', notes);
function isHeading(line){
  const text = line.trim();
  const marked = /^(?:#{1,6}\s*|[■▶]\s*)(.+)$/.exec(text) || /^\[([^\]]+)\]$/.exec(text) || /^\*\*(.+?)\*\*\s*[:：]?$/.exec(text) || /^([^-*•|]{1,14})[:：]$/.exec(text);
  return !!marked && NOTE_HEADS.has(marked[1].replace(/[^0-9A-Za-z가-힣]/g, '').toLowerCase());
}
const noteBody = text => String(text || '').replace(/\r/g, '').split('\n').map(line => line.replace(/\s+$/, ''))
  .map(line => (isHeading(line) ? '- ' + line.trim() : line)).join('\n').replace(/^\n+|\n+$/g, '');
const actionLines = text => String(text || '').split('\n').map(line => line.trim().replace(/^[-*•▪]\s*/, '')).filter(Boolean);
function composeNote(f){
  const lines = [`날짜: ${f.date}`];
  if (f.attendees) lines.push(`참석: ${f.attendees}`);
  if (f.type === 'topic') lines.push('상태: 진행 중');
  lines.push('', f.type === 'memo' ? '## 메모' : '## 회의 내용', noteBody(f.body));
  const actions = f.type === 'memo' ? [] : actionLines(f.actions);
  if (actions.length) lines.push('', '## 액션', ...actions.map(a => `- ${a}`));
  return lines.join('\n');
}
const noteTitle = f => `[${NOTE_TYPE[f.type]}] ${f.title}`;
const noteState = n => (n.error ? `보내지 못함: ${n.error}` : n.next ? '수정 보내기 전' : n.sent ? '보냄' : '보내기 전');

// ---- 보낸 회의록: PC 가 아직 가져가지 않았으면 일정앱의 항목을 바로 고침
const noteList = lists => (lists || []).filter(p => !p.closed && NOTE_LISTS_NAMES.includes(word(p.name)));
const sameTask = (task, f) => task.title === noteTitle(f) && String(task.content || '') === composeNote(f);
async function findSent(...versions){
  for (const list of noteList(await tick('GET', '/project'))) {
    const there = await tick('GET', `/project/${encodeURIComponent(list.id)}/data`);
    for (const f of versions) {
      const task = ((there && there.tasks) || []).find(t => sameTask(t, f));
      if (task) return {task, fields: f};
    }
  }
  return null;
}
async function sendChanged(){
  for (const n of notes.filter(n => n.sent && n.next && !n.error)) {
    const next = n.next, found = await findSent(next, n.fields);
    if (found && found.fields === n.fields) {
      await tick('POST', `/task/${encodeURIComponent(found.task.id)}`, {...found.task, title: noteTitle(next), content: composeNote(next)});
    }
    if (found) n.fields = next;
    else {   // PC 가 가져갔거나 다른 곳에서 바뀜: 덮어쓰지 않고 새 회의록으로 보내 적은 내용을 남김
      notes.push({uid: newId(), fields: {...next, title: `${next.title.slice(0, 130)} (태블릿에서 고친 내용)`}, sent: false, tried: false, error: '',
        why: '보낸 회의록이 그 사이 PC나 다른 곳에서 바뀌어, 고친 내용을 따로 보냈어요.'});
    }
    if (n.next === next) delete n.next;
    keepNotes();
  }
}

async function sendNotes(){
  if (!token) return;
  await sendChanged();
  const waiting = notes.filter(n => !n.sent && !n.error);
  if (!waiting.length) return;
  const late = () => notes.some(n => n.sent && n.next && !n.error);
  const lists = await tick('GET', '/project');
  const list = (lists || []).find(p => !p.closed && NOTE_LISTS_NAMES.includes(word(p.name)));
  for (const n of waiting) {
    if (!list) { n.error = '일정앱에 "회의록" 목록이 없어요. 일정앱에서 만든 뒤 [다시 보내기]를 눌러 주세요.'; keepNotes(); continue; }
    const body = {projectId: list.id, title: noteTitle(n.fields), content: composeNote(n.fields)};
    let made = null;
    if (n.tried) {   // 지난번에 보냈는데 답을 못 받았을 수 있어, 같은 것이 있는지 먼저 확인
      const there = await tick('GET', `/project/${encodeURIComponent(list.id)}/data`);
      made = ((there && there.tasks) || []).find(t => t.title === body.title && t.content === body.content);
    }
    n.tried = true; keepNotes();
    if (!made) made = await tick('POST', '/task', body);
    if (!made || !made.id) throw new Failed('일정앱에 등록한 결과를 확인하지 못했어요.', 0);
    n.sent = true; keepNotes();
  }
  if (late()) await sendChanged();   // 보내는 동안 고친 것
}

// ---------------------------------------------------------------- PC 회의록 고치기
// 고친 칸만 일정앱 "탭메모" 목록으로 보내면 PC 대시보드가 반영합니다. 그 사이 PC 에서 같은 칸이 바뀌었으면
// PC 는 원래 기록을 두고, 여기서 적은 내용을 메모로 따로 저장합니다.
const NOTE_NAME = {title: '제목', date: '날짜', attendees: '참석', body: '회의 내용', actions: '액션', history: '변경 이력'};
const NOTE_KEYS = Object.keys(NOTE_NAME);
const TYPE_KEY = Object.fromEntries(Object.entries(NOTE_TYPE).map(([key, name]) => [name, key]));
const NOTE_EDIT_LIMIT = 20000;
let noteOps = load('viewer-note-edits', []);
let editDrafts = load('viewer-edit-drafts', {});   // 고치던 내용: 회의록 번호 → {base, fields}
let pcEditing = null;
const keepNoteOps = () => save('viewer-note-edits', noteOps);
const actionText = ([text, owner, due, done]) => `[${done ? 'x' : ' '}] ${text}${owner || due ? ` | ${owner} | ${due}` : ''}`;
const pcFields = n => ({title: n.title, date: n.date || '', attendees: n.attendees || '', body: n.body || '', actions: n.actions.map(actionText).join('\n'), history: n.history || ''});
const noteOpsFor = id => noteOps.filter(op => op.id === id);
// PC 가 올린 회의록에, 이 기기에서 보냈지만 아직 올라오지 않은 수정을 겹쳐 본 모습
const currentNote = n => noteOpsFor(n.id).filter(op => !op.error).reduce((f, op) => ({...f, ...op.changes}), pcFields(n));
const textBlock = text => String(text || '').replace(/\r/g, '').split('\n').map(line => line.replace(/\s+$/, '')).join('\n').replace(/^\n+|\n+$/g, '');
const tidyNote = f => ({title: oneLine(f.title).slice(0, 180), date: f.date || '', attendees: oneLine(f.attendees).slice(0, 300), body: textBlock(f.body),
  actions: textBlock(f.actions).split('\n').filter(line => line.trim()).join('\n'), history: textBlock(f.history)});
const noteChanges = (f, base) => { const a = tidyNote(f), b = tidyNote(base); return NOTE_KEYS.filter(key => a[key] !== b[key]); };
// 담당·기한을 나누는 기호: | 또는 ₩ (대시보드의 ITEM_SPLIT 과 같은 규칙. 금액의 ₩ 는 나누지 않음)
const ACTION_SPLIT = /\s*\|\s*|(?<!^)\s*[₩￦](?<!\d{3}[₩￦])(?![)\]}.,\/])(?!(?!\d{1,2}[./-]\d{1,2}(?![\d억만천원,])|\d{4}[-./년]|\d{1,2}월)\d)\s*/;
// 액션 줄을 보기 좋게
const shownActions = text => String(text || '').split('\n').filter(line => line.trim()).map(line => {
  const [, mark, rest] = /^\s*(?:[-*•]\s*)?(?:\[([ xXvV✔]?)\])?\s*(.*)$/.exec(line);
  const [what, owner, due] = rest.split(ACTION_SPLIT).map(part => part.trim());
  return `${(mark || '').trim() ? '☑' : '☐'} ${what}${owner ? ` · ${owner}` : ''}${due ? ` · ${/^\d{4}-\d\d-\d\d$/.test(due) ? short(due) : due}` : ''}`;
}).join('\n');
const noteOpState = op => (op.error ? `반영 안 됨: ${op.error}` : op.sent ? '보냄 · PC 반영 전' : '보내기 전 (연결되면 보내요)');
const noteOpTag = op => el('span', 'tag' + (op.error ? ' bad' : ''), op.error ? '반영 안 됨' : `수정 · ${op.sent ? 'PC 반영 전' : '보내기 전'}`);

// 긴 회의록도 일정앱 설명 한 칸에 들어가도록 압축해서 보냄
async function noteEditContent(op){
  const raw = JSON.stringify({id: op.id, changes: op.changes, base: op.base});
  const bytes = new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer());
  let text = '';
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return ['태블릿에서 고친 회의록이에요. 고치거나 지우지 마세요.', `#note1 ${op.uid}`, btoa(text)].join('\n');
}
async function sendNoteEdits(){
  const waiting = noteOps.filter(op => !op.sent && !op.error);
  if (!waiting.length || !token) return;
  let list = findList(await tick('GET', '/project'), MEMO_LIST);
  if (!list) list = await tick('POST', '/project', {name: MEMO_NAME, kind: 'TASK'});
  for (const op of waiting) {
    // 고유 번호가 있어, 같은 것이 두 번 가도 PC에는 한 번만 반영됨
    const made = await tick('POST', '/task', {projectId: list.id, title: `[회의록 수정] ${op.label}`.slice(0, 200), content: await noteEditContent(op)});
    if (!made || !made.id) throw new Failed('일정앱에 보낸 결과를 확인하지 못했어요.', 0);
    op.sent = true; keepNoteOps();
  }
}
// PC 가 올린 처리 결과로, 반영된 것은 빼고 반영하지 못한 것은 이유를 남김
function dropReflectedNoteEdits(){
  const results = new Map(((data && data.tab) || []).map(([uid, ok, why]) => [uid, {ok, why}]));
  noteOps = noteOps.filter(op => {
    const result = results.get(op.uid);
    if (!result) return true;
    if (result.ok) return false;
    Object.assign(op, {sent: true, error: result.why || 'PC에서 반영하지 못했어요.'});
    return true;
  });
  keepNoteOps();
}
function noteOpBox(op){
  const box = add(el('div', 'memo' + (op.sent && !op.error ? '' : ' waiting'), `수정 (${Object.keys(op.changes).map(key => NOTE_NAME[key]).join(', ')})`), el('small', '', noteOpState(op)));
  // 반영하지 못한 수정은 적었던 내용을 보여 줌
  if (op.error) add(box, el('small', '', Object.entries(op.changes).map(([key, value]) => `${NOTE_NAME[key]}: ${value}`).join('\n')));
  if (!op.sent || op.error) add(box, button('지우기', () => {
    if (!confirm('이 기기의 이 수정 내용을 지울까요?')) return;
    noteOps = noteOps.filter(o => o !== op); keepNoteOps(); $('detail').close(); draw();
  }));
  return box;
}

// ---------------------------------------------------------------- 목록
// 대시보드의 글 꾸밈 기호는 빼고, 본문 체크박스는 ☐ ☑ 로 보여 줌
function readableText(text){
  let out = String(text || '').replace(/\*\*(?=[^\s*])(.*?[^\s*])\*\*/g, '$1').replace(/==(?=[^\s=])(.*?[^\s=])==/g, '$1');
  for (let i = 0; i < 3; i++) out = out.replace(/\{(?:빨강|파랑|초록|크게):([^{}]*)\}/g, '$1');
  return out.split('\n').map(line => line.replace(/^(\s*(?:[-*•]\s*)?)\[([ xXvV✔]?)\](?=\s|$)/, (_, head, mark) => head + (mark.trim() ? '☑' : '☐'))).join('\n');
}
const closedNote = n => (n.status || '').trim() === '종료';
const pcNotes = () => (data && data.notes) || [];
const firstLine = text => readableText(text).split('\n').find(line => line.trim()) || '';
function openPcNote(n){
  const f = currentNote(n), extra = noteOpsFor(n.id).map(noteOpBox);
  extra.push(data.noteEdit ? add(el('div', 'acts'), button(editDrafts[n.id] ? '수정 (고치던 내용 있음)' : '수정', () => openPcForm(n)))
    : el('p', 'dim', 'PC 대시보드를 새 버전으로 바꾸고 [올리기]를 하면 여기서 고칠 수 있어요.'));
  openDetail('new', n.id, `[${n.type}] ${f.title}`, [['날짜', f.date], ['참석', f.attendees], ['상태', n.status], ['회의 내용', readableText(f.body)],
    ['액션', shownActions(f.actions)], ['변경 이력', readableText(f.history)]], null, extra);
}
function drawNotes(){
  const out = [];
  const shownFields = n => n.next || n.fields;
  const mine = notes.filter(n => { const f = shownFields(n); return matches(filter.words, f.title, f.body, f.actions, f.attendees); }).slice().reverse();
  if (mine.length) out.push(add(el('section', 'group'), el('h2', '', `이 기기에서 쓴 회의록 (${mine.length})`), table(['상태', '날짜', '종류', '제목', '내용'], mine.map(n => openRow(row => {
    const f = shownFields(n);
    cell(row, n.error ? '보내지 못함' : noteState(n), n.error ? 'bad' : n.sent && !n.next ? 'ok' : '');
    cell(row, short(f.date)); cell(row, NOTE_TYPE[f.type]); cell(row, f.title, 'wide'); cell(row, firstLine(f.body), 'wide');
  }, () => openNoteDetail(n))))));
  if (data && data.notes) {
    const list = pcNotes().filter(n => closedNote(n) === filter.archive && (!filter.noteType || n.type === filter.noteType))
      .map(n => ({n, f: currentNote(n)}))
      .filter(({f}) => matches(filter.words, f.title, f.attendees, f.body, f.history, f.actions))
      .sort((a, b) => (b.n.pinned && !filter.archive) - (a.n.pinned && !filter.archive));
    out.push(add(el('section', 'group'), el('h2', '', `PC 회의록 ${filter.archive ? '보관함 ' : ''}(${list.length})`), list.length
      ? table(['날짜', '종류', '제목', '남은 액션', '내용'], list.map(({n, f}) => openRow(row => {
        const left = shownActions(f.actions).split('\n').filter(line => line.startsWith('☐')).length, ops = noteOpsFor(n.id);
        cell(row, short(f.date)); cell(row, n.type);
        cell(row, add(el('span'), el('span', '', (n.pinned && !filter.archive ? '★ ' : '') + f.title), ops.length ? noteOpTag(ops[ops.length - 1]) : null), 'wide');
        cell(row, left || ''); cell(row, firstLine(f.body), 'wide');
      }, () => openPcNote(n)))) : el('p', 'empty', '보여 줄 회의록이 없어요.')));
  } else {
    out.push(el('p', 'empty', data ? '지난 회의록은 PC 대시보드를 새 버전으로 바꾼 뒤 [올리기]를 하면 보여요.'
      : '지난 회의록은 PC 대시보드에서 [올리기]를 하면 보여요. 작성은 지금도 할 수 있어요.'));
  }
  return out;
}
// PC 가 올린 자료에 들어 있는, 이 기기에서 보낸 회의록은 위 목록에서 뺌 (보내기 전 수정이 있으면 남김)
function dropReflectedNotes(){
  const left = notes.filter(n => !(n.sent && !n.next && pcNotes().some(p => p.type === NOTE_TYPE[n.fields.type] && p.title === n.fields.title && p.date === n.fields.date)));
  if (left.length !== notes.length) { notes = left; keepNotes(); }
}
// 보낸 회의록을 고치기 전에, PC 가 이미 가져가지 않았는지 확인. 인터넷이 없으면 일단 적을 수 있게 함
async function editSent(n){
  try {
    if (!n.next && !await findSent(n.fields)) {
      if (!$('d-ops').querySelector('.taken')) $('d-ops').append(el('p', 'bad taken', 'PC가 이미 가져갔거나 다른 곳에서 바뀌었어요. PC에서 [올리기]를 한 뒤 [PC 회의록]에서 고쳐 주세요.'));
      return;
    }
  } catch { /* 연결되면 보낼 때 다시 확인 */ }
  openNoteForm(n);
}
function openNoteDetail(n){
  const f = n.next || n.fields, acts = [];
  if (!n.sent) acts.push(button('고치기', () => openNoteForm(n)));
  else if (!n.error) acts.push(button('고치기', () => editSent(n)));
  if (n.error) acts.push(button('다시 보내기', async () => {
    n.error = ''; keepNotes(); $('detail').close(); draw();
    try { await sendAll(); say(''); } catch (e) { say(`연결되면 보내요. (${e.message})`); }
    draw();
  }, 'primary'));
  acts.push(button('목록에서 지우기', () => {
    if (!confirm(n.next ? '아직 보내지 않은 수정 내용이 있어요. 지우면 사라져요. 지울까요?' : n.sent ? '이 기기의 목록에서만 지워요. 보낸 회의록은 그대로예요. 지울까요?' : '보내지 않은 회의록을 지울까요?')) return;
    notes = notes.filter(x => x !== n); keepNotes(); $('detail').close(); draw();
  }));
  openDetail('new', n.uid, noteTitle(f), [['상태', noteState(n)], ['안내', n.why], ['날짜', f.date], ['참석', f.attendees], ['회의 내용', f.body], ['액션', f.type === 'memo' ? '' : f.actions]],
    null, [add(el('div', 'acts'), ...acts)]);
}

// ---------------------------------------------------------------- 입력 창
const noteForm = () => ({type: $('n-type').value, title: oneLine($('n-title').value).slice(0, 150), date: $('n-date').value, attendees: oneLine($('n-attendees').value),
  body: $('n-body').value.replace(/\r/g, ''), actions: $('n-actions').value.replace(/\r/g, '')});
const pcForm = () => ({...noteForm(), title: oneLine($('n-title').value).slice(0, 180), history: $('n-history').value.replace(/\r/g, '')});
const noteEmpty = f => !(f.title || f.body.trim() || f.actions.trim() || f.attendees);
function showNoteFields(){
  const memo = $('n-type').value === 'memo';
  $('n-actions-row').hidden = memo && !(pcEditing && (pcEditing.base.actions || $('n-actions').value));
  $('n-history-row').hidden = !(pcEditing && ($('n-type').value === 'topic' || pcEditing.base.history || $('n-history').value));
  $('n-body-name').textContent = memo ? '메모' : '회의 내용';
}
function fillNote(f){
  for (const key of ['type', 'title', 'date', 'attendees', 'body', 'actions', 'history']) $('n-' + key).value = f[key] || '';
  showNoteFields();
}
// PC 회의록은 긴 글도 고칠 수 있게 칸의 길이를 PC 와 맞추고, 종류는 PC 에서만 바꿈
function noteLimits(pc){
  $('n-type').disabled = pc; $('n-title').maxLength = pc ? 180 : 150; $('n-body').maxLength = pc ? 30000 : 18000; $('n-actions').maxLength = pc ? 8000 : 3000;
  $('n-fresh').textContent = pc ? '처음부터' : '새로 쓰기';
}
function showNoteDialog(){
  $('n-error').textContent = '';
  if ($('detail').open) $('detail').close();
  $('note').showModal();
}
function openNoteForm(note){
  noteEditing = note || null; pcEditing = null;
  const blank = {type: 'weekly', title: '', date: today(), attendees: '', body: '', actions: ''};
  const draft = note ? null : load('viewer-draft', null);
  noteLimits(false); fillNote(note ? note.next || note.fields : draft || blank);
  $('n-head').textContent = note ? '회의록 고치기' : '회의록 작성';
  $('n-note').textContent = draft ? '작성하던 내용을 불러왔어요.' : '';
  $('n-fresh').hidden = !draft;
  showNoteDialog(); (note || draft ? $('n-body') : $('n-title')).focus();
}
function openPcForm(n){
  const type = TYPE_KEY[n.type] || 'memo', draft = editDrafts[n.id];
  noteEditing = null; pcEditing = {id: n.id, note: n, base: draft ? draft.base : currentNote(n)};
  noteLimits(true);
  fillNote({...(draft ? draft.fields : pcEditing.base), type});
  $('n-head').textContent = type === 'memo' ? '메모 수정' : '회의록 수정';
  $('n-note').textContent = `${draft ? '고치던 내용을 불러왔어요. ' : ''}**굵게** 같은 기호는 PC의 글 꾸미기예요. [ ] 를 [x] 로 바꾸면 체크돼요.`;
  $('n-fresh').hidden = !draft;
  showNoteDialog(); $('n-body').focus();
}
const keepDrafts = () => save('viewer-edit-drafts', Object.keys(editDrafts).length ? editDrafts : null);
// 쓰는 동안 계속 저장해, 창이 닫히거나 앱이 꺼져도 남게 함
function keepDraft(){
  if (noteEditing) return;
  const warn = '이 기기에 임시 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.';
  if (pcEditing) {
    const f = pcForm(), changed = noteChanges(f, pcEditing.base).length;
    if (changed) editDrafts[pcEditing.id] = {base: pcEditing.base, fields: f};
    else delete editDrafts[pcEditing.id];
    $('n-fresh').hidden = !changed;
    if (!keepDrafts()) $('n-error').textContent = warn;
    return;
  }
  const f = noteForm();
  if (!save('viewer-draft', noteEmpty(f) ? null : f)) $('n-error').textContent = warn;
}
async function submitPcEdit(){
  const {id, base} = pcEditing, f = tidyNote(pcForm()), keys = noteChanges(f, base);
  if (!f.title) { $('n-error').textContent = '제목을 적어 주세요.'; return; }
  const op = {uid: newId(), id, sent: false, error: '', label: f.title, changes: Object.fromEntries(keys.map(k => [k, f[k]])), base: Object.fromEntries(keys.map(k => [k, base[k]]))};
  if (keys.length) {
    if ((await noteEditContent(op)).length > NOTE_EDIT_LIMIT) { $('n-error').textContent = '내용이 너무 길어요. 나눠서 고치거나 PC에서 고쳐 주세요.'; return; }
    noteOps.push(op);
    if (!keepNoteOps()) { noteOps.pop(); $('n-error').textContent = '이 기기에 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.'; return; }
  }
  delete editDrafts[id]; keepDrafts(); pcEditing = null;
  $('note').close(); draw();
  if (!keys.length) return;
  try { await sendAll(); say(''); }
  catch (e) { say(`수정한 내용은 이 기기에 저장했어요. 연결되면 보내요. (${e.message})`); }
  draw();
}
let saving = false;
async function submitNote(ev){
  ev.preventDefault();
  if (pcEditing) {   // 두 번 눌러도 한 번만
    if (saving) return;
    saving = true;
    try { await submitPcEdit(); } finally { saving = false; }
    return;
  }
  const f = noteForm();
  if (!f.title) { $('n-error').textContent = '제목을 적어 주세요.'; return; }
  if (!f.date) { $('n-error').textContent = '날짜를 골라 주세요.'; return; }
  if (composeNote(f).length > 20000) { $('n-error').textContent = '내용이 너무 길어요. 두 건으로 나눠 주세요.'; return; }
  if (noteEditing && (noteEditing.sent || noteEditing.tried)) {   // 이미 갔을 수 있으면 수정으로 보냄
    const before = noteEditing.next || noteEditing.fields;
    if (noteTitle(f) === noteTitle(before) && composeNote(f) === composeNote(before)) { $('note').close(); return; }
    Object.assign(noteEditing, {next: f, error: ''});
  } else if (noteEditing) {
    Object.assign(noteEditing, {fields: f, error: '', tried: false});
  } else notes.push({uid: newId(), fields: f, sent: false, tried: false, error: ''});
  notes = notes.filter((n, i) => !n.sent || n.next || i >= notes.length - 30);   // 보낸 것은 최근 30건만 남김
  if (!keepNotes()) { $('n-error').textContent = '이 기기에 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.'; return; }
  if (!noteEditing) save('viewer-draft', null);
  $('note').close(); draw();
  try { await sendAll(); say(''); }
  catch (e) { say(`회의록은 이 기기에 저장했어요. 연결되면 보내요. (${e.message})`); }
  draw();
}
$('noteForm').onsubmit = submitNote;
$('noteForm').oninput = keepDraft;
$('n-type').onchange = () => { showNoteFields(); keepDraft(); };
$('n-close').onclick = () => {
  if (noteEditing && JSON.stringify(noteForm()) !== JSON.stringify(noteEditing.next || noteEditing.fields) && !confirm('고친 내용을 버리고 닫을까요?')) return;
  $('note').close();
};
$('note').addEventListener('cancel', ev => { ev.preventDefault(); $('n-close').click(); });
$('n-fresh').onclick = () => {
  if (pcEditing) {
    if (!confirm('고치던 내용을 버리고 처음부터 다시 고칠까요?')) return;
    const n = pcEditing.note; delete editDrafts[n.id]; keepDrafts(); $('note').close(); openPcForm(n);
    return;
  }
  if (!confirm('작성하던 내용을 지우고 새로 쓸까요?')) return;
  save('viewer-draft', null); fillNote({type: 'weekly', date: today()}); $('n-note').textContent = ''; $('n-fresh').hidden = true; $('n-title').focus();
};

if (token) { showApp(); refresh(); } else showSetup('');
