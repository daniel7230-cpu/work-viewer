// 태블릿용 연결부: PC 프로그램(app.py)을 이 브라우저 안에서 돌리고, 화면의 /api 요청을 그쪽으로 넘깁니다.
// 자료와 일정앱 토큰은 이 기기의 브라우저에만 저장됩니다.
'use strict';
(() => {
  const worker = new Worker('worker.js'), waiting = new Map();
  let number = 0;
  const note = document.createElement('div');
  note.id = 'booting';
  note.textContent = '준비 중이에요… (처음 한 번은 인터넷이 필요하고 조금 걸려요)';
  addEventListener('DOMContentLoaded', () => document.body.append(note));
  worker.onmessage = ({data}) => {
    if (data.ready) { note.remove(); return; }
    if (data.failed) { note.textContent = `앱을 시작하지 못했어요. 인터넷을 확인하고 다시 열어 주세요. (${data.failed})`; document.body.append(note); }
    const done = waiting.get(data.id);
    if (done) { waiting.delete(data.id); done(data); }
  };
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, options = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    if (!url.startsWith('/api/')) return realFetch(input, options);
    const [route, query = ''] = url.slice(5).split('?');
    return new Promise(resolve => {
      const id = ++number;
      waiting.set(id, data => resolve(new Response(data.text || JSON.stringify({error: data.failed || '처리하지 못했어요.'}),
        {status: data.status || 500, headers: {'Content-Type': 'application/json'}})));
      worker.postMessage({id, route, query, method: options.method || 'GET', body: typeof options.body === 'string' ? options.body : ''});
    });
  };
  // PC 에서만 뜻이 있는 설정은 숨김
  addEventListener('DOMContentLoaded', () => {
    const hide = element => element?.classList.add('pc-only');
    const from = (start, until) => { for (let e = start; e && e !== until; e = e.nextElementSibling) hide(e); };
    const heading = (pane, text) => [...document.querySelectorAll(`[data-pane="${pane}"] > h4`)].find(h => h.textContent.startsWith(text));
    from(heading('common', '자료 저장과 백업'), heading('common', 'PC ↔ 태블릿'));
    from(heading('common', '대시보드를 열 브라우저'), null);
    from(heading('work', '자료 접수'), null);
    hide(document.getElementById('quit'));
  });
  navigator.storage?.persist?.();   // 브라우저가 자료를 임의로 비우지 않도록 요청
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js');
})();
