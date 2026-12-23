// 生成の開始に付ける番号：同じ内容なら同じ番号（二重に始めない）、内容が違えば別の番号（前の回を開かない）
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {create} = require('../static/start_key.js');

const form = fields => { const data = new FormData(); for (const [name, value] of Object.entries(fields)) data.append(name, value); return data; };
const file = (text, name = 'a.txt', lastModified = 1000) => new File([text], name, {lastModified});

test('the same contents keep the same number, even after sending something else', () => {
  const keys = create(), first = keys.of(form({manuscript_text:'原稿A', channel_id:'x'}));
  const again = form({manuscript_text:'原稿A', channel_id:'x'});
  again.set('start_key', first);  // 前に付けた番号は、内容に数えない
  assert.equal(keys.of(again), first);
  const other = keys.of(form({manuscript_text:'原稿B', channel_id:'x'}));
  assert.notEqual(other, first);
  assert.equal(keys.of(form({manuscript_text:'原稿A', channel_id:'x'})), first);
  assert.notEqual(keys.of(form({manuscript_text:'原稿A', channel_id:'y'})), first);
});

test('files are told apart by name, size and date, and an empty file field is the same as nothing chosen', () => {
  const keys = create(), one = keys.of(form({manuscript_file:file('原稿A')}));
  assert.equal(keys.of(form({manuscript_file:file('原稿A')})), one);
  for (const changed of [file('原稿A', 'b.txt'), file('原稿Aの続き'), file('原稿B', 'a.txt', 2000)]) assert.notEqual(keys.of(form({manuscript_file:changed})), one);
  assert.notEqual(keys.of(form({manuscript_file:file('', '')})), one);
  assert.equal(keys.of(form({manuscript_file:file('', '', 1)})), keys.of(form({manuscript_file:file('', '', 2)})));
});

test('coming back to the page starts a new number', () => {
  const keys = create(), contents = {manuscript_text:'原稿A'}, first = keys.of(form(contents));
  keys.clear();
  assert.notEqual(keys.of(form(contents)), first);
  assert.match(first, /^[\w-]{8,}$/);
});

test('both start pages put the number on last, after every field is ready', () => {
  for (const [name, variable] of [['templates/upload.html', 'formData'], ['static/channel_diagram.js', 'body']]) {
    const source = fs.readFileSync(path.join(__dirname, '..', name), 'utf8'), at = source.indexOf(variable + ".set('start_key', startKeys.of(" + variable + '))');
    assert.ok(at > 0, name);
    const rest = source.slice(at + 20, source.indexOf("'/start'", at));
    assert.doesNotMatch(rest, new RegExp(variable + '\\.(set|append|delete)\\('), name);
  }
});
