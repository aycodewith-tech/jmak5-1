/*
 * _dashboard_open_test.js — does the Web-apps Open button work now?
 *
 *   node _dashboard_open_test.js [port]
 *
 * Runs the dashboard's REAL j4AppOpen / j4AppOpenInJmak / j4AppOpenWindow
 * (sliced straight out of j4_ui.py) against the live JMAK5 server, with a
 * minimal DOM stub.  Two cases:
 *   1. the backend can make a window  -> a new JMAK window really appears
 *   2. the backend cannot            -> the app is shown INSIDE JMAK (iframe)
 */
const fs = require('fs');
const path = require('path');

const PORT = process.argv[2] || '8917';
const BASE = 'http://127.0.0.1:' + PORT;

// ---- pull the three functions out of j4_ui.py ------------------------------
const src = fs.readFileSync(path.join(__dirname, 'j4_ui.py'), 'utf8');
const start = src.indexOf('function j4AppOpen(url){');
const endMark = 'async function j4AppToggle(id){';
const end = src.indexOf(endMark);
if (start < 0 || end < 0) { console.error('could not find the functions'); process.exit(2); }
const js = src.slice(start, end);

// ---- the DOM stub ----------------------------------------------------------
const made = [];
function El(tag) {
  this.tag = tag; this.kids = []; this.attrs = {}; this._html = '';
  this.className = ''; this.onclick = null;
}
El.prototype.setAttribute = function (k, v) { this.attrs[k] = v; };
El.prototype.addEventListener = function () {};
El.prototype.appendChild = function (c) { this.kids.push(c); };
El.prototype.querySelector = function () { return new El('button'); };
Object.defineProperty(El.prototype, 'innerHTML', {
  get() { return this._html; }, set(v) { this._html = String(v); made.push(this); }
});
const modals = new El('div');
const out = new El('div');
const toasts = [];
global.document = {
  createElement: (t) => new El(t),
  querySelector: () => null,
};
global.$ = (id) => (id === 'modals' ? modals : (id === 'j4s-out' ? out : null));
global.esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
global.j4close = () => {};
global.toast = (m) => toasts.push(String(m));
let POST_MODE = 'live';
global.j4post = async (route, body) => {
  if (POST_MODE === 'fail') return { ok: false, error: 'the dashboard is not running in a JMAK window' };
  const r = await fetch(BASE + '/api/j4/' + route, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {})
  });
  return await r.json();
};
global.j4get = async (route) => (await fetch(BASE + '/api/j4/' + route)).json();

eval(js);

// ---- run -------------------------------------------------------------------
let ok = true;
function chk(name, cond, extra) {
  console.log(`  [${cond ? 'PASS' : 'FAIL'}] ${name} ${extra === undefined ? '' : extra}`);
  ok = ok && !!cond;
}

(async () => {
  const URL_APP = '/apps/jmak5-notepad/index.html';
  const before = await j4get('appstore/open-state');
  console.log('  windows before:', before.windows);

  // ---- 1. the real path: a new window -----------------------------------
  POST_MODE = 'live';
  await j4AppOpen(URL_APP);
  await new Promise(r => setTimeout(r, 800));
  const after = await j4get('appstore/open-state');
  console.log('  windows after :', after.windows, 'last.via:', after.last.via);
  chk('backend made a window', after.windows === before.windows + 1,
      `${before.windows} -> ${after.windows}`);
  chk('toast says opened', /opened in a new window/i.test(toasts.join(' | ')), toasts.slice(-1)[0]);
  chk('status card updated', /its own JMAK window/.test(out.innerHTML), out.innerHTML.slice(0, 90));

  // ---- 2. the fallback: shown inside JMAK --------------------------------
  POST_MODE = 'fail';
  modals.kids.length = 0;
  await j4AppOpen(URL_APP);
  await new Promise(r => setTimeout(r, 200));
  chk('fallback opened a viewer', modals.kids.length === 1, 'modals=' + modals.kids.length);
  const panel = modals.kids[0];
  chk('viewer is a full-screen modal', panel.className === 'modal-bg', panel.className);
  chk('viewer embeds the app', /<iframe class="j4-appframe" src="\/apps\/jmak5-notepad\/index\.html"/.test(panel.innerHTML));
  chk('viewer offers a new window', /Open in a new window/.test(panel.innerHTML));
  chk('viewer closes', /j4-appclose/.test(panel.innerHTML));

  // ---- 3. the second button: In JMAK -------------------------------------
  modals.kids.length = 0;
  j4AppOpenInJmak(URL_APP);
  chk('In JMAK button works', modals.kids.length === 1 &&
      /iframe/.test(modals.kids[0].innerHTML));

  console.log('RESULT:', ok ? 'PASS' : 'FAIL');
  process.exit(ok ? 0 : 1);
})();
