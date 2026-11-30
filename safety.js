// 태블릿에서 안전품질 기록 등록·수정과 목록. 일정앱 "탭메모" 목록으로 보내면 PC 대시보드가 가져가
// 번호를 매기고 반영합니다. 반영 결과는 PC가 다음에 [올리기]로 올린 자료로 확인합니다.
const SAFETY_NAME = {group: '구분', date: '날짜', vendor: '협력사', content: '조치 내용', owner: '담당자', hasBasis: '조치 근거', basis: '근거 종류',
  basisDetail: '근거 내용', confirm: '확인 상태', askedAt: '요청일', confirmedAt: '확인일', confirmer: '확인자', reply: '담당팀 의견', note: '비고'};
const SAFETY_KEYS = Object.keys(SAFETY_NAME);
const SAFETY_LINE = {vendor: 80, owner: 80, basis: 40, confirmer: 80};   // 한 줄 칸 (PC와 같은 길이)
const SAFETY_BLOCK = ['content', 'basisDetail', 'reply', 'note'];
// PC 가 올린 자료가 없을 때 쓰는 대시보드의 처음 목록
const FIRST_BASES = ['안전 절차서', '산업안전보건법', '산업안전보건기준에 관한 규칙', '근로기준법', '계약서·특기시방서', '발주처 지침', '기타'];
const SAFETY_LIMIT = 20000;
let safetyOps = load('viewer-safety', []);
let safetyEditing = null;

const keepSafety = () => save('viewer-safety', safetyOps);
const blankSafety = () => ({...Object.fromEntries(SAFETY_KEYS.map(key => [key, ''])), group: filter.group || '안전', date: today(), hasBasis: '미확인', confirm: '미요청'});
const safetyFields = s => ({...Object.fromEntries(SAFETY_KEYS.map(key => [key, s[key] || ''])), group: safetyGroup(s)});
function tidySafety(f){
  const out = {...f};
  for (const [key, limit] of Object.entries(SAFETY_LINE)) out[key] = String(f[key] || '').split(/\s+/).filter(Boolean).join(' ').slice(0, limit);
  for (const key of SAFETY_BLOCK) out[key] = String(f[key] || '').replace(/\r/g, '').split('\n').map(line => line.replace(/\s+$/, '')).join('\n').trim().slice(0, 3000);
  return out;
}
// 요청일·확인일은 대시보드와 같은 방식으로 맞춤
function settleDates(f, before){
  if (f.confirm === '미요청') { f.askedAt = ''; f.confirmedAt = ''; }
  else if (f.confirm === '확인중') { f.askedAt = f.askedAt || today(); f.confirmedAt = ''; }
  else {
    if (f.confirm !== before.confirm && f.confirmedAt === before.confirmedAt) f.confirmedAt = today();
    f.confirmedAt = f.confirmedAt || today();
  }
  return f;
}

// PC 가 올린 기록에, 이 기기에서 보냈지만 아직 올라오지 않은 변경을 겹쳐 본 모습
const safetyOpsFor = s => safetyOps.filter(op => op.type === 'edit' && op.id === s.id);
const currentSafety = s => safetyOpsFor(s).filter(op => !op.error).reduce((f, op) => ({...f, ...op.changes}), safetyFields(s));
// 새 기록에 이어서 고친 것. PC 가 새 기록을 반영하면 그 기록의 수정으로 옮겨 감
const refOps = op => safetyOps.filter(o => o.ref === op.uid);
const currentFresh = op => refOps(op).filter(o => !o.error || op.error).reduce((f, o) => ({...f, ...o.changes}), op.fields);
// 보내기 전이거나, 새 버전의 PC 라면 보낸 새 기록도 고칠 수 있음
const canFix = op => (!op.sent && !op.tried) || !!op.error || !!(data && data.noteEdit);
const safetyState = op => (op.error ? `반영 안 됨: ${op.error}` : op.sent ? '보냄 · PC 반영 전' : '보내기 전 (연결되면 보내요)');
const safetyTag = op => el('span', 'tag' + (op.error ? ' bad' : ''),
  op.error ? '반영 안 됨' : `${op.type === 'new' ? '새 기록' : '수정'} · ${op.sent ? 'PC 반영 전' : '보내기 전'}`);

// PC 가 올린 처리 결과로, 반영된 것은 빼고 반영하지 못한 것은 이유를 남김
function dropReflectedSafety(){
  const results = new Map(((data && data.tab) || []).map(([uid, ok, why]) => [uid, {ok, why}]));
  const made = (data && data.tabItems) || {};
  for (const op of safetyOps) if (op.ref && !op.id && made[op.ref]) op.id = made[op.ref];
  safetyOps = safetyOps.filter(op => {
    const result = results.get(op.uid);
    if (!result) return true;
    if (result.ok) return false;
    Object.assign(op, {sent: true, error: result.why || 'PC에서 반영하지 못했어요.'});
    return true;
  });
  keepSafety();
}

