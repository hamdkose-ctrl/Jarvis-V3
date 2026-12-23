"use strict";

// The bootstrap follows the MIT-licensed ZetaJS convertpdf example
// (Copyright allotropia software GmbH). Only pinned local assets are served.
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { setTimeout: delay } = require("node:timers/promises");

const MAIN = ''+
 'import { ZetaHelperMain } from "./assets/vendor/zetajs/zetaHelper.js";\n'+
 'const office = new ZetaHelperMain("office-worker.js", {threadJsType:"module", wasmPkg:"url:./"});\n'+
 'office.start(() => {\n'+
 '  office.thrPort.onmessage = ({data}) => {\n'+
 '    if(data.cmd==="start") window.officeReady = true;\n'+
 '    if(data.cmd==="pdf") window.officeResult = FS.readFile("/tmp/generated").toBase64();\n'+
 '    if(data.cmd==="failed") window.officeResult = false;\n'+
 '  };\n'+
 '  window.convertOffice = (base64,suffix) => {\n'+
 '    const source="/tmp/selected"+suffix;\n'+
 '    FS.writeFile(source,Uint8Array.fromBase64(base64));\n'+
 '    office.thrPort.postMessage({cmd:"convert",source,suffix});\n'+
 '  };\n'+
 '});\n';

const WORKER = ''+
 'import { ZetaHelperThread } from "./assets/vendor/zetajs/zetaHelper.js";\n'+
 'const office = new ZetaHelperThread(), {css,zetajs} = office;\n'+
 'const prop = (Name,Value) => new css.beans.PropertyValue({Name,Value});\n'+
 'office.thrPort.onmessage = ({data}) => {\n'+
 '  let doc;\n'+
 '  try {\n'+
 '    const filter={".docx":"writer_pdf_Export",".xlsx":"calc_pdf_Export"}[data.suffix];\n'+
 '    if(!filter || data.source!=="/tmp/selected"+data.suffix) throw Error();\n'+
 '    doc=office.desktop.loadComponentFromURL("file://"+data.source,"_blank",0,[\n'+
 '      prop("Hidden",true),prop("ReadOnly",true),\n'+
 '      prop("MacroExecutionMode",css.document.MacroExecMode.NEVER_EXECUTE),\n'+
 '      prop("UpdateDocMode",css.document.UpdateDocMode.NO_UPDATE)]);\n'+
 '    doc.storeToURL("file:///tmp/generated",[prop("FilterName",filter)]);\n'+

 '    zetajs.mainPort.postMessage({cmd:"pdf"});\n'+
 '  } catch {\n'+
 '    if(doc) try { doc.dispose(); } catch {}\n'+
 '    zetajs.mainPort.postMessage({cmd:"failed"});\n'+
 '  }\n'+
 '};\n'+
 'office.thrPort.postMessage({cmd:"start"});\n';

const HELPER = "assets/vendor/zetajs/zetaHelper.js";
const BOOT = "assets/vendor/zetajs/thread-bootstrap.js";
const MAX_RECEIPT = 4 * 1024 * 1024;
const POLICY = "default-src 'none'; script-src 'self' 'unsafe-eval' blob:; connect-src 'self'; worker-src 'self' blob:; object-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'";

function localAssets(directory, names) {
  const helper = fs.readFileSync(path.join(directory, HELPER), "utf8");
  const updated = helper.replace(/const threadWrapScript = 'data:text[^\n]*\r?\n[^\n]+;/,
                                 "const threadWrapScript = modUrlDir + 'thread-bootstrap.js';");
  if (updated === helper) throw Error("office_helper_not_supported");
  const pages = new Map([
    ["", ['<!doctype html><meta charset="utf-8"><canvas id="qtcanvas" hidden></canvas><script type="module" src="./office-main.js"></script>', "text/html"]],
    ["office-main.js", [MAIN, "text/javascript"]], ["office-worker.js", [WORKER, "text/javascript"]],
    [HELPER, [updated, "text/javascript"]],
    [BOOT, ['import("./zetaHelper.js").then(m=>m.zetaHelperWrapThread());', "text/javascript"]],
  ]);
  const allowed = new Set(names);
  const prefix = "/" + randomUUID() + "/";
  const listener = http.createServer((req, res) => {
    const relative = req.url.startsWith(prefix) ? req.url.slice(prefix.length) : null;
    if (req.headers.host !== "127.0.0.1:" + listener.address().port || req.method !== "GET"
        || !(pages.has(relative) || allowed.has(relative))) {
      res.writeHead(404).end();
      return;
    }
    res.setHeader("Content-Security-Policy", POLICY);
    res.setHeader("Cross-Origin-Opener-Policy", "same-origin");
    res.setHeader("Cross-Origin-Embedder-Policy", "require-corp");
    res.setHeader("Cross-Origin-Resource-Policy", "same-origin");
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("X-Content-Type-Options", "nosniff");
    if (pages.has(relative)) {
      const [body, mime] = pages.get(relative);
      res.setHeader("Content-Type", mime);
      res.end(body);
      return;
    }
    const mime = relative.endsWith(".wasm") ? "application/wasm"
      : relative.endsWith(".js") ? "text/javascript" : "application/octet-stream";
    res.setHeader("Content-Type", mime);
    if (relative === "soffice.wasm" || relative === "soffice.data") res.setHeader("Content-Encoding", "br");
    fs.createReadStream(path.join(directory, relative)).on("error", () => res.destroy()).pipe(res);
  });
  return { listener, prefix };
}

