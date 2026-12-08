/* Learning page: browse every candidate setup in history, see the model drawn, optionally hide what came next. */
(() => {
  const L = LightweightCharts;
  const $ = (id) => document.getElementById(id);
  const mainEl = $('main'), subEl = $('sub'), canvas = $('overlay');
  const ctx = canvas.getContext('2d');
  const COL = { up: '#26a69a', dn: '#ef5350', acc: '#f0b90b', mut: '#7d8896' };
  const loc = (t) => new Date(t * 1000);
  const fmt = (x, d = 2) => Number(x).toLocaleString('pl-PL', { minimumFractionDigits: d, maximumFractionDigits: d });
  const when = (t) => loc(t).toLocaleString('pl-PL', { dateStyle: 'short', timeStyle: 'short' });

  const base = {
    layout: { background: { color: '#0e1116' }, textColor: '#d5dbe3' },
    grid: { vertLines: { color: '#1a212b' }, horzLines: { color: '#1a212b' } },
    crosshair: { mode: 0 }, autoSize: true,
    rightPriceScale: { minimumWidth: 84, borderColor: '#232b36' },
    timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 10, borderColor: '#232b36' },
    localization: { timeFormatter: (t) => when(t) },
  };
  const chart = L.createChart(mainEl, { ...base, leftPriceScale: { visible: true, minimumWidth: 84, borderVisible: false, ticksVisible: false } });
  const sub = L.createChart(subEl, { ...base, leftPriceScale: { visible: true, minimumWidth: 84, borderColor: '#232b36' } });
  const candleS = chart.addCandlestickSeries({ upColor: COL.up, downColor: COL.dn, borderVisible: false, wickUpColor: COL.up, wickDownColor: COL.dn });
  const deltaS = sub.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
  const cvdS = sub.addLineSeries({ priceScaleId: 'left', color: COL.acc, lineWidth: 2, priceLineVisible: false });
  let syncing = false;
  const link = (a, b) => a.timeScale().subscribeVisibleLogicalRangeChange((r) => {
    if (syncing || !r) return; syncing = true; b.timeScale().setVisibleLogicalRange(r); syncing = false;
  });
  link(chart, sub); link(sub, chart);

  // ------------------------------------------------------------ state
  const FILTERS = [
    ['swept_swing', 'grab swingu'], ['at_swing', 'tap swingu'], ['swept_pd', 'PDH/PDL'], ['in_fvg', 'w FVG'],
    ['swept_htf', 'grab HTF'], ['swept_asia', 'grab Azji'], ['in_ob', 'w OB'], ['sweep', 'sweep (IFVG)'],
    ['v_shape', 'V-shape'], ['disp', 'displacement'], ['delta', 'delta'], ['cvd_div', 'CVD div'], ['absorption', 'absorpcja'],
  ];
  const state = { full: [], pos: new Map(), shown: 0, zones: [], all: [], filtered: [], sel: -1, revealed: true };

  function buildFilters() {
    const box = $('filters');
    const kinds = [['k_cisd', 'CISD', true], ['k_ifvg', 'IFVG', true], ['d_long', 'long', true], ['d_short', 'short', true]];
    box.innerHTML = kinds.map(([id, l, on]) => `<label class="f"><input type="checkbox" id="${id}" ${on ? 'checked' : ''}> ${l}</label>`).join('') +
      '<div style="flex-basis:100%"></div><span class="mut">wymagaj:</span>' +
      FILTERS.map(([k, l]) => `<label class="f"><input type="checkbox" data-flag="${k}"> ${l}</label>`).join('') +
      '<div style="flex-basis:100%"></div><label class="f">ocena <select id="grade"><option value="A" selected>tylko A</option><option value="AB">A + B</option><option value="all">wszystkie</option></select></label> <label class="f">min RR <select id="minrr"><option value="0">0</option><option value="1">1</option><option value="1.5" selected>1.5</option><option value="2">2</option></select></label> <label class="f">tylko wygrane/przegrane <select id="res"><option value="">wszystkie</option><option value="win">wygrane</option><option value="loss">przegrane</option></select></label>';
    box.addEventListener('change', applyFilters);
  }


  // Grade: A = POI/sweep + (CISD: V-shape + displacement) + HTF bias agrees on structure AND EMA; B = same without the bias; C = rest.
  const biasOk = (s, k) => s.flags && s.flags[k] === s.direction;
  function grade(s) {
    const f = s.flags || {};
    const core = s.kind === 'cisd' ? (f.n_liq >= 1 && f.v_shape && f.disp) : !!f.sweep;
    if (!core) return 'C';
    return biasOk(s, 'b_struct') && biasOk(s, 'b_ema') ? 'A' : 'B';
  }
  const biasChips = (s) => [['b_struct', 'HTF struktura'], ['b_ema', 'HTF EMA']].map(([k, l]) =>
    `<span class="chip ${biasOk(s, k) ? '' : 'bad'}">${biasOk(s, k) ? '✓' : '✗'} ${l}</span>`).join('');

  function applyFilters() {
    const need = [...document.querySelectorAll('[data-flag]:checked')].map((e) => e.dataset.flag);
    const ok = { cisd: $('k_cisd').checked, ifvg: $('k_ifvg').checked, long: $('d_long').checked, short: $('d_short').checked };
    const res = $('res').value, gr = $('grade').value, mrr = Number($('minrr').value);
    const rrOf = (s) => { const r = Math.abs(s.entry - s.stop); return r ? Math.abs(s.target - s.entry) / r : 0; };
    state.filtered = state.all.filter((s) => ok[s.kind] && ok[s.direction] && need.every((k) => s.flags && s.flags[k]) &&
      (rrOf(s) >= mrr) && (gr === 'all' || (gr === 'A' ? grade(s) === 'A' : grade(s) !== 'C')) &&
      (!res || (s.outcome && (res === 'win' ? s.outcome.r > 0 : s.outcome.r <= 0))));
    state.sel = -1;
    renderList(); setMarkers(); renderDetail();
  }

  // ------------------------------------------------------------ data
  const posOf = (t) => (state.pos.has(t) ? state.pos.get(t) : 0);
  function setData() {
    const sh = state.full.slice(0, state.shown);
    candleS.setData(sh.map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close })));
    deltaS.setData(sh.map((c) => ({ time: c.time, value: c.delta, color: c.delta >= 0 ? COL.up : COL.dn })));
    cvdS.setData(sh.map((c) => ({ time: c.time, value: c.cvd })));
  }
  function setMarkers() {
    const lastT = state.shown ? state.full[state.shown - 1].time : 0;
    candleS.setMarkers(state.filtered.filter((s) => s.t <= lastT).sort((a, b) => a.t - b.t).map((s) => ({
      time: s.t, position: s.direction === 'long' ? 'belowBar' : 'aboveBar',
      color: s === state.filtered[state.sel] ? COL.acc : (s.direction === 'long' ? COL.up : COL.dn),
      shape: s.direction === 'long' ? 'arrowUp' : 'arrowDown', text: s.kind === 'cisd' ? 'C' : 'I',
    })));
  }
  function msg(t) { const m = $('msg'); m.textContent = t || ''; m.style.display = t ? 'block' : 'none'; }

  async function load() {
    $('go').disabled = true; msg('Ładuję dane i liczę setupy…'); $('status').textContent = '';
    try {
      const q = new URLSearchParams({ symbol: $('sym').value.trim(), tf: $('tf').value, start: $('d0').value, end: $('d1').value });
      const r = await fetch('/api/replay?' + q);
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      const d = await r.json();
      state.full = d.candles; state.shown = d.candles.length; state.zones = d.zones; state.all = d.signals;
      state.pos = new Map(d.candles.map((c, i) => [c.time, i]));
      setData();
      chart.timeScale().fitContent();
      $('status').textContent = `${d.config.symbol} ${d.config.timeframe}: ${d.candles.length} świec, ${d.signals.length} kandydatów (czas lokalny przeglądarki)`;
      applyFilters(); msg('');
    } catch (e) { msg('Błąd: ' + e.message); }
    $('go').disabled = false;
  }

  // ------------------------------------------------------------ list / detail
  const chips = (s) => `<span class="chip grade${grade(s)}">${grade(s)}</span>` + biasChips(s) + FILTERS.filter(([k]) => s.flags && s.flags[k]).map(([, l]) => `<span class="chip">${l}</span>`).join('');
  function renderList() {
    $('count').textContent = state.filtered.length;
    const box = $('list');
    if (!state.filtered.length) { box.innerHTML = '<div class="empty">Brak setupów dla tych filtrów.</div>'; return; }
    box.innerHTML = state.filtered.slice(0, 400).map((s, i) => `<div class="sig ${i === state.sel ? 'sel' : ''}" data-i="${i}">
      <div class="h"><span class="${s.direction}">${s.direction === 'long' ? '▲' : '▼'} ${s.kind === 'cisd' ? 'CISD' : 'IFVG'}</span><span class="mut">${when(s.t)}</span></div>
      <div>${chips(s)}</div></div>`).join('');
    box.querySelectorAll('.sig').forEach((el) => el.addEventListener('click', () => select(Number(el.dataset.i))));
  }
  function renderDetail() {
    const box = $('detail'), s = state.filtered[state.sel];
    if (!s) { box.innerHTML = '<div class="empty">Wybierz setup z listy (lub użyj ← →).</div>'; return; }
    const o = s.outcome, risk = Math.abs(s.entry - s.stop), rr = risk ? Math.abs(s.target - s.entry) / risk : 0;
    const res = !o ? '' : (state.revealed
      ? `<div>Wynik: <span class="${o.r > 0 ? 'win' : 'loss'}">${o.r > 0 ? '+' : ''}${o.r} R</span> <span class="mut">(${o.why === 'tp' ? 'cel' : o.why === 'sl' ? 'stop' : 'timeout'}, brutto)</span></div>`
      : '<div class="mut">Wynik ukryty (quiz). „+1 świeca” lub „pokaż wynik”.</div>');
    const what = s.kind === 'cisd'
      ? 'CISD: cena zebrała płynność (POI), potem V-shape i zamknięcie ciała poza otwarciem ostatniego ruchu (poziom CISD). Wejście na zamknięciu świecy sygnału.'
      : 'IFVG: strefa FVG została odwrócona zamknięciem ciała przez nią, a sygnał to retest odwróconej strefy w nowym kierunku.';
    box.innerHTML = `<div class="h" style="display:flex;justify-content:space-between;font-weight:600"><span class="${s.direction}">${s.direction === 'long' ? '▲ LONG' : '▼ SHORT'} ${s.kind.toUpperCase()}</span><span class="mut">${when(s.t)}</span></div>
      <div class="k"><div>wejście<b>${fmt(s.entry)}</b></div><div>SL<b>${fmt(s.stop)}</b></div><div>TP (${s.target_kind || '-'})<b>${fmt(s.target)}</b></div></div>
      <div class="mut">RR ${fmt(rr, 1)}${s.level ? ' · poziom CISD ' + fmt(s.level) : ''}</div>
      <div>${chips(s) || '<span class="mut">brak flag jakości</span>'}</div>${res}<p>${what}</p>`;
  }

  function select(i) {
    if (i < 0 || i >= state.filtered.length) return;
    state.sel = i;
    const s = state.filtered[i], p = posOf(s.t);
    state.revealed = !$('quiz').checked;
    state.shown = state.revealed ? state.full.length : p + 1;
    setData(); setMarkers(); renderList(); renderDetail();
    const el = document.querySelector(`.sig[data-i="${i}"]`); if (el) { const a = document.querySelector('aside'); a.scrollTop = Math.max(0, el.offsetTop - a.clientHeight / 2); }
    chart.timeScale().setVisibleLogicalRange({ from: p - 60, to: p + 40 });
  }
  function step() {
    if (state.sel < 0 || state.shown >= state.full.length) return;
    state.shown++; setData(); setMarkers();
    const s = state.filtered[state.sel];
    if (state.shown > (s.outcome ? posOf(s.outcome.t_exit) + 1 : 0)) state.revealed = true;
    renderDetail();
  }
  function reveal() { state.revealed = true; state.shown = state.full.length; setData(); setMarkers(); renderDetail(); }

  // ------------------------------------------------------------ overlay
  function resizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    canvas.width = mainEl.clientWidth * dpr; canvas.height = mainEl.clientHeight * dpr;
    canvas.style.width = mainEl.clientWidth + 'px'; canvas.style.height = mainEl.clientHeight + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  new ResizeObserver(resizeCanvas).observe(mainEl);

  function rect(x1, x2, yA, yB, fill, stroke, label, dash) {
    const x = Math.min(x1, x2), w = Math.abs(x2 - x1), y = Math.min(yA, yB), h = Math.max(Math.abs(yB - yA), 1);
    ctx.fillStyle = fill; ctx.fillRect(x, y, w, h);
    if (stroke) { ctx.strokeStyle = stroke; ctx.setLineDash(dash || []); ctx.strokeRect(x, y, w, h); ctx.setLineDash([]); }
    if (label && h > 9) { ctx.fillStyle = stroke || '#d5dbe3'; ctx.font = '10px system-ui'; ctx.fillText(label, x + 4, y + 10); }
  }

  function draw() {
    requestAnimationFrame(draw);
    const W = mainEl.clientWidth, H = mainEl.clientHeight;
    ctx.clearRect(0, 0, W, H);
    if (!state.full.length) return;
    const ts = chart.timeScale();
    let plotW = W, plotH = H, leftW = 0;
    try { leftW = chart.priceScale('left').width(); plotW = W - leftW - chart.priceScale('right').width(); plotH = H - ts.height(); } catch (e) { /* ignore */ }
    ctx.save(); ctx.translate(leftW, 0); ctx.beginPath(); ctx.rect(0, 0, plotW, plotH); ctx.clip();
    const X = (p) => ts.logicalToCoordinate(p), Y = (v) => candleS.priceToCoordinate(v);
    const lastShown = state.shown - 1;

    if ($('allfvg').checked) {
      const vis = ts.getVisibleLogicalRange();
      for (const z of state.zones) {
        const a = posOf(z.t_start), b = z.t_end ? posOf(z.t_end) + 1 : state.full.length + 5;
        if (vis && (b < vis.from || a > vis.to) || a > lastShown) continue;
        const x1 = X(a), x2 = X(Math.min(b, lastShown + 1)), yT = Y(z.top), yB = Y(z.bottom);
        if (x1 == null || x2 == null || yT == null || yB == null) continue;
        const bull = z.kind === 'bull';
        rect(x1, x2, yT, yB, bull ? 'rgba(38,166,154,.10)' : 'rgba(239,83,80,.10)', bull ? 'rgba(38,166,154,.35)' : 'rgba(239,83,80,.35)', z.state === 'fvg' ? 'FVG' : 'IFVG', [4, 3]);
      }
    }

    const s = state.filtered[state.sel];
    if (s) {
      const p = posOf(s.t), x0 = X(p);
      const pEnd = Math.min(s.outcome && state.revealed ? posOf(s.outcome.t_exit) : p + 24, state.full.length - 1);
      const xE = X(Math.max(pEnd, p + 3));
      const yE = Y(s.entry), yS = Y(s.stop), yT = Y(s.target);
      // the POI / FVG the setup interacted with
      if (s.zone_top && s.zone_bottom && s.zone_top !== s.zone_bottom) {
        const a = X(Math.max(0, posOf(s.t_start || s.t) - 3));
        rect(a, x0 + 8, Y(s.zone_top), Y(s.zone_bottom), 'rgba(240,185,11,.14)', 'rgba(240,185,11,.9)', s.kind === 'cisd' ? 'FVG / POI' : 'IFVG', [4, 3]);
      }
      // CISD level and the delivery run it comes from
      if (s.kind === 'cisd' && s.level) {
        const a = X(posOf(s.t_start || s.t)), yL = Y(s.level);
        if (a != null && yL != null) {
          ctx.strokeStyle = COL.acc; ctx.lineWidth = 1.5; ctx.setLineDash([6, 3]);
          ctx.beginPath(); ctx.moveTo(a, yL); ctx.lineTo(x0 + 10, yL); ctx.stroke(); ctx.setLineDash([]);
          ctx.fillStyle = COL.acc; ctx.font = '11px system-ui'; ctx.fillText('CISD', a + 2, yL - 4);
        }
      }
      if (x0 != null && xE != null && yE != null && yS != null && yT != null) {
        rect(x0, xE, yE, yS, 'rgba(239,83,80,.14)');
        rect(x0, xE, yE, yT, 'rgba(38,166,154,.14)');
        ctx.strokeStyle = 'rgba(213,219,227,.8)'; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(x0, yE); ctx.lineTo(xE, yE); ctx.stroke();
        ctx.fillStyle = '#d5dbe3'; ctx.font = '10px system-ui';
        ctx.fillText('wejście', x0 + 3, yE - 3);
        ctx.fillStyle = COL.dn; ctx.fillText('SL', x0 + 3, yS + (yS > yE ? 11 : -3));
        ctx.fillStyle = COL.up; ctx.fillText('TP', x0 + 3, yT + (yT > yE ? 11 : -3));
      }
    }
    ctx.restore();
  }
  requestAnimationFrame(draw);

  // ------------------------------------------------------------ wiring
  const iso = (d) => d.toISOString().slice(0, 10);
  const today = new Date(); $('d1').value = iso(new Date(today - 86400000)); $('d0').value = iso(new Date(today - 14 * 86400000));
  buildFilters();
  $('go').addEventListener('click', load);
  $('prev').addEventListener('click', () => select(state.sel <= 0 ? 0 : state.sel - 1));
  $('next').addEventListener('click', () => select(state.sel + 1));
  $('step').addEventListener('click', step);
  $('reveal').addEventListener('click', reveal);
  document.addEventListener('keydown', (e) => {
    if (/INPUT|SELECT/.test(e.target.tagName) && e.target.type !== 'checkbox') return;
    if (e.key === 'ArrowRight') { select(state.sel + 1); e.preventDefault(); }
    else if (e.key === 'ArrowLeft') { select(state.sel <= 0 ? 0 : state.sel - 1); e.preventDefault(); }
    else if (e.key === ' ') { step(); e.preventDefault(); }
  });
})();