const safetyContent = op => ['태블릿에서 보낸 안전품질 기록이에요. 고치거나 지우지 마세요.', `#safety1 ${op.uid}`,
  JSON.stringify(op.type === 'new' ? {type: 'new', fields: op.fields} : {type: 'edit', id: op.id, ref: op.ref, changes: op.changes, base: op.base})].join('\n');
async function sendSafety(){
  const waiting = safetyOps.filter(op => !op.sent && !op.error);
  if (!waiting.length || !token) return;
  let list = findList(await tick('GET', '/project'), MEMO_LIST);
  if (!list) list = await tick('POST', '/project', {name: MEMO_NAME, kind: 'TASK'});
  for (const op of waiting) {
    // 고유 번호가 있어, 같은 것이 두 번 가도 PC에는 한 번만 반영됨
    op.tried = true; keepSafety();
    const made = await tick('POST', '/task', {projectId: list.id, title: `[안전품질 ${op.type === 'new' ? '등록' : '수정'}] ${op.label}`.slice(0, 200), content: safetyContent(op)});
    if (!made || !made.id) throw new Failed('일정앱에 보낸 결과를 확인하지 못했어요.', 0);
    op.sent = true; keepSafety();
  }
}
async function queueSafety(op){
  safetyOps.push(op);
  if (!keepSafety()) { safetyOps.pop(); return false; }
  await deliver();
  return true;
}
async function deliver(){
  draw();
  try { await sendAll(); say(''); }
  catch (e) { say(`이 기기에 저장했어요. 연결되면 보내요. (${e.message})`); }
  draw();
}

// ---------------------------------------------------------------- 목록과 상세
const safetyShown = f => (!filter.state || f.confirm === filter.state) && (!filter.group || f.group === filter.group);
const safetyFound = (label, f) => matches(filter.words, label, f.vendor, f.content, f.owner, f.basis, f.basisDetail, f.reply, f.note);
function safetyColumns(row, label, f, tags){
  cell(row, label); cell(row, short(f.date)); cell(row, f.vendor);
  cell(row, add(el('span'), el('span', '', f.content), ...tags), 'wide');
  cell(row, f.owner); cell(row, [f.hasBasis, f.basis].filter(Boolean).join(' · '), 'wide');
  cell(row, f.confirm, f.confirm === '이견 있음' ? 'bad' : f.confirm === '확인 완료' ? 'ok' : '');
}
function drawSafety(){
  const fresh = safetyOps.filter(op => { if (op.type !== 'new') return false; const f = currentFresh(op); return safetyShown(f) && safetyFound(f.group, f); }).reverse();
  const known = (data ? data.safety : []).map(s => ({s, f: currentSafety(s)})).filter(({s, f}) => safetyShown(f) && safetyFound(safetyLabel(s), f));
  if (!fresh.length && !known.length) return [el('p', 'empty', data ? '보여 줄 안전품질 기록이 없어요.'
    : 'PC 대시보드에서 [올리기]를 하면 지난 기록이 보여요. 새 기록 등록은 지금도 할 수 있어요.')];
  const added = fresh.map(op => openRow(row => {
    const f = currentFresh(op), edits = refOps(op);
    safetyColumns(row, `${f.group} (새)`, f, [safetyTag(op), edits.length ? safetyTag(edits[edits.length - 1]) : null]);
  }, () => openNewSafety(op)));
  const rows = known.map(({s, f}) => openRow(row => {
    const mine = safetyOpsFor(s);
    safetyColumns(row, safetyLabel(s), f, [waitingTag('safety', s.id), mine.length ? safetyTag(mine[mine.length - 1]) : null]);
  }, () => openSafetyDetail(s)));
  return [table(['번호', '날짜', '협력사', '조치 내용', '담당', '근거', '확인'], [...added, ...rows])];
}
const safetyList = f => SAFETY_KEYS.map(key => [SAFETY_NAME[key], f[key]]);
function openNewSafety(op){
  const f = currentFresh(op);
  openDetail('new', op.uid, `${f.group} 새 기록 · ${f.vendor || '협력사 미정'}`, safetyList(f), null, [safetyBox(op), ...refOps(op).map(safetyBox),
    canFix(op) ? add(el('div', 'acts'), button('수정', () => openSafetyForm(null, op))) : el('p', 'dim', 'PC가 가져가 다시 올린 뒤에 고칠 수 있어요.')]);
}
function openSafetyDetail(s){
  const f = currentSafety(s);
  openDetail('safety', s.id, `${safetyLabel(s)} · ${f.vendor || '협력사 미정'}`, safetyList(f), null,
    [...safetyOpsFor(s).map(safetyBox), add(el('div', 'acts'), button('수정', () => openSafetyForm(s)))]);
}
function safetyBox(op){
  const what = op.type === 'edit' ? ` (${Object.keys(op.changes).map(key => SAFETY_NAME[key]).join(', ')})` : '';
  const box = add(el('div', 'memo' + (op.sent && !op.error ? '' : ' waiting'), `${op.type === 'new' ? '등록' : '수정'}${what}`), el('small', '', safetyState(op)));
  // 반영하지 못한 수정은 적었던 내용을 보여 줌
  if (op.type === 'edit' && op.error) add(box, el('small', '', Object.entries(op.changes).map(([key, value]) => `${SAFETY_NAME[key]}: ${value}`).join('\n')));
  if (!op.sent || op.error || op.type === 'new') add(box, button('지우기', () => {
    if (!confirm(op.sent && !op.error ? '목록에서만 지워요. 이미 보낸 내용은 그대로예요. 지울까요?' : '이 기기의 이 내용을 지울까요?')) return;
    safetyOps = safetyOps.filter(o => o !== op && !(op.type === 'new' && !op.sent && o.ref === op.uid)); keepSafety(); $('detail').close(); draw();
  }));
  return box;
}

