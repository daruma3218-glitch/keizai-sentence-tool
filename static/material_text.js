'use strict';
// 画像の文字を、AI に描き直させずにその場で打ち替える（2026-12-22）。
// 社長「画像の生成と決定までに時間が結構かかる」。手直しの約3分の1が文字だけの直しだったため。
// 囲んだ所の下地の色を読んで元の文字を消し、同じ色・同じ高さで打ち直す。囲みの外は、サーバーが元の絵のまま残す。
(function (root) {
  const THRESHOLD = 42;     // 下地の色とこれだけ違う点を、文字（や枠線）と見る
  const FONT = 'MaterialTextBold';

  const distance = (d, i, c) => Math.abs(d[i] - c[0]) + Math.abs(d[i + 1] - c[1]) + Math.abs(d[i + 2] - c[2]);

  // いちばん多い色（16段階にまとめて数え、その色の平均を返す）
  function commonColor(d, use) {
    const bins = new Map();
    for (let p = 0, i = 0; i < d.length; p++, i += 4) {
      if (use && !use(p, i)) continue;
      const key = (d[i] >> 4) << 8 | (d[i + 1] >> 4) << 4 | d[i + 2] >> 4;
      const bin = bins.get(key) || [0, 0, 0, 0];
      bin[0]++; bin[1] += d[i]; bin[2] += d[i + 1]; bin[3] += d[i + 2];
      bins.set(key, bin);
    }
    let best = null;
    for (const bin of bins.values()) if (!best || bin[0] > best[0]) best = bin;
    return best ? [best[1] / best[0], best[2] / best[0], best[3] / best[0]] : null;
  }

  // つながった点のかたまり。囲みの端に触れるものは、枠線や隣の絵なので文字に数えない
  function components(mask, w, h) {
    const label = new Int32Array(w * h), list = [], stack = [];
    for (let start = 0; start < mask.length; start++) {
      if (!mask[start] || label[start]) continue;
      const id = list.length + 1;
      const c = {id, count:0, x0:w, y0:h, x1:0, y1:0, edge:false};
      label[start] = id; stack.push(start);
      while (stack.length) {
        const p = stack.pop(), x = p % w, y = (p - x) / w;
        c.count++;
        if (x < c.x0) c.x0 = x; if (x > c.x1) c.x1 = x;
        if (y < c.y0) c.y0 = y; if (y > c.y1) c.y1 = y;
        if (!x || !y || x === w - 1 || y === h - 1) c.edge = true;
        for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
          const nx = x + dx, ny = y + dy;
          if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
          const q = ny * w + nx;
          if (mask[q] && !label[q]) { label[q] = id; stack.push(q); }
        }
      }
      list.push(c);
    }
    return {label, list};
  }

  // 囲みの中の「下地の色・文字の点・文字の色・行数」を読む
  function analyze(image, x, y, w, h, depth = 0) {
    const d = image.data;
    const bg = commonColor(d);
    const mask = new Uint8Array(w * h);
    for (let p = 0, i = 0; p < mask.length; p++, i += 4) mask[p] = distance(d, i, bg) > THRESHOLD ? 1 : 0;
    const {label, list} = components(mask, w, h);
    const inner = list.filter(c => !c.edge && c.count > 3);
    // 札の枠線ごと囲んだ時：ほかのかたまりを4つ以上含む、大きな輪は枠線。その内側で読み直す
    if (depth < 2) {
      const frame = inner.find(c => (c.x1 - c.x0) > w * .45 && (c.y1 - c.y0) > h * .4 &&
        c.count < (c.x1 - c.x0 + 1) * (c.y1 - c.y0 + 1) * .5 &&
        inner.filter(o => o !== c && o.x0 > c.x0 && o.x1 < c.x1 && o.y0 > c.y0 && o.y1 < c.y1).length >= 4);
      if (frame) {
        const nw = frame.x1 - frame.x0 + 1, nh = frame.y1 - frame.y0 + 1, cut = new Uint8ClampedArray(nw * nh * 4);
        for (let row = 0; row < nh; row++) {
          const from = ((frame.y0 + row) * w + frame.x0) * 4;
          cut.set(d.subarray(from, from + nw * 4), row * nw * 4);
        }
        return analyze({data:cut}, x + frame.x0, y + frame.y0, nw, nh, depth + 1);
      }
    }
    const kept = new Set(inner.map(c => c.id)), text = new Uint8Array(w * h), other = new Uint8Array(w * h);
    for (let p = 0; p < text.length; p++) if (label[p]) (kept.has(label[p]) ? text : other)[p] = 1;
    const main = inner.filter(c => c.count > 12);
    const box = main.length ? {x0:Math.min(...main.map(c => c.x0)), y0:Math.min(...main.map(c => c.y0)),
      x1:Math.max(...main.map(c => c.x1)), y1:Math.max(...main.map(c => c.y1))} : null;
    let farthest = 0;
    for (let p = 0, i = 0; p < text.length; p++, i += 4) if (text[p]) farthest = Math.max(farthest, distance(d, i, bg));
    const color = box ? commonColor(d, (p, i) => text[p] && distance(d, i, bg) > farthest * .55) : null;
    // 行の高さ：文字のある横の列を、すき間で分ける
    const lines = [];
    if (box) {
      let from = -1;
      for (let row = box.y0; row <= box.y1 + 1; row++) {
        let filled = false;
        if (row <= box.y1) for (let col = box.x0; col <= box.x1 && !filled; col++) filled = !!text[row * w + col];
        if (filled && from < 0) from = row;
        if (!filled && from >= 0) { lines.push([from, row]); from = -1; }
      }
    }
    const tall = Math.max(0, ...lines.map(([a, b]) => b - a));
    const count = lines.filter(([a, b]) => b - a > tall * .55).length || 1;
    // 下地がむら・柄・写真かどうか
    let n = 0, sum = 0;
    for (let p = 0, i = 0; p < mask.length; p++, i += 4) if (!mask[p]) { n++; sum += distance(d, i, bg); }
    const rough = n ? sum / n : 99, plain = rough < 14 && n > mask.length * .3;
    // 横に使える幅：文字のまん中から左右へ、枠線などにぶつかるまで
    let free = w;
    if (box) {
      const middle = Math.round((box.x0 + box.x1) / 2), blocked = col => {
        for (let row = box.y0; row <= box.y1; row++) if (other[row * w + col]) return true;
        return false;
      };
      let reach = 0;
      while (middle - reach > 0 && middle + reach < w - 1 && !blocked(middle - reach) && !blocked(middle + reach)) reach++;
      free = Math.max(box.x1 - box.x0 + 1, reach * 2);
    }
    return {x, y, w, h, data:d, bg, text, other, box, color, tall, count, rough, plain, free};
  }

  // 元の文字を消す。まわりの下地を、左右と上下の両方から近さで混ぜて埋める（無地なら下地の色のまま）
  function erase(found) {
    const {w, h, data, text, other, bg, plain} = found;
    const grow = new Uint8Array(w * h);
    const radius = Math.max(2, Math.min(4, Math.round(found.tall / 18)));
    for (let p = 0; p < text.length; p++) {
      if (!text[p]) continue;
      const x = p % w, y = (p - x) / w;
      for (let dy = -radius; dy <= radius; dy++) for (let dx = -radius; dx <= radius; dx++) {
        const nx = x + dx, ny = y + dy;
        if (nx >= 0 && ny >= 0 && nx < w && ny < h && !other[ny * w + nx]) grow[ny * w + nx] = 1;
      }
    }
    const out = new Uint8ClampedArray(data);
    const usable = p => !grow[p] && !other[p];
    for (let p = 0; p < grow.length; p++) {
      if (!grow[p]) continue;
      let color = bg;
      if (!plain) {
        const x = p % w, y = (p - x) / w, total = [0, 0, 0];
        let weight = 0;
        for (const [dx, dy] of [[-1, 0], [1, 0], [0, -1], [0, 1]]) {
          let nx = x + dx, ny = y + dy, step = 1;
          while (nx >= 0 && ny >= 0 && nx < w && ny < h && !usable(ny * w + nx)) { nx += dx; ny += dy; step++; }
          if (nx < 0 || ny < 0 || nx >= w || ny >= h) continue;
          const i = (ny * w + nx) * 4, share = 1 / step;
          weight += share;
          for (let k = 0; k < 3; k++) total[k] += data[i + k] * share;
        }
        if (weight) color = total.map(v => v / weight);
      }
      out.set([color[0], color[1], color[2], 255], p * 4);
    }
    return out;
  }

  // 今の文字だけを、下地から抜き出した透明な絵にする（字の形を変えずに、大きさ・色・位置を直すため）
  function glyphs(found) {
    const {w, h, data, text, bg, color} = found, out = new Uint8ClampedArray(w * h * 4);
    const full = Math.max(60, Math.abs(color[0] - bg[0]) + Math.abs(color[1] - bg[1]) + Math.abs(color[2] - bg[2]));
    for (let p = 0, i = 0; p < text.length; p++, i += 4) {
      if (!text[p]) continue;
      const alpha = Math.min(1, distance(data, i, bg) / (full * .85));
      for (let k = 0; k < 3; k++) out[i + k] = (data[i + k] - (1 - alpha) * bg[k]) / alpha;
      out[i + 3] = alpha * 255;
    }
    return out;
  }

  const hex = c => '#' + c.map(v => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0')).join('');

  function mount({onSave, onError}) {
    const $ = id => document.getElementById(id);
    const dialog = $('text-dialog');
    if (!dialog) return null;
    const canvas = $('text-canvas'), overlay = $('text-overlay'), stage = dialog.querySelector('.text-stage'), frame = dialog.querySelector('.text-frame');
    const ctx = canvas.getContext('2d', {willReadFrequently:true}), marks = overlay.getContext('2d');
    let original = null, edits = [], current = null, target = null, drag = null, saving = false, showOriginal = false, ticket = 0;
    let fontReady = null;

    function loadFont() {
      fontReady ||= new FontFace(FONT, 'url("' + dialog.dataset.font + '")', {weight:'700'}).load().then(face => { document.fonts.add(face); });
      fontReady.catch(() => { fontReady = null; });
      return fontReady;
    }
    const fontOf = size => '700 ' + size + 'px "' + FONT + '", "Noto Sans JP", sans-serif';

    function lineWidth(lines, size) {
      ctx.font = fontOf(size);
      return Math.max(1, ...lines.map(line => ctx.measureText(line).width));
    }
    // 文字の実際の上端・下端（ベースラインから）。数字だけの字は低く、「g」は下へ出る。読点やカンマは数えない
    function inkOf(lines, size) {
      ctx.font = fontOf(size);
      const each = lines.map(line => line.replace(/[,，、。]/g, '')).filter(line => line.trim()).map(line => ctx.measureText(line));
      return each.length ? {up:Math.max(...each.map(m => m.actualBoundingBoxAscent)), down:Math.max(...each.map(m => m.actualBoundingBoxDescent)),
        first:each[0].actualBoundingBoxAscent, last:each[each.length - 1].actualBoundingBoxDescent} : {up:size * .85, down:size * .1, first:size * .85, last:size * .1};
    }
    const textLines = edit => edit.value.replace(/\s+$/, '').split('\n');
    function baseSize(edit) {
      const {found} = edit;
      // 囲みに文字が無い（書き足す）時は、囲みの高さから決める
      const height = found.box ? found.tall : found.h * .62 / Math.max(1, textLines(edit).length);
      // 新しい字の高さを、元の字の高さにそろえる（「ー」や「・」だけの時に大きくなりすぎないよう、下限を置く）
      const ink = inkOf(textLines(edit), 100), size = height / Math.max(.74, (ink.up + ink.down) / 100), wide = lineWidth(textLines(edit), size);
      return Math.max(8, Math.min(size, size * (found.box ? found.free : found.w) * .96 / wide));
    }
    function center(edit) {
      const {found} = edit;
      const x = found.x + (found.box ? (found.box.x0 + found.box.x1 + 1) / 2 : found.w / 2);
      const y = found.y + (found.box ? (found.box.y0 + found.box.y1 + 1) / 2 : found.h / 2);
      return [x + edit.dx, y + edit.dy];
    }
    // 描く場所。消した範囲と新しい文字の範囲の両方を覆う四角を、保存する範囲にもする
    function layout(edit) {
      const {found} = edit, [cx, cy] = center(edit);
      if (edit.mode === 'erase') return {box:[found.x, found.y, found.x + found.w, found.y + found.h]};
      if (edit.mode === 'keep') {
        if (!found.box) return {box:[found.x, found.y, found.x + found.w, found.y + found.h]};
        const w = (found.box.x1 - found.box.x0 + 1) * edit.scale, h = (found.box.y1 - found.box.y0 + 1) * edit.scale;
        return {cx, cy, box:[cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]};
      }
      const lines = textLines(edit), size = baseSize(edit) * edit.scale, step = size * 1.22;
      const wide = lineWidth(lines, size), tall = step * (lines.length - 1) + size;
      const pad = size * .12 + (edit.outline ? size * .16 : 0);
      return {cx, cy, lines, size, step, box:[cx - wide / 2 - pad, cy - tall / 2 - pad, cx + wide / 2 + pad, cy + tall / 2 + pad]};
    }
    function layer(pixels, w, h) {
      const sheet = document.createElement('canvas');
      sheet.width = w; sheet.height = h;
      sheet.getContext('2d').putImageData(new ImageData(pixels, w, h), 0, 0);
      return sheet;
    }
    function paint(edit) {
      const {found} = edit, place = layout(edit);
      if (edit.mode === 'keep') {
        if (!found.box) return;
        edit.sheet ||= layer(glyphs(found), found.w, found.h);
        let sheet = edit.sheet;
        if (edit.color) {
          sheet = document.createElement('canvas');
          sheet.width = found.w; sheet.height = found.h;
          const tint = sheet.getContext('2d');
          tint.drawImage(edit.sheet, 0, 0);
          tint.globalCompositeOperation = 'source-in';
          tint.fillStyle = edit.color;
          tint.fillRect(0, 0, found.w, found.h);
        }
        const middle = [(found.box.x0 + found.box.x1 + 1) / 2, (found.box.y0 + found.box.y1 + 1) / 2];
        ctx.imageSmoothingQuality = 'high';
        ctx.drawImage(sheet, place.cx - middle[0] * edit.scale, place.cy - middle[1] * edit.scale, found.w * edit.scale, found.h * edit.scale);
        return;
      }
      if (edit.mode !== 'type' || !edit.value.trim()) return;
      ctx.font = fontOf(place.size);
      ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic'; ctx.lineJoin = 'round';
      const color = edit.color || (found.color ? hex(found.color) : '#1c1c1c');
      const ink = inkOf(place.lines, place.size), top = place.cy - ((place.lines.length - 1) * place.step - ink.first + ink.last) / 2;
      place.lines.forEach((line, index) => {
        const y = top + index * place.step;  // 1行目の上端から最後の行の下端までの真ん中を、元の字の真ん中に合わせる
        if (edit.outline) { ctx.strokeStyle = edit.outline; ctx.lineWidth = place.size * .24; ctx.strokeText(line, place.cx, y); }
        // 生成した絵の字は角が少し丸く太いので、同じ色で細く縁取って近づける
        ctx.strokeStyle = ctx.fillStyle = color;
        ctx.lineWidth = place.size * .018;  // 太くしすぎると、画数の多い字がつぶれる
        ctx.strokeText(line, place.cx, y);
        ctx.fillText(line, place.cx, y);
      });
    }
    function render() {
      if (!original) return;
      ctx.drawImage(original, 0, 0);
      if (!showOriginal) {
        for (const edit of edits) {
          if (!edit.found.box) continue;
          edit.clean ||= layer(erase(edit.found), edit.found.w, edit.found.h);
          ctx.drawImage(edit.clean, edit.found.x, edit.found.y);
        }
        edits.forEach(paint);
      }
      drawMarks();
    }
    function drawMarks() {
      marks.clearRect(0, 0, overlay.width, overlay.height);
      const line = Math.max(2, canvas.width / 700);
      const box = (b, color, dash) => {
        marks.strokeStyle = color; marks.lineWidth = line; marks.setLineDash(dash.map(v => v * line));
        marks.strokeRect(b[0], b[1], b[2] - b[0], b[3] - b[1]);
      };
      if (drag?.kind === 'box') box([Math.min(drag.from[0], drag.to[0]), Math.min(drag.from[1], drag.to[1]),
        Math.max(drag.from[0], drag.to[0]), Math.max(drag.from[1], drag.to[1])], '#e0312a', [4, 3]);
      if (!showOriginal) for (const edit of edits) box(layout(edit).box, edit === current ? '#0b7a6d' : 'rgba(11,122,109,.45)', edit === current ? [] : [4, 4]);
    }
    function fit() {
      if (!original) return;
      const room = stage.getBoundingClientRect(), style = getComputedStyle(stage);
      const w = room.width - parseFloat(style.paddingLeft) * 2, h = room.height - parseFloat(style.paddingTop) * 2;
      const scale = Math.min(w / canvas.width, h / canvas.height, 1.6);
      canvas.style.width = Math.floor(canvas.width * scale) + 'px';
      canvas.style.height = Math.floor(canvas.height * scale) + 'px';
    }
    const nameOf = edit => edit.mode === 'erase' ? '文字を消す' : edit.mode === 'keep' ? '今の文字を調整' : edit.value.trim().replace(/\n/g, ' ') || '（文字を入力）';
    const pending = edit => edit.mode === 'type' && !edit.value.trim();
    const untouched = edit => edit.mode === 'keep' && (!edit.found.box || (edit.scale === 1 && !edit.dx && !edit.dy && !edit.color));
    const ready = () => edits.length > 0 && !edits.some(edit => pending(edit) || untouched(edit));
    function sync() {
      const has = !!current;
      $('text-fields').hidden = !has; $('text-guide').hidden = has;
      $('text-list-box').hidden = !edits.length;
      $('text-list').innerHTML = edits.map((edit, index) => '<li><button type="button" data-index="' + index + '" aria-current="' + (edit === current) + '">' +
        (index + 1) + '. ' + root.Studio.escape(nameOf(edit)) + '</button><button type="button" data-remove="' + index + '" aria-label="この直しを取り消す">取り消す</button></li>').join('');
      for (const id of ['text-save', 'text-save-adopt']) $(id).disabled = saving || !ready();
      $('text-hint').textContent = saving ? '保存しています…' : !edits.length ? '画像代はかかりません。元の画像も残ります。' :
        edits.some(pending) ? '新しい文字を入力してください。' : edits.some(untouched) ? '大きさ・色・位置のどれかを変えてください。' : edits.length + 'か所を直しています。';
      if (!has) return;
      const {found, mode} = current;
      dialog.querySelectorAll('[data-text-mode]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.textMode === mode));
        button.disabled = !found.box && button.dataset.textMode !== 'type';
      });
      $('text-type-box').hidden = mode !== 'type';
      $('text-look').hidden = mode === 'erase';
      $('text-outline-box').hidden = mode !== 'type';
      if ($('text-value').value !== current.value) $('text-value').value = current.value;
      $('text-size').value = Math.round(current.scale * 100);
      $('text-size-value').value = Math.round(current.scale * 100) + '%';
      $('text-outline').value = current.outline;
      dialog.querySelectorAll('[data-color]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.color === current.color)));
      const same = dialog.querySelector('[data-color=""]');
      same.style.background = found.color ? hex(found.color) : '#1c1c1c';
      $('text-color').value = current.color || (found.color ? hex(found.color) : '#1c1c1c');
      const warning = $('text-warning');
      warning.textContent = !found.box ? '囲みの中に文字が見つかりません。このまま入力すると、文字を書き足せます。文字を直す時は、文字の外側に少し余白をとって囲み直してください。' :
        !found.plain ? '下地に柄や影があります。消した跡が残る時は、「指示して直す」（AI）を使ってください。' : '';
      warning.hidden = !warning.textContent;
    }
    function refresh() { render(); sync(); }

    function point(event) {
      const box = overlay.getBoundingClientRect();
      return [Math.max(0, Math.min(canvas.width, (event.clientX - box.left) * canvas.width / box.width)),
        Math.max(0, Math.min(canvas.height, (event.clientY - box.top) * canvas.height / box.height))];
    }
    function addEdit(a, b) {
      const x = Math.floor(Math.min(a[0], b[0])), y = Math.floor(Math.min(a[1], b[1]));
      const w = Math.ceil(Math.max(a[0], b[0])) - x, h = Math.ceil(Math.max(a[1], b[1])) - y;
      if (w < 10 || h < 10) return;
      ctx.drawImage(original, 0, 0);
      const found = analyze(ctx.getImageData(x, y, w, h), x, y, w, h);
      current = {found, mode:'type', value:'', scale:1, dx:0, dy:0, color:'', outline:''};
      edits.push(current);
      refresh();
      $('text-value').focus({preventScroll:true});
    }
    overlay.addEventListener('pointerdown', event => {
      if (!original || saving || !event.isPrimary || event.button) return;
      event.preventDefault();
      const at = point(event);
      const hit = [...edits].reverse().find(edit => { const b = layout(edit).box; return edit.mode !== 'erase' && !pending(edit) && at[0] >= b[0] && at[0] <= b[2] && at[1] >= b[1] && at[1] <= b[3]; });
      drag = hit ? {kind:'move', edit:hit, from:at, dx:hit.dx, dy:hit.dy} : {kind:'box', from:at, to:at};
      if (hit) current = hit;
      overlay.setPointerCapture(event.pointerId);
      refresh();
    });
    overlay.addEventListener('pointermove', event => {
      if (!drag) return;
      const at = point(event);
      if (drag.kind === 'box') { drag.to = at; drawMarks(); return; }
      drag.edit.dx = drag.dx + at[0] - drag.from[0]; drag.edit.dy = drag.dy + at[1] - drag.from[1];
      render();
    });
    overlay.addEventListener('pointerup', () => {
      const done = drag; drag = null;
      if (done?.kind === 'box') { addEdit(done.from, done.to); drawMarks(); } else refresh();
    });
    overlay.addEventListener('pointercancel', () => { drag = null; refresh(); });

    dialog.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button || saving) return;
      if (button.dataset.index) { current = edits[Number(button.dataset.index)]; refresh(); return; }
      if (button.dataset.remove) { edits.splice(Number(button.dataset.remove), 1); if (!edits.includes(current)) current = edits.at(-1) || null; refresh(); return; }
      if (!current) return;
      if (button.dataset.textMode) { current.mode = button.dataset.textMode; refresh(); if (current.mode === 'type') $('text-value').focus({preventScroll:true}); }
      else if ('color' in button.dataset) { current.color = button.dataset.color; refresh(); }
      else if (button.dataset.sizeStep) { setSize(Math.round(current.scale * 100) + Number(button.dataset.sizeStep)); }
      else if (button.dataset.nudge) {
        const [dx, dy] = button.dataset.nudge.split(',').map(Number), step = Math.max(2, Math.round(canvas.width / 380));
        current.dx += dx * step; current.dy += dy * step; refresh();
      }
    });
    function setSize(percent) { current.scale = Math.max(30, Math.min(300, percent)) / 100; refresh(); }
    $('text-size').addEventListener('input', event => { if (current) setSize(Number(event.target.value)); });
    $('text-value').addEventListener('input', event => { if (current) { current.value = event.target.value; refresh(); } });
    $('text-color').addEventListener('input', event => { if (current) { current.color = event.target.value; refresh(); } });
    $('text-outline').addEventListener('change', event => { if (current) { current.outline = event.target.value; refresh(); } });
    const compare = $('text-compare');
    const showing = value => () => { if (showOriginal !== value) { showOriginal = value; render(); } };
    compare.addEventListener('pointerdown', showing(true));
    for (const name of ['pointerup', 'pointerleave', 'pointercancel', 'blur']) compare.addEventListener(name, showing(false));
    compare.addEventListener('keydown', event => { if ([' ', 'Enter'].includes(event.key)) showing(true)(); });
    compare.addEventListener('keyup', showing(false));

    async function save(adopt) {
      if (saving || !ready()) return;
      saving = true; showOriginal = false; refresh();
      try {
        const boxes = edits.flatMap(edit => {
          const list = [layout(edit).box];
          if (edit.found.box) list.push([edit.found.x, edit.found.y, edit.found.x + edit.found.w, edit.found.y + edit.found.h]);
          return list;
        }).map(b => [Math.max(0, Math.floor(b[0]) - 2), Math.max(0, Math.floor(b[1]) - 2),
          Math.min(canvas.width, Math.ceil(b[2]) + 2), Math.min(canvas.height, Math.ceil(b[3]) + 2)]).filter(b => b[2] > b[0] && b[3] > b[1]);
        const blob = await new Promise((resolve, reject) => canvas.toBlob(value => value ? resolve(value) : reject(new Error('画像を書き出せませんでした。')), 'image/png'));
        const summary = edits.map(edit => ({mode:edit.mode, text:edit.mode === 'type' ? edit.value.trim() : '', scale:edit.scale, color:edit.color}));
        if (await onSave({...target, blob, boxes, summary, adopt})) { edits = []; dialog.close(); }
      } catch (error) { onError(error); }
      finally { saving = false; if (dialog.open) sync(); }
    }
    $('text-save').addEventListener('click', () => save(false));
    $('text-save-adopt').addEventListener('click', () => save(true));
    $('text-value').addEventListener('keydown', event => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) save(true); });
    $('text-close').addEventListener('click', () => dialog.requestClose ? dialog.requestClose() : dialog.close());
    dialog.addEventListener('cancel', event => {
      if (event.target !== dialog) return;
      if (saving || edits.some(edit => edit.value.trim() || edit.mode !== 'type') && !root.confirm('直した内容を保存せずに閉じますか？')) event.preventDefault();
    });
    dialog.addEventListener('close', () => { if (!saving) { original = null; edits = []; current = null; } });
    if (root.ResizeObserver) new ResizeObserver(fit).observe(stage);

    return {
      async open({no, candidate, url, sentence, adopted}) {
        const mine = ++ticket;
        target = {no, candidate}; edits = []; current = null; original = null; saving = false; showOriginal = false;
        $('text-scene').textContent = '場面 ' + no + '　' + sentence;
        $('text-save-adopt').textContent = adopted ? '保存して差し替える' : '保存して採用する';
        canvas.width = overlay.width = canvas.height = overlay.height = 0;
        sync();
        dialog.showModal();
        try {
          const image = new Image();
          image.src = url;
          await Promise.all([image.decode(), loadFont()]);
          if (mine !== ticket || !dialog.open) return;
          original = image;
          canvas.width = overlay.width = image.naturalWidth; canvas.height = overlay.height = image.naturalHeight;
          fit(); refresh();
        } catch (_) {
          if (mine !== ticket) return;
          dialog.close();
          onError(new Error('画像か字体を読み込めませんでした。画面を再読み込みして、もう一度お試しください。'));
        }
      }
    };
  }
  root.MaterialText = {mount, analyze, erase, commonColor};
})(window);
