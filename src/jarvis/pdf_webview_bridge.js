// Exact two-origin bridge for the hidden PDF WebView. No host objects.
const ui = 'https://jarvis-ui.invalid';
const pdf = 'https://jarvis-pdf.invalid';

if (location.origin === ui && location.pathname === '/') {
  const frame = document.getElementById('pdf').contentWindow;
  let started = false;
  let finished = false;
  const packet = path => fetch(path, { cache: 'no-store' }).then(response => {
    if (!response.ok) throw new Error('unavailable PDF input');
    return path === '/command' ? response.json() : response.arrayBuffer();
  });
  const finish = result => {
    if (finished) return;
    finished = true;
    chrome.webview.postMessage(JSON.stringify(result));
  };
  addEventListener('message', async event => {
    if (event.origin !== pdf || event.source !== frame || finished) return;
    if (event.data?.kind === 'ready' && !started) {
      started = true;
      try {
        const [control, glue, wasm, bytes] = await Promise.all(
          ['/command', '/glue', '/wasm', '/input'].map(packet));
        frame.postMessage({kind: 'start', ...control, glue, wasm, bytes},
          pdf, [glue, wasm, bytes]);
      } catch {
        finish({error: 'pdf_transport_failed'});
      }
    } else if (started && event.data?.kind === 'result') {
      finish(event.data.value);
    }
  });
  frame.postMessage({kind: 'hello'}, pdf);
} else if (location.origin === pdf && location.pathname === '/frame') {
  let started = false;
  const ready = () => parent.postMessage({kind: 'ready'}, ui);
  addEventListener('message', event => {
    if (event.origin !== ui || event.source !== parent || started) return;
    const data = event.data;
    if (data?.kind === 'hello') { ready(); return; }
    if (data?.kind !== 'start') return;
    started = true;
    const worker = new Worker('/worker.mjs', {type: 'module'});
    const finish = value => {
      worker.terminate();
      parent.postMessage({kind: 'result', value}, ui);
    };
    worker.addEventListener('message', ({data: value}) => finish(value), {once: true});
    worker.addEventListener('error', () => finish({error: 'pdf_worker_failed'}), {once: true});
    worker.postMessage({glue: data.glue, wasm: new Uint8Array(data.wasm),
      bytes: new Uint8Array(data.bytes), command: data.command, budget: data.budget},
      [data.glue, data.wasm, data.bytes]);
  });
  ready();
}
