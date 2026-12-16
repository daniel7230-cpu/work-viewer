// 화면과 분리된 곳에서 app.py 를 실행합니다.
'use strict';
const PY = 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/';
importScripts(PY + 'pyodide.js');
let py, dispatch;
const sync = load => new Promise((ok, no) => py.FS.syncfs(load, error => error ? no(error) : ok()));

const ready = (async () => {
  py = await loadPyodide({indexURL: PY});
  await py.loadPackage(['sqlite3', 'tzdata']);
  py.FS.mkdirTree('/data');
  py.FS.mount(py.FS.filesystems.IDBFS, {}, '/data');
  await sync(true);
  py.FS.mkdirTree('/app');
  for (const name of ['app.py', 'index.html', 'boot.py']) {
    const response = await fetch(name, {cache: 'no-cache'});
    if (!response.ok) throw new Error(`${name} ${response.status}`);
    py.FS.writeFile('/app/' + name, new Uint8Array(await response.arrayBuffer()));
  }
  py.runPython("import sys; sys.path.insert(0, '/app'); import boot");
  dispatch = py.pyimport('boot').dispatch;
  await sync(false);
  postMessage({ready: true});
})();
ready.catch(error => postMessage({failed: String(error.message || error).slice(0, 200)}));

let line = Promise.resolve();
onmessage = ({data}) => {
  line = line.then(async () => {
    try {
      await ready;
      const [status, text] = dispatch(data.method, data.route, data.query, data.body).toJs();
      if (data.method === 'POST') await sync(false);
      postMessage({id: data.id, status, text});
    } catch (error) {
      postMessage({id: data.id, failed: String(error.message || error).slice(-200)});
    }
  });
};