function browserCommands(child) {
  const pending = new Map();
  let id = 0, buffer = Buffer.alloc(0);
  function abort() {
    for (const { reject, timer } of pending.values()) {
      clearTimeout(timer);
      reject(Error("office_browser_pipe_closed"));
    }
    pending.clear();
  }
  child.once("error", abort).once("exit", abort);
  child.stdio[3].on("error", abort);
  child.stdio[4].on("error", abort).on("end", abort);
  child.stdio[4].on("data", bytes => {
    buffer = Buffer.concat([buffer, bytes]);
    if (buffer.length > MAX_RECEIPT) { abort(); child.kill(); return; }
    for (let end = buffer.indexOf(0); end !== -1; end = buffer.indexOf(0)) {
      let msg;
      try { msg = JSON.parse(buffer.subarray(0, end).toString("utf8")); }
      catch { abort(); child.kill(); return; }
      buffer = buffer.subarray(end + 1);
      if (!msg || !pending.has(msg.id)) continue;
      const { resolve, reject, timer } = pending.get(msg.id);
      pending.delete(msg.id);
      clearTimeout(timer);
      if (msg.error) reject(Error("office_browser_command_failed"));
      else resolve(msg.result);
    }
  });
  return (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    if (child.exitCode !== null || child.signalCode !== null) return reject(Error("office_browser_ended"));
    const current = ++id;
    const timer = setTimeout(() => {
      pending.delete(current);
      reject(Error("office_browser_timeout"));
    }, 8000);
    pending.set(current, { resolve, reject, timer });
    child.stdio[3].write(JSON.stringify({ id: current, method, params, sessionId }) + "\0");
  });
}

async function render(browser, directory, suffix, inputs, maxOutput, profiles) {
  const work = process.cwd();
  const input = fs.readFileSync(path.join(work, "input.bin"));
  const { listener, prefix } = localAssets(directory, inputs);
  listener.listen(0, "127.0.0.1");
  let result, browserFailure;
  try {
    await once(listener, "listening");
    const origin = "http://127.0.0.1:" + listener.address().port;
    const child = spawn(browser, ["--headless", "--no-first-run", "--disable-background-networking",
      "--disable-component-update", "--disable-sync", "--disable-quic",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
      "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=127.0.0.1",
      "--remote-debugging-pipe", "--user-data-dir=" + path.join(work, "chrome-profile"), "about:blank"],
      { windowsHide: true, env: { ...process.env, ...profiles },
        stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
    const closed = once(child, "exit").catch(() => []);
    const send = browserCommands(child);
    try {
      const { targetId } = await send("Target.createTarget", { url: "about:blank" });
      const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
      const command = (method, params) => send(method, params, sessionId);
      const evaluate = async expression => {
        const response = await command("Runtime.evaluate", { expression, returnByValue: true });
        return response.exceptionDetails ? undefined : response.result.value;
      };
      await command("Network.enable");
      await command("Network.setBlockedURLs", { urls: [], urlPatterns: [
        { urlPattern: origin + prefix + "*", block: false },
        ...["http://*", "https://*", "ws://*", "wss://*", "file://*"].map(urlPattern => ({ urlPattern, block: true })),
      ] });
      await command("Page.navigate", { url: origin + prefix });
      const waitFor = async (expression, seconds) => {
        const limit = performance.now() + seconds * 1000;
        let value;
        while (performance.now() < limit) {
          value = await evaluate(expression);
          if (value !== undefined) return value;
          await delay(100);
        }
        throw Error("office_render_timeout");
      };
      await waitFor("globalThis.crossOriginIsolated && window.officeReady===true && typeof convertOffice==='function' ? true : undefined", 14);
      const b64 = JSON.stringify(input.toString("base64"));
      if (await evaluate("convertOffice(" + b64 + "," + JSON.stringify(suffix) + "); true") !== true) {
        throw Error("office_render_start_failed");
      }
      const encoded = await waitFor("window.officeResult", 24);
      if (typeof encoded !== "string" || encoded.length > 4 * Math.ceil(maxOutput / 3)) {
        throw Error("office_render_invalid");
      }
      result = Buffer.from(encoded, "base64");
      if (result.length > maxOutput || result.length < 16 || !result.subarray(0, 5).equals(Buffer.from("%PDF-"))) {
        throw Error("office_render_invalid");
      }
    } finally {
      try { await send("Browser.close"); } catch {}
      if (!await Promise.race([closed.then(([code]) => code === 0), delay(3500, false)])) {
        child.kill();
        browserFailure = true;
      }
    }
  } finally {
    listener.closeAllConnections();
    await new Promise(resolve => listener.close(resolve));
  }
  if (browserFailure) throw Error("office_browser_unclean_exit");
  fs.writeFileSync(path.join(work, "result.pdf"), result, { flag: "wx" });
}
const [browser, directory, suffix, inputList, max, profileList] = process.argv.slice(2);
const supplied = JSON.parse(profileList);
const profiles = Object.fromEntries(["LOCALAPPDATA", "APPDATA", "USERPROFILE"].map(key => {
  if (typeof supplied[key] !== "string" || !path.isAbsolute(supplied[key])) throw Error("office_profile_folders");
  return [key, supplied[key]];
}));
if (![".docx", ".xlsx"].includes(suffix) || !path.isAbsolute(browser) || !path.isAbsolute(directory)
    || !Number.isSafeInteger(Number(max)) || Number(max) < 16 || Number(max) > 1000000) process.exit(2);
render(browser, directory, suffix, JSON.parse(inputList), Number(max), profiles).catch(() => { process.exitCode = 2; });
