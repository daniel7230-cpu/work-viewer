// 태블릿에서 회의록 작성과 지난 회의록 보기. 새 회의록은 일정앱 "회의록" 목록에 대시보드와 같은 양식으로 올리면
// PC 가 가져갑니다. 작성은 PC 의 [올리기] 없이도 되고, 쓰는 중인 내용은 이 기기에 계속 저장합니다.
// 지난 회의록은 PC 가 [올리기]로 올린 것을 보여 주며 고치지 않습니다.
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
const noteState = n => (n.error ? `보내지 못함: ${n.error}` : n.sent ? '보냄' : '보내기 전');

async function sendNotes(){
  const waiting = notes.filter(n => !n.sent && !n.error);
  if (!waiting.length || !token) return;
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
  const actions = n.actions.map(([text, owner, due, finished]) => `${finished ? '☑' : '☐'} ${text}${owner ? ` · ${owner}` : ''}${due ? ` · ${short(due)}` : ''}`).join('\n');
  openDetail('new', n.id, `[${n.type}] ${n.title}`, [['날짜', n.date], ['참석', n.attendees], ['상태', n.status], ['회의 내용', readableText(n.body)],
    ['액션', actions], ['변경 이력', readableText(n.history)]], null, [el('p', 'dim', 'PC에서 올린 회의록이에요. 고칠 때는 PC나 일정앱에서 해 주세요.')]);
}
function drawNotes(){
  const out = [];
  const mine = notes.filter(n => matches(filter.words, n.fields.title, n.fields.body, n.fields.actions, n.fields.attendees)).slice().reverse();
  if (mine.length) out.push(add(el('section', 'group'), el('h2', '', `이 기기에서 쓴 회의록 (${mine.length})`), table(['상태', '날짜', '종류', '제목', '내용'], mine.map(n => openRow(row => {
    cell(row, n.error ? '보내지 못함' : noteState(n), n.error ? 'bad' : n.sent ? 'ok' : '');
    cell(row, short(n.fields.date)); cell(row, NOTE_TYPE[n.fields.type]); cell(row, n.fields.title, 'wide'); cell(row, firstLine(n.fields.body), 'wide');
  }, () => openNoteDetail(n))))));
  if (data && data.notes) {
    const list = pcNotes().filter(n => closedNote(n) === filter.archive && (!filter.noteType || n.type === filter.noteType)
      && matches(filter.words, n.title, n.attendees, n.body, n.history, ...n.actions.flatMap(a => [a[0], a[1]])))
      .sort((a, b) => (b.pinned && !filter.archive) - (a.pinned && !filter.archive));
    out.push(add(el('section', 'group'), el('h2', '', `PC 회의록 ${filter.archive ? '보관함 ' : ''}(${list.length})`), list.length
      ? table(['날짜', '종류', '제목', '남은 액션', '내용'], list.map(n => openRow(row => {
        const left = n.actions.filter(a => !a[3]).length;
        cell(row, short(n.date)); cell(row, n.type);
        cell(row, (n.pinned && !filter.archive ? '★ ' : '') + n.title, 'wide'); cell(row, left || ''); cell(row, firstLine(n.body), 'wide');
      }, () => openPcNote(n)))) : el('p', 'empty', '보여 줄 회의록이 없어요.')));
  } else {
    out.push(el('p', 'empty', data ? '지난 회의록은 PC 대시보드를 새 버전으로 바꾼 뒤 [올리기]를 하면 보여요.'
      : '지난 회의록은 PC 대시보드에서 [올리기]를 하면 보여요. 작성은 지금도 할 수 있어요.'));
  }
  return out;
}
// PC 가 올린 자료에 들어 있는, 이 기기에서 보낸 회의록은 위 목록에서 뺌
function dropReflectedNotes(){
  const left = notes.filter(n => !(n.sent && pcNotes().some(p => p.type === NOTE_TYPE[n.fields.type] && p.title === n.fields.title && p.date === n.fields.date)));
  if (left.length !== notes.length) { notes = left; keepNotes(); }
}
function openNoteDetail(n){
  const f = n.fields, acts = [];
  if (!n.sent) acts.push(button('고치기', () => openNoteForm(n)));
  if (n.error) acts.push(button('다시 보내기', async () => {
    n.error = ''; keepNotes(); $('detail').close(); draw();
    try { await sendAll(); say(''); } catch (e) { say(`연결되면 보내요. (${e.message})`); }
    draw();
  }, 'primary'));
  acts.push(button('목록에서 지우기', () => {
    if (!confirm(n.sent ? '이 기기의 목록에서만 지워요. 보낸 회의록은 그대로예요. 지울까요?' : '보내지 않은 회의록을 지울까요?')) return;
    notes = notes.filter(x => x !== n); keepNotes(); $('detail').close(); draw();
  }));
  openDetail('new', n.uid, noteTitle(f), [['상태', noteState(n)], ['날짜', f.date], ['참석', f.attendees], ['회의 내용', f.body], ['액션', f.type === 'memo' ? '' : f.actions]],
    null, [add(el('div', 'acts'), ...acts)]);
}

