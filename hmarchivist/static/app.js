// HMArchive's only script: the page works without it (hmkit blocks/ui.md, progressive enhancement).
// Operations (docs/user.md, "Operations"): the board's folds, folder reorder and merge, label editor,
// menus and details panel. The wires, the dot drag and the tap-to-link are the kit's (board.js, hmkit
// blocks/ui.md "The mapping board"): this file draws no link and sends none. Every other change is the
// page's own form post, sent by fetch ("causing full page reload and jump to the top").
(function () {
  document.documentElement.classList.add('js');
  var base = document.body.dataset.base || '';
  // HMC serves every app from one origin, so a key carries this install's name (contract §2 rule 8).
  var keep = function (area, k, v) {
    k = (base.slice(1) || 'hmarchivist') + ':' + k;
    try {
      if (v === undefined) return JSON.parse(area.getItem(k) || 'null');
      if (v === null) area.removeItem(k); else area.setItem(k, JSON.stringify(v));
    } catch (x) { return null; }
    return null;
  };
  // The words this page shows, in the reader's language: the server renders them once as JSON (#hm-words,
  // the `js.` keys of hmarchivist/i18n/*.json). A key it did not send reads as its own name, which is a
  // visible bug in the test, not a blank in the menu; {name} is filled from vars.
  var words = (function () {
    try { return JSON.parse((document.getElementById('hm-words') || {}).textContent || '{}'); } catch (x) { return {}; }
  })();
  var w = function (key, vars) {
    return String(words[key] || key).replace(/\{(\w+)\}/g, function (m, k) { return vars && k in vars ? vars[k] : m; });
  };
  var S = function (k, v) { return keep(window.sessionStorage, k, v); };
  var L = function (k, v) { return keep(window.localStorage, k, v); };
  var tell = function (text) {
    document.querySelectorAll('.msg.float').forEach(function (m) { m.remove(); });
    var t = document.createElement('p');
    t.className = 'msg float'; t.setAttribute('role', 'status'); t.textContent = text;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 4000);
  };

  // --- Upload, first in Tools and on an empty archive: the link opens the file picker at once, and choosing sends.
  // The kit's bars replace <main> while someone searches, so everything here listens on the document.
  var up = document.getElementById('up');
  document.addEventListener('click', function (e) {
    var a = e.target.closest('[data-upload]');
    if (!a || !up || !up.closest('#quick')) return;
    e.preventDefault();
    var d = a.closest('details');
    if (d) d.open = false;
    up.click();
  });
  if (up && up.closest('#quick')) up.addEventListener('change', function () { if (up.files.length) up.form.submit(); });

  // --- Select (hmkit ui/bars.js says when it starts and ends): a press marks a document, the header's actions take them all.
  var selecting = false;
  var rows = function (cls) { return Array.prototype.slice.call(document.querySelectorAll('main li[data-id]' + (cls || ''))); };
  var counted = function () {
    var ids = {};
    rows('.sel').forEach(function (li) { ids[li.dataset.id] = 1; });
    return Object.keys(ids);
  };
  var tally = function () {
    var n = counted().length, box = document.querySelector('[data-counted]');
    if (box && window.hmBars) window.hmBars.count(box.dataset.counted.replace('{n}', n));
    document.querySelectorAll('[data-act]').forEach(function (b) { b.disabled = b.hasAttribute('data-one') ? n !== 1 : !n; });
  };
  document.addEventListener('hm:select', function (e) {
    selecting = e.detail.on;
    rows().forEach(function (li) {
      var a = li.querySelector('a');
      li.classList.remove('sel');
      if (selecting) { a.setAttribute('role', 'button'); a.setAttribute('aria-pressed', 'false'); } else { a.removeAttribute('role'); a.removeAttribute('aria-pressed'); }
    });
    if (selecting) tally();
  });
  document.addEventListener('click', function (e) {
    var li = selecting && e.target.closest('main li');
    if (li) {
      e.preventDefault();   // a folder's row leads nowhere while documents are chosen
      if (li.dataset.id) li.querySelector('a').setAttribute('aria-pressed', String(li.classList.toggle('sel')));
      tally();
      return;
    }
    var act = e.target.closest('[data-act]'), no = e.target.closest('dialog [data-close]');
    if (no) no.closest('dialog').close();
    if (!act) return;
    if (act.dataset.act === 'send') { location.href = act.dataset.to + encodeURIComponent(act.dataset.uri + counted()[0]); return; }
    var ask = document.getElementById('ask-' + act.dataset.act);
    ask.querySelector('[name=ids]').value = counted().join(',');
    ask.showModal();
  });
  document.addEventListener('keydown', function (e) {
    if (selecting && e.key === ' ' && e.target.closest('main li')) { e.preventDefault(); e.target.click(); }
  });

  // --- a wide window: a document opens beside the list, which keeps its place
  (function () {
    var roomy = window.matchMedia('(min-width: 1000px)'), pane = null, open = null;
    var shut = function () {
      if (pane) pane.remove();
      if (open) open.classList.remove('open');
      pane = open = null;
      document.body.classList.remove('beside');
    };
    document.addEventListener('click', function (e) {
      var a = e.target.closest('main.wide li[data-id] a.doc');
      if (!a || selecting || e.defaultPrevented || !roomy.matches || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      fetch(a.href, {credentials: 'same-origin'}).then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); }).then(function (text) {
        var got = new DOMParser().parseFromString(text, 'text/html').querySelector('main'), main = document.querySelector('main');
        if (!got || !got.querySelector('.detail')) throw new Error('no page');
        shut();
        open = a.closest('li');
        open.classList.add('open');
        pane = document.createElement('aside');
        pane.className = 'pane'; pane.tabIndex = -1;
        var h = document.createElement('h2');
        h.textContent = a.querySelector('.t').textContent;
        pane.appendChild(h);
        pane.append.apply(pane, got.childNodes);
        main.appendChild(pane);
        document.body.classList.add('beside');
        init(pane);
        pane.focus({preventScroll: true});
      }).catch(function () { location.href = a.href; });
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && pane && !document.querySelector('dialog[open]')) shut(); });
    ['hm:page', 'hm:select'].forEach(function (n) { document.addEventListener(n, shut); });
  })();

  // --- About: the version read again, no-store, from the unauthenticated version route (healthz), and whether
  // this is the installed copy or a tab (hmkit design/webapp.md §7c).
  var aboutVersion = document.getElementById('about-version');
  if (aboutVersion) {
    var standalone = (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) || navigator.standalone;
    var mode = document.getElementById('about-mode');   // the page's own words, in the reader's language
    mode.textContent = standalone ? mode.dataset.installed : mode.dataset.browser;
    fetch(base + '/healthz', {cache: 'no-store'}).then(function (r) { return r.json(); }).then(function (j) {
      if (j && j.version) aboutVersion.textContent = j.version;
    }).catch(function () {});
  }

  // --- sending: the form's own post, by fetch, and the answer's <main> in place of this one
  var busy = false;
  var swap = function (html) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var fresh = doc.querySelector('main'), old = document.querySelector('main');
    if (!fresh || !old) return;
    var msg = fresh.querySelector(':scope > .msg');
    if (msg) msg.remove();
    var y = window.scrollY;
    old.replaceWith(document.adoptNode(fresh));
    init(fresh);
    // The kit board reads its page when it sets itself up: a <main> swapped in here is a new board for it
    // (hmkit ui/board.js, `rb:setup`), or it would go on drawing the old rows.
    document.dispatchEvent(new Event('rb:setup'));
    window.scrollTo(0, y);
    if (msg) tell(msg.textContent);
  };
  var send = function (url, fields) {
    if (busy) return Promise.resolve();
    busy = true;
    var to = /^https?:|^\//.test(url) ? url : base + '/' + url;
    var body = new URLSearchParams(fields instanceof FormData ? fields : Object.entries(fields));
    var go = function () {
      return fetch(to, {method: 'POST', body: body, credentials: 'same-origin',
        headers: {'Content-Type': 'application/x-www-form-urlencoded'}});
    };
    return go().then(function (r) {
      var bar = document.querySelector('hm-bar');
      if (r.status === 401 && bar && bar.refresh) return bar.refresh().then(function (ok) { return ok ? go() : r; });
      return r;
    }).then(function (r) {
      if (r.status === 401) { location.reload(); return null; }
      if (!r.ok) { tell(w('js.not_done_status', {status: r.status})); return null; }
      return r.text();
    }).then(function (html) {
      if (html) {
        swap(html);
        history.replaceState(null, '', base + '/ops');
      }
    }).catch(function () { tell(w('js.not_done_silent')); }).finally(function () { busy = false; });
  };
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (e.defaultPrevented || f.method !== 'post' || f.enctype === 'multipart/form-data' || !f.closest('.ops')) return;
    e.preventDefault();
    var data = new FormData(f, e.submitter || undefined);
    var to = e.submitter && e.submitter.hasAttribute('formaction') ? e.submitter.formAction : f.action;
    var d = f.querySelector('dialog[open]');
    if (d) d.close();
    send(to, data);
  });

  // --- small dialogs and the menu
  var ask = function (text, value, verb, danger, done) {
    var d = document.createElement('dialog'), f = document.createElement('form'), p = document.createElement('p');
    d.className = 'confirm'; p.textContent = text; f.method = 'dialog'; f.appendChild(p);
    var input = null;
    if (value !== null) {
      input = document.createElement('input');
      input.value = value; input.required = true; input.setAttribute('aria-label', text);
      f.appendChild(input);
    }
    var row = document.createElement('div'), no = document.createElement('button'), yes = document.createElement('button');
    row.className = 'row'; no.type = 'button'; no.className = 'btn'; no.textContent = w('js.cancel');
    yes.className = 'btn ' + (danger ? 'btn-danger' : 'btn-primary'); yes.textContent = verb;
    row.append(no, yes); f.appendChild(row); d.appendChild(f); document.body.appendChild(d);
    no.addEventListener('click', function () { d.close(); });
    d.addEventListener('close', function () { d.remove(); });
    f.addEventListener('submit', function () { done(input ? input.value.trim() : ''); });
    d.showModal();
    if (input) { input.focus(); input.select(); } else yes.focus();
  };
  var menu = null;
  var shut = function () { if (menu) { menu.remove(); menu = null; } };
  var show = function (x, y, items, focus) {
    shut();
    if (!items.length) return;
    menu = document.createElement('div');
    menu.className = 'ctxmenu'; menu.setAttribute('role', 'menu');
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.type = 'button'; b.setAttribute('role', 'menuitem'); b.textContent = it[0];
      if (it[2]) b.className = 'danger';
      if (it[3]) b.disabled = true;   // a step that is already done, shown so the menu reads the same each time
      b.addEventListener('pointerdown', function (e) { e.preventDefault(); });   // keeps a field's focus
      b.addEventListener('click', function () { shut(); it[1](); });
      menu.appendChild(b);
    });
    document.body.appendChild(menu);
    var mw = menu.offsetWidth, mh = menu.offsetHeight;   // not w, which is the words helper above
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - mw - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - mh - 8)) + 'px';
    if (focus !== false) (menu.querySelector('button:not(:disabled)') || menu).focus();
  };
  document.addEventListener('pointerdown', function (e) { if (menu && !e.target.closest('.ctxmenu')) shut(); }, true);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { shut(); closeSheet(); }
  });
  // The wheel closes the menu, a scroll does not: the page scrolls by itself when a drag ends at its
  // bottom (the dragged row's offset goes, the page gets shorter), and that closed the merge menu.
  window.addEventListener('wheel', function () { if (menu && !menu.dataset.keep) shut(); }, {passive: true});

  // --- the folder's menu and details
  var CLIP = 'hm-clip';
  var nameOf = function (n) { return n.dataset.name || (n.querySelector('.t') || {}).textContent || w('js.this_folder'); };
  var folderItems = function (n) {
    var path = n.dataset.path, fn = nameOf(n), c = L(CLIP), out = [];
    out.push([w('js.new_folder'), function () {
      ask(w('js.new_folder_in', {name: fn}), '', w('js.make_it'), false, function (v) { if (v) send('files/act', {do: 'new', into: path, name: v, back: ''}); });
    }]);
    out.push([w('js.rename'), function () {
      ask(w('js.rename_named', {name: fn}), fn, w('js.rename'), false, function (v) { if (v && v !== fn) send('files/rename', {path: path, name: v}); });
    }]);
    out.push([w('js.cut'), function () { L(CLIP, {op: 'cut', kind: 'folder', src: path, label: fn}); tell(w('js.cut_done', {name: fn})); }]);
    out.push([w('js.copy'), function () { L(CLIP, {op: 'copy', kind: 'folder', src: path, label: fn}); tell(w('js.copy_done', {name: fn})); }]);
    if (c && c.kind === 'folder') out.push([w('js.paste', {label: c.label}), function () {
      send('files/act', {do: 'paste', op: c.op, kind: c.kind, src: c.src, into: path, back: ''});
      if (c.op === 'cut') L(CLIP, null);
    }]);
    out.push([w('js.details'), function () { openSheet(path); }]);
    out.push([w('js.remove'), function () {
      ask(w('js.remove_ask', {name: fn}), null, w('js.remove'), true,
        function () { send('files/act', {do: 'delete', kind: 'folder', src: path, back: ''}); });
    }, true]);
    return out;
  };
  var sheet = function () { return document.getElementById('sheet'); };
  var closeSheet = function () { var s = sheet(); if (s && !s.hidden) { s.hidden = true; s.textContent = ''; } };
  var openSheet = function (path) {
    fetch(base + '/ops/details?path=' + encodeURIComponent(path), {credentials: 'same-origin'}).then(function (r) {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    }).then(function (d) {
      var s = sheet();
      if (!s) return;
      s.textContent = '';
      var head = document.createElement('div'), h = document.createElement('h2'), x = document.createElement('button');
      head.className = 'head'; h.textContent = d.name; x.type = 'button'; x.className = 'btn'; x.textContent = w('js.close');
      x.addEventListener('click', closeSheet);
      head.append(h, x);
      var dl = document.createElement('dl');
      dl.className = 'attrs';
      [[w('js.created'), d.created], [w('js.modified'), d.modified], [w('js.subfolders'), d.folders], [w('js.files'), d.files]].forEach(function (p) {
        var dt = document.createElement('dt'), dd = document.createElement('dd');
        dt.textContent = p[0]; dd.textContent = String(p[1]);
        dl.append(dt, dd);
      });
      var lab = document.createElement('label'), t = document.createElement('textarea'), save = document.createElement('button');
      lab.textContent = w('js.description'); lab.htmlFor = 'sheet-text';
      t.id = 'sheet-text'; t.value = d.description;
      // A description the model proposed files nothing until a person accepts it, as written or changed.
      var proposed = d.state === 'proposed';
      save.type = 'button'; save.className = 'btn btn-primary'; save.textContent = proposed ? w('js.accept') : w('js.save');
      save.disabled = !proposed || !d.description;
      t.addEventListener('input', function () { save.disabled = !t.value.trim() || (t.value === d.description && !proposed); });
      save.addEventListener('click', function () { send('files/describe', {path: d.path, text: t.value}).then(closeSheet); });
      s.append(head, dl, lab, t, save);
      s.hidden = false;
      x.focus();
    }).catch(function () { tell(w('js.no_details')); });
  };

  // --- the board (rows, folds and folder drags; the links are the kit's)
  var board = null;
  var column = function (el) { return el.closest('.rb-col'); };
  // The kit draws on resize and on a fold's toggle; a fold here is a button, so it asks the same way.
  var redraw = function () { window.dispatchEvent(new Event('resize')); };
  var nodeAt = function (x, y) {
    var el = document.elementFromPoint(x, y);
    return el && el.closest ? el.closest('[data-board] .rb-node') : null;
  };
  // The kit's drag path, while a link is being drawn.
  var linking = function () { return !!(board && board.querySelector('.rb-wires path.drag')); };

  // Near the top or bottom edge a drag scrolls the page, so a long board is crossed in one drag.
  var edgeTimer = 0, edgeY = -1;
  var edgeScroll = function (y) {
    edgeY = y;
    if (edgeTimer) return;
    edgeTimer = setInterval(function () {
      var h = window.innerHeight, step = edgeY < 60 ? -14 : edgeY > h - 60 ? 14 : 0;
      if (!step || (!linking() && !drag)) { clearInterval(edgeTimer); edgeTimer = 0; return; }
      window.scrollBy(0, step);
    }, 30);
  };
  // Folders reorder like a phone's home screen: dragged, the others make room; held over one, it merges.
  var drag = null, HOLD = 600;
  // A folder or a kind (2.03.0): only folders merge, so a kind is never a merge target or source.
  var draggable = function (n) { return n && n.querySelector(':scope > .grip') && (n.dataset.path || n.dataset.kind); };
  var mergeable = function (n) { return !!(n && n.dataset.path); };
  var dragStart = function (n, x, y) {
    var li = n.closest('.grp');
    drag = {node: n, li: li, list: li.parentElement, x: x, y: y + window.scrollY, at: null, index: -1, merge: null, timer: 0, moved: false};
    drag.sibs = Array.prototype.filter.call(drag.list.children, function (c) { return c.classList.contains('grp'); });
    drag.from = drag.sibs.indexOf(li);
    drag.h = li.getBoundingClientRect().height + 4;
    // The siblings' middles as they are now: measured while they slide aside, they lag behind.
    drag.rows = drag.sibs.map(function (s) {
      var r = s.querySelector(':scope > .node').getBoundingClientRect();
      return {top: r.top + window.scrollY, h: r.height, mid: s.getBoundingClientRect().top + s.getBoundingClientRect().height / 2 + window.scrollY};
    });
    drag.shift = drag.sibs.map(function () { return 0; });
    drag.to = drag.from;
    li.classList.add('dragging');
    n.classList.add('lifted');
  };
  var dragMove = function (x, y) {
    if (!drag) return;
    drag.moved = true;
    edgeScroll(y);
    drag.li.style.transform = 'translateY(' + (y + window.scrollY - drag.y) + 'px)';
    // Where it would land among its siblings, by their middles.
    // Over the middle of a sibling's row (where it is shown now) the rows stay: that is the merge
    // target if held. Elsewhere it lands by the siblings' middles and they slide aside.
    var py = y + window.scrollY, over = -1;
    drag.sibs.forEach(function (s, i) {
      var r = drag.rows[i], top = r.top + drag.shift[i];
      if (s !== drag.li && py > top + r.h * .25 && py < top + r.h * .75) over = i;
    });
    var to = drag.to;
    if (over < 0) {
      to = 0;
      drag.sibs.forEach(function (s, i) { if (s !== drag.li && py > drag.rows[i].mid) to = i < drag.from ? i + 1 : i; });
    }
    drag.to = drag.index = to;
    drag.sibs.forEach(function (s, i) {
      if (s === drag.li) return;
      var shift = (drag.from < i && i <= to) ? -drag.h : (to <= i && i < drag.from) ? drag.h : 0;
      drag.shift[i] = shift;
      s.classList.add('moving');
      s.style.transform = shift ? 'translateY(' + shift + 'px)' : '';
    });
    // Held over another folder: merge. A sibling by where it is shown, any other of the column by the pointer.
    var t = over >= 0 ? drag.sibs[over].querySelector(':scope > .node') : nodeAt(x, y);
    t = t && t !== drag.node && mergeable(t) && mergeable(drag.node) && column(t) === column(drag.node) && !drag.li.contains(t) ? t : null;
    if (t !== drag.at) {
      clearTimeout(drag.timer);
      if (drag.merge) drag.merge.classList.remove('merge');
      drag.merge = null;
      drag.at = t;
      if (t) drag.timer = setTimeout(function () { if (drag && drag.at === t) { drag.merge = t; t.classList.add('merge'); } }, HOLD);
    }
  };
  var dragEnd = function (x, y) {
    if (!drag) return;
    var d = drag;
    drag = null;
    clearTimeout(d.timer);
    d.sibs.forEach(function (s) { s.style.transform = ''; s.classList.remove('moving'); });
    d.li.style.transform = '';
    d.li.classList.remove('dragging');
    d.node.classList.remove('lifted');
    if (d.merge) {
      var into = d.merge;
      into.classList.remove('merge');
      var src = d.node.dataset.path, dst = into.dataset.path, sn = nameOf(d.node), dn = nameOf(into);
      show(x, y, [
        [w('js.merge_into', {name: dn}), function () {
          ask(w('js.merge_ask', {src: sn, dst: dn}), dn, w('js.merge'), false, function (v) {
            send('files/merge', {path: src, into: dst, name: v});
          });
        }],
        [w('js.make_sub', {name: dn}), function () {
          send('files/act', {do: 'paste', op: 'cut', kind: 'folder', src: src, into: dst, back: ''});
        }],
        [w('js.cancel'), function () {}]
      ]);
      return;
    }
    if (d.index >= 0 && d.index !== d.from) {
      var ref = d.sibs[d.index];
      d.list.insertBefore(d.li, d.index > d.from ? ref.nextSibling : ref);
    }
    redraw();
  };

  // One pointer handler for the board: a row's grip or body drags it (mouse at once, touch after a long
  // press that lifts it), a long press left still opens the menu. The dot is the kit's: it is skipped here.
  // Nothing in this file listens for a click on the board to link: the kit's second tap is taken on
  // pointerup because WebKit sends no click after a prevented pointerdown (HMC#516), and a click handler
  // of ours that stopped or re-ran it would undo that.
  var press = null, eat = 0, LONG = 450;
  var skip = function (t) { return t.closest('input, select, textarea, button, a, .labels, .rb-knob'); };
  document.addEventListener('pointerdown', function (e) {
    if (!board || !board.contains(e.target) || e.button > 0) return;
    var n = e.target.closest('.node');
    if (!n || skip(e.target) || e.pointerType === 'touch') return;   // touch: below, by touch events
    if (draggable(n)) press = {node: n, x: e.clientX, y: e.clientY, mouse: true};
  });
  // A finger: a long press lifts the row (iOS cancels pointer events at about that moment, to offer its
  // own long-press gestures, so this listens to touch events, which go on to the end).
  document.addEventListener('touchstart', function (e) {
    if (!board || !board.contains(e.target) || e.touches.length > 1 || linking()) return;
    var n = e.target.closest('.node'), t = e.touches[0];
    if (!n || skip(e.target)) return;
    press = {node: n, x: t.clientX, y: t.clientY, timer: setTimeout(function () {
      if (!press) return;
      press.lifted = true;
      if (draggable(n)) dragStart(n, press.x, press.y);
      if (navigator.vibrate) navigator.vibrate(10);
    }, LONG)};
  }, {passive: true});
  document.addEventListener('pointermove', function (e) {
    if (!press) { if (linking()) edgeScroll(e.clientY); return; }
    var far = Math.abs(e.clientX - press.x) + Math.abs(e.clientY - press.y) > 6;
    if (press.mouse) {
      if (!drag && far) dragStart(press.node, press.x, press.y);
      if (drag) dragMove(e.clientX, e.clientY);
    }
  });
  // Touch moves come as touch events: once lifted, the page must not scroll under the finger.
  document.addEventListener('touchmove', function (e) {
    if (!press || press.mouse) return;
    var t = e.touches[0], far = Math.abs(t.clientX - press.x) + Math.abs(t.clientY - press.y) > 8;
    if (!press.lifted) { if (far) { clearTimeout(press.timer); press = null; } return; }   // a scroll
    e.preventDefault();
    if (drag && (far || drag.moved)) dragMove(t.clientX, t.clientY);
  }, {passive: false});
  var release = function (e) {
    if (!press) return;
    var p = press;
    press = null;
    clearTimeout(p.timer);
    if (p.mouse) { if (drag) { eat = Date.now(); dragEnd(e.clientX, e.clientY); } return; }
    if (!p.lifted) return;
    eat = Date.now();   // iOS sends no click after a long press; Android does, and it must open nothing
    if (drag && drag.moved) { dragEnd(e.clientX, e.clientY); return; }
    if (drag) dragEnd(e.clientX, e.clientY);
    menuFor(p.node, p.x, p.y);
  };
  document.addEventListener('pointerup', function (e) { if (press && press.mouse) release(e); });
  var lift = function (e) {
    if (!press || press.mouse) return;
    var t = e.changedTouches[0];
    release({clientX: t ? t.clientX : press.x, clientY: t ? t.clientY : press.y});
  };
  document.addEventListener('touchend', lift);
  document.addEventListener('touchcancel', lift);
  document.addEventListener('click', function (e) {
    if (Date.now() - eat < 500 && board && board.contains(e.target)) { e.preventDefault(); e.stopPropagation(); }
    eat = 0;
  }, true);
  var menuFor = function (n, x, y) {
    if (n.dataset.path) show(x, y, folderItems(n));
  };
  document.addEventListener('contextmenu', function (e) {
    if (!board || !board.contains(e.target)) return;
    if (press && !press.mouse) { e.preventDefault(); return; }   // a finger's long press opens it itself
    var lab = e.target.closest('.lab');
    if (lab && !lab.closest('[data-fixed]')) { e.preventDefault(); show(e.clientX, e.clientY, labelItems(lab)); return; }
    var n = e.target.closest('.node');
    if (!n || !n.dataset.path || e.target.closest('input, select, textarea')) return;
    e.preventDefault();
    menuFor(n, e.clientX, e.clientY);
  });
  // --- the label editor: the sub-folder path as blocks
  var FIELDS = ['sender', 'person', 'year'], LCLIP = 'hm-labclip';
  var chipOf = function (v) {
    var m = /^\{([a-z]+)\}$/.exec(v), s = document.createElement('span');
    var field = m && FIELDS.indexOf(m[1]) >= 0;
    s.className = 'lab ' + (field ? 'f-' + m[1] : 'txt');
    s.dataset.v = v; s.textContent = field ? m[1] : v;
    return s;
  };
  var asValue = function (text) {
    var t = text.trim().replace(/\//g, ' ').trim(), bare = t.replace(/^\{|\}$/g, '').toLowerCase();
    return FIELDS.indexOf(bare) >= 0 ? '{' + bare + '}' : t;
  };
  var saveLabels = function (box) {
    var now = Array.prototype.map.call(box.querySelectorAll('.lab'), function (c) { return c.dataset.v; }).join('/');
    if (now === box.dataset.sub) return;
    send('ops/template', {area: box.dataset.area, old: box.dataset.sub, new: now});
  };
  var known = function () {
    var out = FIELDS.map(function (f) { return '{' + f + '}'; });
    document.querySelectorAll('.lab.txt').forEach(function (c) { if (out.indexOf(c.dataset.v) < 0) out.push(c.dataset.v); });
    return out;
  };
  var labelItems = function (lab) {
    var box = lab.closest('.labels'), c = L(LCLIP), out = [];
    out.push([w('js.rename'), function () {
      ask(w('js.rename_label'), lab.dataset.v, w('js.rename'), false, function (v) {
        if (v) { lab.replaceWith(chipOf(asValue(v))); saveLabels(box); }
      });
    }]);
    out.push([w('js.cut'), function () { L(LCLIP, lab.dataset.v); lab.remove(); saveLabels(box); }]);
    out.push([w('js.copy'), function () { L(LCLIP, lab.dataset.v); tell(w('js.label_copied')); }]);
    if (c) out.push([w('js.paste', {label: c}), function () { lab.after(chipOf(c)); saveLabels(box); }]);
    out.push([w('js.remove'), function () { lab.remove(); saveLabels(box); }, true]);
    return out;
  };
  var labs = function (root) {
    root.querySelectorAll('.labels:not([data-fixed])').forEach(function (box) {
      var input = box.querySelector('.labin');
      var add = function (v) {
        v = asValue(v);
        if (!v) return;
        box.insertBefore(chipOf(v), input);
        input.value = '';
        shut();
        saveLabels(box);
      };
      var suggest = function () {
        var q = input.value.trim().replace(/^\{/, '').toLowerCase();
        if (!q) { shut(); return; }
        var hits = known().filter(function (v) { return v.replace(/^\{/, '').toLowerCase().indexOf(q) === 0; }).slice(0, 6);
        var r = input.getBoundingClientRect();
        show(r.left, r.bottom + 4, hits.map(function (v) { return [v, function () { add(v); }]; }), false);
        if (menu) menu.dataset.keep = '1';
      };
      if (input) {
        input.addEventListener('input', suggest);
        input.addEventListener('keydown', function (e) {
          if (e.key === 'Enter' || e.key === '/' || e.key === 'Tab' && input.value.trim()) {
            e.preventDefault();
            // Enter takes the first proposal (a known label); "/" and leaving the field take the text as typed.
            var first = e.key === 'Enter' && menu && menu.dataset.keep && menu.querySelector('button');
            add(first ? first.textContent : input.value);
          } else if (e.key === 'Backspace' && !input.value) {
            var last = input.previousElementSibling;
            if (last && last.classList.contains('lab')) { last.remove(); saveLabels(box); }
          }
        });
        input.addEventListener('blur', function () { setTimeout(function () { if (input.value.trim()) add(input.value); }, 150); });
      }
      // A block dragged sideways changes places; a click renames it; a long press opens its menu.
      box.addEventListener('pointerdown', function (e) {
        var lab = e.target.closest('.lab');
        if (!lab || e.button > 0) return;
        e.preventDefault();
        e.stopPropagation();
        var st = {x: e.clientX, y: e.clientY, moved: false, at: Date.now(), id: e.pointerId};
        // Listened on the document, not by pointer capture on the block (2.03.0): moving the captured
        // block with insertBefore takes it out of the document for a moment, which releases the
        // capture, and Chromium dropped it even before the first move; the swap never happened
        // ("labels shall be draggable too so I could swap person and kita").
        var move = function (m) {
          if (m.pointerId !== st.id) return;
          if (!st.moved && Math.abs(m.clientX - st.x) + Math.abs(m.clientY - st.y) < 6) return;
          st.moved = true;
          lab.classList.add('lifted');
          var over = Array.prototype.find.call(box.querySelectorAll('.lab'), function (c) {
            var r = c.getBoundingClientRect();
            return c !== lab && m.clientX > r.left && m.clientX < r.right && m.clientY > r.top - 6 && m.clientY < r.bottom + 6;
          });
          if (over) {
            var r = over.getBoundingClientRect();
            box.insertBefore(lab, m.clientX > r.left + r.width / 2 ? over.nextSibling : over);
          }
        };
        var up = function (u) {
          if (u.pointerId !== st.id) return;
          document.removeEventListener('pointermove', move);
          document.removeEventListener('pointerup', up);
          document.removeEventListener('pointercancel', up);
          lab.classList.remove('lifted');
          if (st.moved) { saveLabels(box); return; }
          if (u.type === 'pointercancel') return;
          if (Date.now() - st.at > LONG) { eat = Date.now(); show(u.clientX, u.clientY, labelItems(lab)); }
          else labelItems(lab)[0][1]();
        };
        document.addEventListener('pointermove', move);
        document.addEventListener('pointerup', up);
        document.addEventListener('pointercancel', up);
      });
    });
  };

  // --- setting a page up, at load and after every swap
  var FOLDS = 'hm-folds', PAIR = 'hm-pair';
  var init = function (root) {
    var mn = root.nodeType === 9 ? root.querySelector('main') : root;
    if (mn) mn.dataset.up = '1';   // bound: the observer below binds only a <main> the kit swapped in
    board = root.querySelector('[data-board]');
    if (!board) return;
    var open = S(FOLDS) || [];
    board.querySelectorAll('.grp').forEach(function (g) {
      var n = g.querySelector(':scope > .node'), f = n && n.querySelector('.fold');
      if (!f) return;
      if (open.indexOf(n.dataset.node) >= 0) { g.classList.add('open'); f.setAttribute('aria-expanded', 'true'); }
      f.addEventListener('click', function () {
        var on = g.classList.toggle('open');
        f.setAttribute('aria-expanded', on ? 'true' : 'false');
        var now = S(FOLDS) || [], i = now.indexOf(n.dataset.node);
        if (on && i < 0) now.push(n.dataset.node);
        if (!on && i >= 0) now.splice(i, 1);
        S(FOLDS, now);
        redraw();
      });
    });
    var na = root.querySelector('.newarea');
    if (na) na.addEventListener('click', function () {
      ask(w('js.new_folder_layout'), '', w('js.make_it'), false, function (v) { if (v) send('files/act', {do: 'new', into: na.dataset.into, name: v, back: ''}); });
    });
    labs(root);
    redraw();
  };
  init(document);
  // The kit's link swaps <main> by itself (hmkit ui/board.js): this page's own bindings follow it, and its
  // message, which the kit leaves at the top of the page, floats as after any other change.
  new MutationObserver(function () {
    var m = document.querySelector('main');
    if (!m || m.dataset.up) return;
    var msg = m.querySelector(':scope > .msg');
    if (msg) { tell(msg.textContent); msg.remove(); }
    init(m);
  }).observe(document.body, {childList: true});
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(redraw);
  // While the model is asked for a layout or a finish runs, the banner is re-read every 5 s from the
  // board itself, so its bar and phase move without a reload; it stops once that is done or failed.
  var watch = function () {
    var b = document.querySelector('#migration-banner[data-state="asking"], #migration-banner[data-state="finishing"]');
    if (!b) return;
    setTimeout(function () {
      fetch(location.href, {credentials: 'same-origin'}).then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) {
          var n = html && new DOMParser().parseFromString(html, 'text/html').getElementById('migration-banner');
          if (n) b.replaceWith(document.importNode(n, true));
          else if (html) b.remove();   // a finished migration has no banner
          watch();
        }).catch(watch);
    }, 5000);
  };
  watch();
})();
