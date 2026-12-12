/* Learning page: replay radar signals without showing their future outcome until the learner reveals it. */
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
  const state = {
    full: [], pos: new Map(), shown: 0, zones: [], all: [], filtered: [], sel: -1, revealed: true, profile: '',
    meta: null, phase: 'plan', answered: new Map(), journal: null,
  };
  const isScalpInput = () => $('profile').value === 'scalp';
  const isScalp = () => state.profile === 'scalp';
  // Blind mode (needs quiz): you read the structure and decide BEFORE the radar's plan and the outcome are shown.
  const blindOn = () => $('quiz').checked && $('blind').checked;
  const keyOf = (s) => `${state.meta.symbol}|${state.meta.timeframe}|${state.profile}|${s.t}|${s.kind}`;
  const isAnswered = (s) => !!state.meta && state.answered.has(keyOf(s));
  const hideSetup = () => state.phase === 'call';
  const esc = (x) => String(x).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const STR = { up: ['▲', 'wzrostowa (HH+HL)'], down: ['▼', 'spadkowa (LH+LL)'], range: ['▬', 'range / niejednoznaczna'] };
  const outcomeOf = (s) => (isScalp() ? s.outcome?.net_r : s.outcome?.r);

  function buildFilters() {
    const box = $('filters');
    const kinds = [['k_cisd', 'CISD', true], ['k_ifvg', 'IFVG', true], ['d_long', 'long', true], ['d_short', 'short', true]];
    box.innerHTML = kinds.map(([id, l, on]) => `<label class="f"><input type="checkbox" id="${id}" ${on ? 'checked' : ''}> ${l}</label>`).join('') +
      '<div style="flex-basis:100%"></div><span class="mut">wymagaj:</span>' +
      FILTERS.map(([k, l]) => `<label class="f"><input type="checkbox" data-flag="${k}"> ${l}</label>`).join('') +
      '<div style="flex-basis:100%"></div><label class="f" id="gradeFilter">ocena <select id="grade"><option value="A" selected>tylko A</option><option value="AB">A + B</option><option value="all">wszystkie</option></select></label> <label class="f" id="rrFilter">min RR <select id="minrr"><option value="0">0</option><option value="1">1</option><option value="1.5" selected>1.5</option><option value="2">2</option></select></label> <label class="f" id="resultFilter">tylko wygrane/przegrane <select id="res"><option value="">wszystkie</option><option value="win">wygrane</option><option value="loss">przegrane</option></select></label>';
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
  const biasChips = (s) => [['b_struct', 'HTF struktura'], ['b_ema', 'HTF EMA']]
    .filter(([k]) => Object.prototype.hasOwnProperty.call(s.flags || {}, k))
    .map(([k, l]) => `<span class="chip ${biasOk(s, k) ? '' : 'bad'}">${biasOk(s, k) ? '✓' : '✗'} ${l}</span>`).join('');

  function applyFilters() {
    const need = [...document.querySelectorAll('[data-flag]:checked')].map((e) => e.dataset.flag);
    const blind = blindOn();  // the direction filter would reveal the answer
    const ok = { cisd: $('k_cisd').checked, ifvg: $('k_ifvg').checked, long: blind || $('d_long').checked, short: blind || $('d_short').checked };
    const res = $('quiz').checked ? '' : $('res').value;
    const gr = isScalp() ? 'all' : $('grade').value;
    const mrr = isScalp() ? 0 : Number($('minrr').value);
    const rrOf = (s) => { const r = Math.abs(s.entry - s.stop); return r ? Math.abs(s.target - s.entry) / r : 0; };
    state.filtered = state.all.filter((s) => ok[s.kind] && ok[s.direction] && need.every((k) => s.flags && s.flags[k]) &&
      (rrOf(s) >= mrr) && (gr === 'all' || (gr === 'A' ? grade(s) === 'A' : grade(s) !== 'C')) &&
      (!res || (() => {
        const outcomeR = isScalp() ? s.outcome?.net_r : s.outcome?.r;
        return outcomeR != null && (res === 'win' ? outcomeR > 0 : outcomeR <= 0);
      })()));
    state.sel = -1; state.phase = 'plan';
    renderList(); setMarkers(); renderDetail(); syncButtons();
  }

  function applyMode() {
    const scalp = isScalpInput();
    if (scalp) {
      $('sym').value = 'XAUUSDT';
      $('tf').value = '1m';
    }
    $('sym').disabled = scalp;
    $('tf').disabled = scalp;
    $('gradeFilter').style.display = scalp ? 'none' : '';
    $('rrFilter').style.display = scalp ? 'none' : '';
    $('resultFilter').style.display = $('quiz').checked ? 'none' : '';
    $('blindLbl').style.display = $('quiz').checked ? '' : 'none';
    $('d_long').disabled = $('d_short').disabled = blindOn();
    if (scalp) {
      $('grade').value = 'all';
      $('minrr').value = '0';
    }
    applyFilters();
  }

  function clearLesson() {
    state.full = []; state.pos = new Map(); state.shown = 0; state.zones = []; state.all = [];
    state.filtered = []; state.sel = -1; state.revealed = true; state.profile = ''; state.meta = null; state.phase = 'plan';
    setData(); renderList(); renderDetail();
    $('status').textContent = 'Załaduj dane dla wybranego trybu.';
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
    const cur = state.filtered[state.sel];
    candleS.setMarkers(state.filtered.filter((s) => s.t <= lastT && !(hideSetup() && cur && s.t === cur.t))
      .sort((a, b) => a.t - b.t).map((s) => ({
      time: s.t, position: s.direction === 'long' ? 'belowBar' : 'aboveBar',
      color: s === state.filtered[state.sel] ? COL.acc : (s.direction === 'long' ? COL.up : COL.dn),
      shape: s.direction === 'long' ? 'arrowUp' : 'arrowDown', text: s.kind === 'cisd' ? 'C' : 'I',
    })));
  }
  function msg(t) { const m = $('msg'); m.textContent = t || ''; m.style.display = t ? 'block' : 'none'; }

  async function load() {
    $('go').disabled = true; msg('Ładuję dane i liczę setupy…'); $('status').textContent = '';
    try {
      const requestedProfile = $('profile').value;
      const q = new URLSearchParams({ symbol: $('sym').value.trim(), tf: $('tf').value, start: $('d0').value, end: $('d1').value, profile: requestedProfile });
      if (requestedProfile === 'scalp') q.set('market', 'futures');
      const r = await fetch('/api/replay?' + q);
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      const d = await r.json();
      if ($('profile').value !== requestedProfile) return;
      state.profile = requestedProfile;
      state.full = d.candles; state.shown = $('quiz').checked ? 0 : d.candles.length; state.zones = d.zones; state.all = d.signals;
      state.pos = new Map(d.candles.map((c, i) => [c.time, i]));
      state.meta = d.config; state.phase = 'plan';
      setData();
      chart.timeScale().fitContent();
      const description = isScalp() ? 'sygnałów radaru' : 'kandydatów';
      $('status').textContent = `${d.config.symbol} ${d.config.timeframe}: ${d.candles.length} świec, ${d.signals.length} ${description} (czas lokalny przeglądarki)`;
      applyFilters();
      if ($('quiz').checked && state.filtered.length) select(0);
      msg('');
    } catch (e) { msg('Błąd: ' + e.message); }
    finally { $('go').disabled = false; }
  }

  // ------------------------------------------------------------ list / detail
  const chips = (s) => {
    const f = s.flags || {};
    const flagChips = FILTERS.filter(([k]) => f[k]).map(([, l]) => `<span class="chip">${l}</span>`).join('');
    const hasGrade = ['b_struct', 'b_ema'].every((k) => Object.prototype.hasOwnProperty.call(f, k));
    if (isScalp() || !hasGrade) return flagChips;
    return `<span class="chip grade${grade(s)}">${grade(s)}</span>${biasChips(s)}${flagChips}`;
  };
  function renderList() {
    $('count').textContent = state.filtered.length;
    const box = $('list');
    if (!state.filtered.length) { box.innerHTML = '<div class="empty">Brak setupów dla tych filtrów.</div>'; return; }
    box.innerHTML = state.filtered.slice(0, 400).map((s, i) => {
      const done = isAnswered(s), blind = blindOn() && !done;  // unanswered + blind: do not leak direction or flags
      const e = done ? state.answered.get(keyOf(s)) : null;
      const mark = e ? (e.verdict === 'ok' ? '<span class="win">✓</span> ' : e.verdict === 'bad' ? '<span class="loss">✗</span> ' : '<span class="mut">•</span> ') : '';
      const kind = s.kind === 'cisd' ? 'CISD' : 'IFVG';
      const head = blind ? `<span class="mut">● ${kind}</span>` : `<span class="${s.direction}">${mark}${s.direction === 'long' ? '▲' : '▼'} ${kind}</span>`;
      return `<div class="sig ${i === state.sel ? 'sel' : ''}" data-i="${i}">
      <div class="h">${head}<span class="mut">${when(s.t)}</span></div>
      <div>${blind ? '' : chips(s)}</div></div>`;
    }).join('');
    box.querySelectorAll('.sig').forEach((el) => el.addEventListener('click', () => select(Number(el.dataset.i))));
  }
  function renderDetail() {
    const box = $('detail'), s = state.filtered[state.sel];
    if (!s) { box.innerHTML = '<div class="empty">Wybierz setup z listy (lub użyj ← →).</div>'; renderCall(); return; }
    if (hideSetup()) {
      box.innerHTML = `<div class="h" style="display:flex;justify-content:space-between;font-weight:600"><span>Setup ${s.kind === 'cisd' ? 'CISD' : 'IFVG'}</span><span class="mut">${when(s.t)}</span></div>
        <p>Wykres kończy się na świecy sygnału. Odczytaj strukturę i zdecyduj, zanim zobaczysz plan radaru (kierunek, wejście, SL, TP) oraz wynik.</p>`;
      renderCall(); return;
    }
    const o = s.outcome, risk = Math.abs(s.entry - s.stop), rr = risk ? Math.abs(s.target - s.entry) / risk : 0;
    const outcomeR = o && (isScalp() ? o.net_r : o.r);
    const hasOutcome = outcomeR != null;
    const outcomeLabel = isScalp() && o && o.net_r != null ? 'po kosztach' : 'brutto';
    const exitReason = o && ({ tp: 'cel', sl: 'stop', time: 'limit czasu', timeout: 'limit czasu' }[o.why] || o.why);
    const res = !hasOutcome
      ? (state.revealed ? '<div class="mut">Brak rozliczonego wejścia w tym okresie.</div>' : '<div class="mut">Wynik ukryty (quiz). „+1 świeca” lub „pokaż wynik”.</div>')
      : (state.revealed
      ? `<div>Wynik: <span class="${outcomeR > 0 ? 'win' : 'loss'}">${outcomeR > 0 ? '+' : ''}${fmt(outcomeR, 2)} R</span> <span class="mut">(${exitReason}, ${outcomeLabel})</span></div>`
      : '<div class="mut">Wynik ukryty (quiz). „+1 świeca” lub „pokaż wynik”.</div>');
    const what = s.kind === 'cisd'
      ? `CISD: cena zebrała płynność (POI), potem V-shape i zamknięcie ciała poza otwarciem ostatniego ruchu (poziom CISD). ${isScalp() ? 'Wejście następuje na otwarciu kolejnej świecy M1.' : 'Wejście następuje na zamknięciu świecy sygnału.'}`
      : 'IFVG: strefa FVG została odwrócona zamknięciem ciała przez nią, a sygnał to retest odwróconej strefy w nowym kierunku.';
    box.innerHTML = `<div class="h" style="display:flex;justify-content:space-between;font-weight:600"><span class="${s.direction}">${s.direction === 'long' ? '▲ LONG' : '▼ SHORT'} ${s.kind.toUpperCase()}</span><span class="mut">${when(s.t)}</span></div>
      <div class="k"><div>wejście<b>${fmt(s.entry)}</b></div><div>SL<b>${fmt(s.stop)}</b></div><div>TP (${s.target_kind || '-'})<b>${fmt(s.target)}</b></div></div>
      <div class="mut">RR ${fmt(rr, 1)}${s.level ? ' · poziom CISD ' + fmt(s.level) : ''}</div>
      <div>${chips(s) || '<span class="mut">brak flag jakości</span>'}</div>${res}<p>${what}</p>`;
    renderCall();
  }

  function select(i) {
    if (i < 0 || i >= state.filtered.length) return;
    state.sel = i;
    const s = state.filtered[i], p = posOf(s.t);
    state.revealed = !$('quiz').checked;
    state.shown = state.revealed ? state.full.length : p + 1;
    state.phase = blindOn() && !isAnswered(s) ? 'call' : 'plan';
    setData(); setMarkers(); renderList(); renderDetail(); syncButtons();
    const a = document.querySelector('aside'), el = document.querySelector(`.sig[data-i="${i}"]`);
    if (hideSetup()) a.scrollTop = Math.max(0, $('call').offsetTop - 70);  // the form first, not the list
    else if (el) a.scrollTop = Math.max(0, el.offsetTop - a.clientHeight / 2);
    chart.timeScale().setVisibleLogicalRange({ from: p - 60, to: p + 40 });
  }
  function step() {
    if (state.sel < 0 || state.shown >= state.full.length || hideSetup()) return;  // no peeking before you decide
    state.shown++; setData(); setMarkers();
    const s = state.filtered[state.sel];
    if (s.outcome?.t_exit && state.shown >= posOf(s.outcome.t_exit) + 1) state.revealed = true;
    renderDetail(); syncButtons();
  }
  function reveal() {
    if (hideSetup()) return;
    state.revealed = true; state.shown = state.full.length; setData(); setMarkers(); renderDetail(); syncButtons();
  }
  function syncButtons() { $('step').disabled = $('reveal').disabled = hideSetup(); }
  function nextUnanswered() {
    for (let k = 1; k <= state.filtered.length; k++) {
      const i = (Math.max(state.sel, -1) + k) % state.filtered.length;
      if (!isAnswered(state.filtered[i])) { select(i); return; }
    }
    msg('Wszystkie setupy z tej listy są już ocenione.'); setTimeout(() => msg(''), 2500);
  }

  // ------------------------------------------------------------ structure (auto): swing pivots, HH/HL/LH/LL, bias
  // Uses only candles up to `upTo`, and a pivot needs k candles on its right, so nothing from the future leaks in.
  let structMemo = { key: '', val: null };
  function structure(upTo, k) {
    const key = `${state.full.length}:${upTo}:${k}`;
    if (structMemo.key === key) return structMemo.val;
    const c = state.full, raw = [];
    for (let i = Math.max(k, upTo - 1500); i + k <= upTo; i++) {
      let hi = true, lo = true;
      for (let j = 1; j <= k && (hi || lo); j++) {
        if (!(c[i].high > c[i - j].high && c[i].high >= c[i + j].high)) hi = false;
        if (!(c[i].low < c[i - j].low && c[i].low <= c[i + j].low)) lo = false;
      }
      if (hi) raw.push({ i, type: 'H', price: c[i].high });
      if (lo) raw.push({ i, type: 'L', price: c[i].low });
    }
    const zz = [];  // alternate high / low, keep the more extreme of two in a row
    for (const p of raw) {
      const last = zz[zz.length - 1];
      if (!last || last.type !== p.type) zz.push(p);
      else if ((p.type === 'H' && p.price > last.price) || (p.type === 'L' && p.price < last.price)) zz[zz.length - 1] = p;
    }
    const prev = { H: null, L: null };
    for (const p of zz) {
      const q = prev[p.type];
      p.label = !q ? '' : p.type === 'H' ? (p.price > q.price ? 'HH' : p.price < q.price ? 'LH' : 'EQH')
        : (p.price < q.price ? 'LL' : p.price > q.price ? 'HL' : 'EQL');
      prev[p.type] = p;
    }
    const lh = [...zz].reverse().find((p) => p.type === 'H'), ll = [...zz].reverse().find((p) => p.type === 'L');
    let bias = 'range';
    if (lh && ll && lh.label === 'HH' && ll.label === 'HL') bias = 'up';
    else if (lh && ll && lh.label === 'LH' && ll.label === 'LL') bias = 'down';
    structMemo = { key, val: { pts: zz, bias } };
    return structMemo.val;
  }
  const swingK = () => Number($('swk').value) || 3;
  const showStruct = () => !hideSetup() && ($('struct').checked || (blindOn() && state.sel >= 0));

  // ------------------------------------------------------------ journal (your decisions before the reveal)
  function renderCall() {
    const box = $('call'), s = state.filtered[state.sel];
    if (!s || !blindOn()) { box.innerHTML = ''; return; }
    if (hideSetup()) {
      box.innerHTML = `<h3>Twoja decyzja</h3>
        <div class="grp"><span class="mut">Struktura (twój odczyt)</span>
          <label class="f"><input type="radio" name="st" value="up"> ▲ wzrostowa</label>
          <label class="f"><input type="radio" name="st" value="range"> ▬ range</label>
          <label class="f"><input type="radio" name="st" value="down"> ▼ spadkowa</label></div>
        <div class="grp"><span class="mut">Co robisz?</span>
          <label class="f"><input type="radio" name="dc" value="long"> LONG</label>
          <label class="f"><input type="radio" name="dc" value="short"> SHORT</label>
          <label class="f"><input type="radio" name="dc" value="skip"> pomijam</label></div>
        <div class="grp"><span class="mut">Pewność</span>
          <select id="conf"><option value="1">1 – zgaduję</option><option value="2" selected>2 – średnia</option><option value="3">3 – wysoka</option></select></div>
        <input id="note" type="text" maxlength="400" placeholder="Dlaczego? (opcjonalnie, 1 zdanie)" style="width:100%;margin:6px 0">
        <button id="submitCall" class="pri">Zatwierdź i pokaż plan radaru</button> <span id="callErr" class="loss"></span>`;
      $('submitCall').addEventListener('click', submitCall);
      return;
    }
    const e = state.answered.get(keyOf(s));
    if (!e) { box.innerHTML = ''; return; }
    if (!e.decision) { box.innerHTML = '<h3>Twoja odpowiedź</h3><div class="mut">Ten setup był oceniony wcześniej (szczegóły w pliku CSV).</div>'; return; }
    const auto = structure(posOf(s.t), swingK()).bias;
    const cmp = (a, b) => (a === b ? '<span class="win">✓ zgodne</span>' : '<span class="loss">✗ różne</span>');
    const dirTxt = (d) => (d === 'skip' ? 'pomijam' : d.toUpperCase());
    const radarR = e.outcome_r;
    let verdict = '<div class="mut">Wynik ukryty. „+1 świeca” lub „pokaż wynik”.</div>';
    if (state.revealed) {
      if (radarR == null) verdict = '<div class="mut">Brak rozliczonego wejścia: nie ma czego oceniać.</div>';
      else if (e.decision === 'skip') verdict = `<div>Pominąłeś. Radar zrobił ${fmt(radarR, 2)} R: <b class="${radarR <= 0 ? 'win' : 'loss'}">${radarR <= 0 ? 'dobrze (uniknięta strata)' : 'pominięta wygrana'}</b></div>`;
      else if (e.decision === s.direction) verdict = `<div>Wszedłeś zgodnie z radarem: <b class="${radarR > 0 ? 'win' : 'loss'}">${radarR > 0 ? '+' : ''}${fmt(radarR, 2)} R</b></div>`;
      else verdict = `<div>Poszedłeś przeciw radarowi. Radar zrobił ${fmt(radarR, 2)} R (${radarR <= 0 ? 'jego setup nie zadziałał' : 'jego setup zadziałał'}). Ta decyzja nie jest wyceniana w R, bo SL/TP byłyby inne.</div>`;
    }
    box.innerHTML = `<h3>Twoja odpowiedź</h3>
      <div>Struktura: ty ${STR[e.structure][0]} · auto ${STR[auto][0]} ${cmp(e.structure, auto)}</div>
      <div>Decyzja: ty <b>${dirTxt(e.decision)}</b> · radar <b>${s.direction.toUpperCase()}</b> · pewność ${e.confidence}</div>
      ${e.note ? `<div class="mut">„${esc(e.note)}”</div>` : ''}${verdict}
      <div class="mut" style="margin-top:4px">Auto-struktura (swing k=${swingK()}): ${STR[auto][1]}. Zielone/czerwone etykiety HH/HL/LH/LL są na wykresie.</div>`;
  }

  async function submitCall() {
    const s = state.filtered[state.sel], err = $('callErr');
    const val = (n) => document.querySelector(`input[name=${n}]:checked`)?.value;
    const structure_ = val('st'), decision = val('dc');
    if (!structure_ || !decision) { err.textContent = 'Wybierz strukturę i decyzję.'; return; }
    const auto = structure(posOf(s.t), swingK()).bias;
    const body = {
      symbol: state.meta.symbol, tf: state.meta.timeframe, profile: state.profile, t: s.t, kind: s.kind,
      direction: s.direction, decision, structure: structure_, auto_structure: auto,
      confidence: Number($('conf').value), note: $('note').value.trim(),
      grade: isScalp() || !s.flags || !('b_struct' in s.flags) ? '' : grade(s),
      rr: (() => { const r = Math.abs(s.entry - s.stop); return r ? Math.abs(s.target - s.entry) / r : null; })(),
      outcome_r: outcomeOf(s) ?? null,
      flags: FILTERS.filter(([k]) => s.flags && s.flags[k]).map(([k]) => k),
    };
    $('submitCall').disabled = true;
    try {
      const r = await fetch('/api/journal', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!r.ok) {
        if (r.status === 409) { await refreshJournal(); state.phase = 'plan'; setMarkers(); renderList(); renderDetail(); syncButtons(); return; }
        throw new Error(typeof d.detail === 'string' ? d.detail : 'błąd zapisu');
      }
      state.answered.set(d.entry.key, d.entry);
      state.phase = 'plan';
      setMarkers(); renderList(); renderDetail(); syncButtons(); renderJournal(d.stats, state.journal?.trials);
      refreshJournal();
    } catch (e) { err.textContent = 'Nie zapisano: ' + e.message; $('submitCall').disabled = false; }
  }

  async function refreshJournal() {
    try {
      const d = await (await fetch('/api/journal?limit=500')).json();
      state.journal = d;
      state.answered = new Map((d.entries || []).map((e) => [e.key, e]));
      // entries is capped; keys covers every answered setup (without verdicts for the old ones)
      for (const k of d.keys || []) if (!state.answered.has(k)) state.answered.set(k, { key: k, verdict: null });
      renderJournal(d.stats, d.trials);
      renderList();
    } catch (e) { /* the journal is optional; the page works without it */ }
  }
  function renderJournal(st, tr) {
    const box = $('jr');
    if (!st) { box.innerHTML = ''; return; }
    const pct = (x) => (x == null ? '–' : x + '%');
    const r2 = (x) => (x == null ? '–' : (x > 0 ? '+' : '') + fmt(x, 2));
    const tab = (title, rows) => rows.length ? `<table><tr><th>${title}</th><th>n</th><th>trafność</th><th>avg R (wejścia)</th></tr>${rows.map((r) =>
      `<tr><td>${esc(r.name)}</td><td>${r.n}</td><td>${pct(r.hit)}</td><td>${r2(r.avg_r)} <span class="mut">(${r.taken})</span></td></tr>`).join('')}</table>` : '';
    const curve = st.curve && st.curve.length > 1 ? (() => {
      const lo = Math.min(0, ...st.curve), hi = Math.max(0.0001, ...st.curve), w = 300, h = 40;
      const pts = st.curve.map((v, i) => `${(i / (st.curve.length - 1) * w).toFixed(1)},${(h - (v - lo) / (hi - lo) * h).toFixed(1)}`).join(' ');
      return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="40" preserveAspectRatio="none"><polyline points="${pts}" fill="none" stroke="#f0b90b" stroke-width="1.5"/></svg>`;
    })() : '';
    box.innerHTML = `<div class="mut">${esc(st.reliability)}</div>
      <div class="k4"><div>ocenione<b>${st.n}</b></div><div>trafność<b>${pct(st.hit)}</b></div>
      <div>twoje wejścia<b>${st.taken.n}</b></div><div>avg R<b>${r2(st.taken.avg_r)}</b></div></div>
      <div class="mut">Wszystkie setupy radaru: ${r2(st.radar_all_avg_r)} R. Różnica dzięki twojemu wyborowi: <b>${r2(st.selection_edge)} R</b>.
      Struktura zgodna z auto: <b>${pct(st.structure.pct)}</b> (${st.structure.agree}/${st.structure.n}).
      Pominięte: ${st.skips.n}, trafnie ${st.skips.right}. Przeciw radarowi: ${st.contra.n}.</div>${curve}
      ${tab('rodzaj', st.by_kind)}${tab('sesja (UTC)', st.by_session)}${st.by_grade.some((r) => r.name !== '?') ? tab('ocena', st.by_grade) : ''}${tab('pewność', st.by_confidence)}
      <div class="mut" style="margin-top:6px">${tr ? `Dziennik prób (backtesty): ${tr.trials} pomysłów, próg t ≥ ${tr.bar} przy ≥ ${tr.min_trades} transakcjach. ` : ''}<a href="/api/journal.csv">pobierz CSV</a></div>`;
  }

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

    if ($('allfvg').checked && (!$('quiz').checked || state.revealed)) {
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

    if (showStruct() && state.shown > 0) {
      // structure as of the right edge of the view (never beyond the candles shown): scrolling back stays honest
      const k = swingK(), vis = ts.getVisibleLogicalRange();
      const st = structure(Math.max(k, Math.min(state.shown - 1, vis ? Math.floor(vis.to) : state.shown - 1)), k);
      const pts = st.pts.filter((q) => !vis || (q.i >= vis.from - 50 && q.i <= vis.to + 5));
      ctx.strokeStyle = 'rgba(110,168,254,.75)'; ctx.lineWidth = 1.2; ctx.beginPath();
      let started = false;
      for (const q of pts) {
        const x = X(q.i), y = Y(q.price);
        if (x == null || y == null) continue;
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.font = '11px system-ui';
      for (const q of pts) {
        const x = X(q.i), y = Y(q.price);
        if (x == null || y == null || !q.label) continue;
        ctx.fillStyle = q.label === 'HH' || q.label === 'HL' ? COL.up : q.label === 'LH' || q.label === 'LL' ? COL.dn : COL.mut;
        ctx.fillText(q.label, x - 8, q.type === 'H' ? y - 6 : y + 14);
      }
      ctx.fillStyle = '#6ea8fe'; ctx.font = '12px system-ui';
      ctx.fillText(`struktura (auto, k=${k}): ${STR[st.bias][0]} ${STR[st.bias][1]}`, 8, 16);
    }

    const s = hideSetup() ? null : state.filtered[state.sel];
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
  const today = new Date(); $('d1').value = iso(new Date(today - 86400000)); $('d0').value = iso(new Date(today - 7 * 86400000));
  buildFilters();
  applyMode();
  $('go').addEventListener('click', load);
  $('profile').addEventListener('change', () => { applyMode(); clearLesson(); });
  $('quiz').addEventListener('change', () => {
    applyMode();
    if (state.filtered.length) select(state.sel >= 0 ? state.sel : 0);
    else { state.phase = 'plan'; renderDetail(); syncButtons(); }
  });
  $('prev').addEventListener('click', () => select(state.sel <= 0 ? 0 : state.sel - 1));
  $('next').addEventListener('click', () => select(state.sel + 1));
  $('step').addEventListener('click', step);
  $('nextun').addEventListener('click', nextUnanswered);
  $('struct').addEventListener('change', () => { structMemo.key = ''; });
  $('swk').addEventListener('change', () => { structMemo.key = ''; renderDetail(); });
  $('blind').addEventListener('change', () => {
    applyMode();
    if (state.filtered.length) select(state.sel >= 0 ? state.sel : 0);
    else { state.phase = 'plan'; renderDetail(); syncButtons(); }
  });
  refreshJournal();
  $('reveal').addEventListener('click', reveal);
  document.addEventListener('keydown', (e) => {
    if (/INPUT|SELECT/.test(e.target.tagName) && e.target.type !== 'checkbox') return;
    if (e.key === 'ArrowRight') { select(state.sel + 1); e.preventDefault(); }
    else if (e.key === 'ArrowLeft') { select(state.sel <= 0 ? 0 : state.sel - 1); e.preventDefault(); }
    else if (e.key === ' ') { step(); e.preventDefault(); }
  });
})();