// ---------------------------------------------------------------- 입력 창
const noteForm = () => ({type: $('n-type').value, title: oneLine($('n-title').value).slice(0, 150), date: $('n-date').value, attendees: oneLine($('n-attendees').value),
  body: $('n-body').value.replace(/\r/g, ''), actions: $('n-actions').value.replace(/\r/g, '')});
const noteEmpty = f => !(f.title || f.body.trim() || f.actions.trim() || f.attendees);
function showNoteFields(){
  const memo = $('n-type').value === 'memo';
  $('n-actions-row').hidden = memo; $('n-body-name').textContent = memo ? '메모' : '회의 내용';
}
function fillNote(f){
  for (const key of ['type', 'title', 'date', 'attendees', 'body', 'actions']) $('n-' + key).value = f[key] || '';
  showNoteFields();
}
function openNoteForm(note){
  noteEditing = note || null;
  const blank = {type: 'weekly', title: '', date: today(), attendees: '', body: '', actions: ''};
  const draft = note ? null : load('viewer-draft', null);
  fillNote(note ? note.fields : draft || blank);
  $('n-head').textContent = note ? '회의록 고치기' : '회의록 작성';
  $('n-note').textContent = draft ? '작성하던 내용을 불러왔어요.' : '';
  $('n-fresh').hidden = !draft; $('n-error').textContent = '';
  if ($('detail').open) $('detail').close();
  $('note').showModal(); (note || draft ? $('n-body') : $('n-title')).focus();
}
// 쓰는 동안 계속 저장해, 창이 닫히거나 앱이 꺼져도 남게 함
function keepDraft(){
  if (noteEditing) return;
  const f = noteForm();
  if (!save('viewer-draft', noteEmpty(f) ? null : f)) $('n-error').textContent = '이 기기에 임시 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.';
}
async function submitNote(ev){
  ev.preventDefault();
  const f = noteForm();
  if (!f.title) { $('n-error').textContent = '제목을 적어 주세요.'; return; }
  if (!f.date) { $('n-error').textContent = '날짜를 골라 주세요.'; return; }
  if (composeNote(f).length > 20000) { $('n-error').textContent = '내용이 너무 길어요. 두 건으로 나눠 주세요.'; return; }
  if (noteEditing) {
    if (noteEditing.sent) { $('n-error').textContent = '그 사이 이미 보냈어요. 보낸 회의록은 PC나 일정앱에서 고쳐 주세요.'; return; }
    Object.assign(noteEditing, {fields: f, error: '', tried: false});
  } else notes.push({uid: newId(), fields: f, sent: false, tried: false, error: ''});
  notes = notes.filter((n, i) => !n.sent || i >= notes.length - 30);   // 보낸 것은 최근 30건만 남김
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
  if (noteEditing && JSON.stringify(noteForm()) !== JSON.stringify(noteEditing.fields) && !confirm('고친 내용을 버리고 닫을까요?')) return;
  $('note').close();
};
$('note').addEventListener('cancel', ev => { ev.preventDefault(); $('n-close').click(); });
$('n-fresh').onclick = () => {
  if (!confirm('작성하던 내용을 지우고 새로 쓸까요?')) return;
  save('viewer-draft', null); fillNote({type: 'weekly', date: today()}); $('n-note').textContent = ''; $('n-fresh').hidden = true; $('n-title').focus();
};

if (token) { showApp(); refresh(); } else showSetup('');
