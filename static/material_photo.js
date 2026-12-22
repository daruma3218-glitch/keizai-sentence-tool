'use strict';

// The original is a candidate. A second file is a reference for this edit only.
window.MaterialPhoto = function ({getData, cardSrc, loadCards, onMode}) {
  const $ = id => document.getElementById(id);
  const dialog = $('variant-dialog'), modes = $('photo-modes'), from = $('combine-from');
  const mainFile = $('image-file'), secondFile = $('combine-file'), instruction = $('instruction');
  const urls = new Map();
  let op, secondId = '';

  function clearPreview(image) {
    if (!urls.has(image)) return;
    URL.revokeObjectURL(urls.get(image));
    urls.delete(image);
    image.removeAttribute('src');
    image.hidden = true;
  }
  function preview(input, image) {
    clearPreview(image);
    $('photo-error').hidden = true;
    const file = input.files[0];
    if (!file) return;
    if (!/\.(png|jpe?g|webp)$/i.test(file.name) || !file.size) {
      input.value = '';
      return invalid('PNG・JPEG・WebPの画像を選んでください。', input);
    }
    const url = URL.createObjectURL(file);
    urls.set(image, url);
    image.src = url;
    image.hidden = false;
  }
  function release() {
    for (const image of urls.keys()) clearPreview(image);
    mainFile.value = secondFile.value = '';
  }
  dialog.addEventListener('close', () => { if (!dialog.open) release(); });
  mainFile.addEventListener('change', () => preview(mainFile, $('variant-preview')));
  secondFile.addEventListener('change', () => preview(secondFile, $('combine-preview')));
  function choices(no) {
    const lib = getData().library;
    return MaterialView.candidates(lib, no).filter(c => c.id !== op.candidate_id);
  }
  function setScenes() {
    const options = $('combine-scenes');
    options.replaceChildren();
    for (const row of getData().rows) {
      const no = String(row.no);
      if (!choices(no).length) continue;
      const label = '場面 ' + no + ' · ' + String(row.sentence || '').slice(0, 24);
      const option = new Option(no === op.no ? 'この場面の候補' : label, no);
      if (no === op.no) options.prepend(option); else options.append(option);
    }
    options.disabled = !options.childElementCount;
  }
  function example() {
    return from.value
      ? '2枚目の人物だけを元写真の右下に小さく配置。イラストのタッチを残し、値札や数字に重ならないように。'
      : '市場の写真はそのままに、右下に買い物客のイラストを小さく追加。値札や数字は変えないで。';
  }
  function updateExample() {
    const editing = op.kind === 'photo_edit';
    $('photo-example').hidden = !editing || !!instruction.value.trim();
    if (editing) instruction.placeholder = '例　' + example();
  }
  $('photo-example').addEventListener('click', () => {
    if (!instruction.value.trim()) instruction.value = example();
    updateExample();
    instruction.focus();
  });
  instruction.addEventListener('input', () => { if (op) updateExample(); });
  function changeReference() {
    const no = from.value, file = no === 'file', grid = $('combine-options');
    clearPreview($('combine-preview'));
    secondFile.value = '';
    secondFile.required = file;
    $('combine-file-field').hidden = !file;
    $('combine-help').hidden = !no;
    // The chosen artwork takes the place of the automatic character reference.
    if ($('edit-person-field') && op.kind === 'edit') {
      $('edit-person-field').hidden = !!no;
      if (no) $('edit-person').value = 'auto';
    }
    $('photo-error').hidden = true;
    grid.hidden = !no || file;
    grid.replaceChildren();
    secondId = '';
    updateExample();
    if (grid.hidden) return;
    const ids = MaterialView.selectedIds(getData().library, no);
    for (const c of MaterialView.displayOrder(choices(no), ids)) {
      const button = document.createElement('button'), img = new Image(), label = document.createElement('span');
      button.type = 'button';
      button.className = 'reuse-option';
      button.setAttribute('aria-pressed', 'false');
      img.dataset.cardSrc = cardSrc(c); img.alt = '';
      label.textContent = (ids.includes(c.id) ? '採用中 · ' : '') + c.label;
      button.append(img, label);
      button.addEventListener('click', () => {
        secondId = c.id;
        for (const item of grid.children) item.setAttribute('aria-pressed', String(item === button));
        $('photo-error').hidden = true;
      });
      grid.append(button);
    }
    loadCards(grid);
  }
  from.addEventListener('change', changeReference);
  function mode(kind) {
    op.kind = kind;
    const paid = kind === 'photo_edit';
    $('instruction-label').hidden = instruction.hidden = $('combine-field').hidden = !paid;
    instruction.required = paid;
    secondFile.required = paid && from.value === 'file';
    $('variant-title').textContent = '写真・画像を取り込む';
    $('instruction-label').textContent = '加工の指示（コメント）';
    $('variant-submit').textContent = paid ? '加工案を作る（画像1枚分）' : 'そのまま取り込む';
    $('variant-help').textContent = paid
      ? '画像と指示を画像AIに送り、生成料がかかります。元画像と加工案を比べ、数字や文字を確認してから採用してください。'
      : '画像AIは使いません。元画像を候補に追加し、今の採用はそのまま残します。';
    $('photo-error').hidden = true;
    updateExample();
    onMode(paid ? op.no : '');
  }
  modes.addEventListener('change', event => mode(event.target.value));
  function reset(operation) {
    release();
    op = operation;
    const importing = ['upload','photo_edit'].includes(op.kind);
    dialog.classList.toggle('photo-import', importing);
    mainFile.required = importing;
    $('photo-file-field').hidden = modes.hidden = !importing;
    $('combine-field').hidden = op.kind !== 'edit';
    $('photo-error').hidden = true;
    from.value = '';
    changeReference();
    if (importing || op.kind === 'edit') setScenes();
    if (importing) {
      modes.querySelector('input[value="' + op.kind + '"]').checked = true;
      mode(op.kind);
    }
  }
  function invalid(message, el) {
    $('photo-error').textContent = message;
    $('photo-error').hidden = false;
    el?.focus();
    return false;
  }
  function append(body) {
    const editing = op.kind === 'photo_edit' || op.kind === 'edit';
    if (editing && !instruction.value.trim()) return invalid('加工の指示を入力してください。', instruction);
    const main = mainFile.required && mainFile.files[0];
    const other = editing && from.value === 'file' && secondFile.files[0];
    if (editing && from.value === 'file' && !other)
      return invalid('組み合わせる画像を選んでください。', secondFile);
    if ((main?.size || 0) + (other?.size || 0) >= 20 * 1024 * 1024 - 16384)
      return invalid('添付ファイルの合計が大きすぎます。20MB未満に縮小してください。', main ? mainFile : secondFile);
    if (main) body.append('image', main);
    if (other) body.append('combine_image', other);
    else if (editing && from.value) {
      if (!secondId || !choices(from.value).some(c => c.id === secondId))
        return invalid('組み合わせる候補を1枚選んでください。', $('combine-options').querySelector('button') || from);
      body.append('combine_no', from.value);
      body.append('combine_id', secondId);
    }
    return true;
  }
  return {reset, append};
};