// ---------------------------------------------------------------- 입력 창
function openSafetyForm(record, fresh){
  const known = data || {safety: [], equips: [], issues: []};
  const f = fresh ? currentFresh(fresh) : record ? currentSafety(record) : blankSafety();
  safetyEditing = {id: record ? record.id : '', fresh, base: f, label: record ? safetyLabel(record) : fresh ? `${f.group} 새 기록` : ''};
  $('f-head').textContent = record || fresh ? `${safetyEditing.label} 수정` : '안전품질 등록';
  for (const key of SAFETY_KEYS) if (key !== 'basis') $('f-' + key).value = f[key];
  fillSelect('f-basis', known.bases || FIRST_BASES, f.basis);
  const options = (id, values) => $(id).replaceChildren(...[...new Set(values.filter(Boolean))].map(v => new Option(v, v)));
  options('fl-vendor', [...known.safety.map(s => s.vendor), ...known.equips.map(e => e.vendor), ...known.issues.map(i => i.vendor)]);
  options('fl-owner', known.safety.map(s => s.owner));
  options('fl-confirmer', known.safety.map(s => s.confirmer));
  $('f-error').textContent = '';
  if ($('detail').open) $('detail').close();
  $('safety').showModal(); if (!record && !fresh) $('f-content').focus();
}
const readSafety = () => tidySafety(Object.fromEntries(SAFETY_KEYS.map(key => [key, $('f-' + key).value])));
const safetyChanges = f => { const base = tidySafety(safetyEditing.base); return SAFETY_KEYS.filter(key => f[key] !== base[key]); };
async function submitSafety(ev){
  ev.preventDefault();
  let f = readSafety();
  if (!f.content) { $('f-error').textContent = '조치 내용을 적어 주세요.'; return; }
  if (!f.date) { $('f-error').textContent = '날짜를 골라 주세요.'; return; }
  const {id, fresh, base, label} = safetyEditing;
  if ((id || fresh) && !fresh?.error && !safetyChanges(f).length) { $('safety').close(); return; }
  f = settleDates(f, base);
  const op = {uid: newId(), sent: false, error: ''};
  const rewrite = fresh && (fresh.error || (!fresh.sent && !fresh.tried));   // 보내기 전이거나 반영 안 된 새 기록은 그 내용을 바꿔 보냄
  if (id || (fresh && !rewrite)) {   // 바꾼 칸만 보냄
    const keys = safetyChanges(f);
    Object.assign(op, {type: 'edit', id, ...(fresh ? {ref: fresh.uid} : {}), label, changes: Object.fromEntries(keys.map(k => [k, f[k]])), base: Object.fromEntries(keys.map(k => [k, base[k]]))});
  } else Object.assign(op, {type: 'new', fields: f, label: `${f.group} ${f.content.split('\n')[0]}`});
  if (safetyContent(op).length > SAFETY_LIMIT) { $('f-error').textContent = '내용이 너무 길어요. 줄여서 저장해 주세요.'; return; }
  if (rewrite) {
    if (!fresh.error) op.uid = fresh.uid;
    safetyOps = safetyOps.filter(o => o.ref !== fresh.uid);
    delete fresh.tried;
    Object.assign(fresh, op);
    $('safety').close();
    if (!keepSafety()) alert('이 기기에 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.');
    await deliver();
    return;
  }
  $('safety').close();
  if (!await queueSafety(op)) { $('safety').showModal(); $('f-error').textContent = '이 기기에 저장하지 못했어요. 내용을 다른 곳에 복사해 두세요.'; }
}
$('safetyForm').onsubmit = submitSafety;
const closeSafety = () => {
  const f = readSafety(), dirty = safetyEditing.id || safetyEditing.fresh ? safetyChanges(f).length : !!(f.content || f.note || f.basisDetail || f.reply);
  if (!dirty || confirm('저장하지 않은 내용이 있어요. 닫을까요?')) $('safety').close();
};
$('f-close').onclick = closeSafety;
$('safety').addEventListener('cancel', ev => { ev.preventDefault(); closeSafety(); });
