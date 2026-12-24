// 図解スタジオの画面を中に出すページ（templates/material_diagram.html）：枠の中で開いた画面に合わせて、外のアドレスを変える
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname, '..', 'static', 'material_diagram.js'), 'utf8');
const STUDIO = 'https://zukai.apprendre.jp';

function open(address, newHere) {
  const parts = {}, went = [], heard = {};
  const part = id => parts[id] ||= {hidden: false, textContent: '', dataset: {}, addEventListener() {}, setAttribute() {}, removeAttribute() {}, contentWindow: {postMessage() {}}};
  part('diagram-editor').dataset.src = STUDIO + address;
  const location = {pathname: '/materials/diagram', search: '', assign: url => went.push(url), reload() {}};
  vm.runInNewContext(code, {
    URL, URLSearchParams, setTimeout: () => 0, clearTimeout() {}, location, window: {addEventListener: (name, run) => { heard[name] = run; }},
    history: {replaceState: (_a, _b, url) => { [location.pathname, location.search = ''] = url.split(/(?=\?)/); }},
    document: {title: '', body: {dataset: newHere ? {newHere: '1'} : {}}, getElementById: part},
  });
  return {went, shown: () => location.pathname + location.search,
    says: (message, origin = STUDIO) => heard.message({origin, source: part('diagram-editor').contentWindow, data: {type: 'diagram-view-v1', card: '', retry: '', photo: false, ...message}})};
}

test('切り替えた後は、枠の中で「新しく作る」を選んだ時も、素材スタジオの画面で作る', () => {
  const page = open('/materials/diagram/jobs/20261201_100000_abcdef', true);
  page.says({path: '/materials/diagram/history'});
  assert.deepEqual(page.went, []);
  page.says({path: '/materials/diagram'});
  page.says({path: '/materials/diagram', card: 'Ab12Cd34'});
  assert.deepEqual(page.went, ['/materials/diagram', '/materials/diagram?card=Ab12Cd34']);
});

test('以前の図解の「同じ設定で作り直す」は、切り替えた後も枠の中で続ける', () => {
  const page = open('/materials/diagram/jobs/20261201_100000_abcdef', true);
  page.says({path: '/materials/diagram', retry: '20261201_100000_abcdef'});
  assert.deepEqual(page.went, []);
  assert.equal(page.shown(), '/materials/diagram?retry=20261201_100000_abcdef');
});

test('切り替える前は、枠の中の画面のまま。知らない所からの合図では動かない', () => {
  const page = open('/materials/diagram', false);
  page.says({path: '/materials/diagram', card: 'Ab12Cd34'});
  assert.equal(page.shown(), '/materials/diagram?card=Ab12Cd34');
  page.says({path: '/materials/diagram/jobs/20261201_100000_abcdef'}, 'https://example.com');
  assert.deepEqual([page.went, page.shown()], [[], '/materials/diagram?card=Ab12Cd34']);
});
