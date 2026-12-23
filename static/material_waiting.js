'use strict';
// サーバーにつながらない間に押した採用・書いた指示を、この端末に残しておく部品（2026-12-23）。
// 画面を閉じても消えず、つながったら続きを送る。押した時から場面が変わっていたら、送らずに本人へ見せる（ほかの人の採用を消さない）。
(function (root) {
  const DAY = 24 * 60 * 60 * 1000;

  // 端末に残す一覧。別のタブも同じ一覧を使うので、変えるたびに読み直してから書く。
  // 端末に書けない環境では、画面を開いている間だけ覚えておく。valid：中身が壊れた控え（1件でほかの控えまで止まる）を外す
  function list(key, storage, {max = 200, days = 30, valid = () => true} = {}) {
    let inside = null;
    function usable(item) {
      try { return !!item?.id && Date.now() - item.at < days * DAY && !!valid(item); } catch (_) { return false; }
    }
    function all() {
      if (inside) return [...inside];
      try {
        const saved = JSON.parse(storage.getItem(key) || '[]');
        return Array.isArray(saved) ? saved.filter(usable) : [];
      } catch (_) { return []; }
    }
    function write(items) {
      const kept = items.slice(-max);
      inside = null;
      try { if (kept.length) storage.setItem(key, JSON.stringify(kept)); else storage.removeItem(key); }
      catch (_) { inside = kept; }
    }
    return {
      all,
      get:id => all().find(item => item.id === id),
      put(item) {
        const items = all(), at = items.findIndex(other => other.id === item.id), entry = {at:Date.now(), ...item};
        if (at < 0) items.push(entry); else items[at] = entry;
        write(items);
      },
      // 別のタブが先に片づけた物は、書き戻さない
      update(id, change) {
        const items = all(), item = items.find(other => other.id === id);
        if (item) { Object.assign(item, change); write(items); }
        return item;
      },
      drop(id) { write(all().filter(item => item.id !== id)); },
      durable:() => inside === null,  // 閉じても残るか（端末に書けない環境では残らない）
    };
  }

  const chosen = (lib, no) => lib.selections?.[no] ? [lib.selections[no], ...(lib.additional_selections?.[no] || [])] : [];
  // 場面の採用・表示・要修正・非表示の状態。押した時と同じかを比べる
  const state = (lib, no) => JSON.stringify([chosen(lib, String(no)), lib.display?.[no] || '', lib.flags?.[no] || '',
    (lib.candidates?.[no] || []).filter(c => lib.hidden_candidates?.[c.id]).map(c => c.id)]);

  // 順番を1つ動かした後の並び。動かせない時は null
  function moved(ids, id, step) {
    const at = ids.indexOf(id), to = at + step, next = [...ids];
    if (at < 0 || to < 0 || to >= ids.length) return null;
    [next[at], next[to]] = [next[to], next[at]];
    return next;
  }

  // その変更が、もう反映されているか（返事だけ届かなかった時・ほかの人が同じ変更をした時）
  function inPlace(lib, {no, action, candidate_id:id, replace_id:replaced, note, before}) {
    const now = chosen(lib, String(no)), shown = lib.display?.[no], covered = shown === 'hold' || shown === 'none';
    switch (action) {
      case 'select': return !covered && (replaced ? now.includes(id) && !now.includes(replaced) : now[0] === id);
      case 'append': return now.includes(id);
      case 'clear': return id ? !now.includes(id) : !now.length;
      case 'earlier': case 'later': {
        const wanted = before && moved(JSON.parse(before)[0], id, action === 'earlier' ? -1 : 1);
        return !!wanted && JSON.stringify(wanted) === JSON.stringify(now);
      }
      case 'hide': return !!lib.hidden_candidates?.[id];
      case 'restore': return !lib.hidden_candidates?.[id];
      case 'flag': return lib.flags?.[no] === (note || '要修正').slice(0, 500);
      case 'unflag': return !lib.flags?.[no];
      case 'image': return shown === action;
      default: return shown === action && !now.length;  // hold・none は、採用も外す
    }
  }

  // 押した時の場面（before）に、その変更だけを当てた状態。決まりはサーバー（material_store.selection_change）と同じ
  function after(lib, {no, action, candidate_id:id, replace_id:replaced, note, before}) {
    let [ids, shown, flag, hidden] = JSON.parse(before);
    const covered = shown === 'hold' || shown === 'none';
    switch (action) {
      case 'select': if (!ids.includes(id)) ids.splice(Math.max(ids.indexOf(replaced), 0), 1, id); shown = 'image'; break;
      case 'append': if (!ids.includes(id)) { if (!ids.length || covered) shown = 'image'; ids.push(id); } break;
      case 'clear': ids = ids.filter(item => item !== (id || ids[0])); break;
      case 'earlier': case 'later': ids = moved(ids, id, action === 'earlier' ? -1 : 1) || ids; break;
      case 'hide': hidden = [...hidden, id]; break;
      case 'restore': hidden = hidden.filter(item => item !== id); break;
      case 'flag': flag = (note || '要修正').slice(0, 500); break;
      case 'unflag': flag = ''; break;
      case 'image': shown = 'image'; break;
      default: shown = action; ids = [];  // hold・none は、採用も外す
    }
    return JSON.stringify([ids, shown, flag, (lib.candidates?.[no] || []).map(c => c.id).filter(item => hidden.includes(item))]);
  }

  // 比べる所。「要修正」のメモは採用と別の欄なので、メモだけを比べる（採用が変わっただけで、書いたメモを断らない）
  const compared = ({action}, text) => action === 'flag' || action === 'unflag' ? JSON.parse(text)[2] : text;

  // 1つの変更を保存する。ほかの人の保存と重なった時（409）は、最新を読み直してやり直す。
  // 押した時（before）と場面が違えば送らず、moved と最新の内容（latest）を付けて断る。known は、いま読んだばかりの内容
  async function save(change, {read, send, known = null, tries = 6}) {
    for (let refused = null; ; tries -= 1) {
      const latest = known || await read(), lib = latest.library;
      known = null;
      // 番号が進んでいないのに断られたのは、重なりではなく、できない操作だった時
      if (refused && (tries <= 0 || lib.selection_revision === refused.at)) throw refused.error;
      if (inPlace(lib, change)) return latest;
      if (compared(change, state(lib, change.no)) !== compared(change, change.before)) {
        throw Object.assign(new Error('待っている間に、ほかの操作でこの場面が変わりました。'), {status:409, moved:true, latest});
      }
      try { return await send(lib); }
      catch (error) {
        if (error.status !== 409) throw error;
        refused = {error, at:lib.selection_revision};
      }
    }
  }

  // 1件保存できたら、同じ場面の後ろの変更は「保存した後の場面」から始まったものとして扱う（自分の変更どうしを食い違いにしない）。
  // いまの場面が「押した時の場面＋その変更」と違う時は、ほかの人の操作も入っているので、付け替えずに確かめてもらう
  function rebase(changes, done, lib) {
    const expected = after(lib, done), now = state(lib, done.no);
    return changes
      .filter(change => change.id !== done.id && String(change.no) === String(done.no) && change.before === done.before && compared(change, expected) === compared(change, now))
      .map(change => ({...change, before:now}));
  }

  // 保存できずに残っている変更（old）が、後から保存できた変更（done）で要らなくなったか
  const GROUPS = [['select','clear','image','hold','none'], ['flag','unflag']];
  const replaces = (done, old) => String(done.no) === String(old.no) && (GROUPS.some(group => group.includes(done.action) && group.includes(old.action)) ||
    done.candidate_id === old.candidate_id && (done.action === old.action || ['hide','restore'].includes(done.action) && ['hide','restore'].includes(old.action)));

  // 待てば通る失敗か（通信切れ・ログイン切れ・入れ替え中・混み合い・空き容量不足など）。500 は続くこともあるので、呼ぶ側が回数を区切る
  const waits = ({status}) => !status || [401, 408, 425, 429, 500, 502, 503, 504, 507].includes(status) || status >= 520 && status <= 530;

  // 保存していないと分かる断りか。それ以外の失敗は、保存された後に返事だけ届かなかったかもしれない
  const turnedAway = ({status, code}) => code === 'deployment_pending' || [400, 401, 403, 404, 409, 413, 425, 429].includes(status);

  const LABELS = {select:'採用', append:'追加の採用', clear:'採用の解除', earlier:'順番を前へ', later:'順番を後ろへ', hide:'候補から非表示',
    restore:'候補に戻す', flag:'要修正のメモ', unflag:'要修正の解除', image:'「素材を切り替え」', hold:'「前の素材を継続」', none:'「素材なし」'};
  const label = ({action}) => LABELS[action] || '変更';

  const api = {DAY, list, state, after, inPlace, save, rebase, replaces, waits, turnedAway, label};
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.MaterialWaiting = api;
})(typeof window === 'object' ? window : {});
