/* IFVG Radar front-end. Candles/delta/CVD/VWAP via Lightweight Charts, zones + trade boxes on a canvas overlay. */
(() => {
  const L = LightweightCharts;
  const $ = (id) => document.getElementById(id);
  const mainEl = $('main'), subEl = $('sub'), canvas = $('overlay');
  const ctx = canvas.getContext('2d');

  const COL = { up: '#26a69a', dn: '#ef5350', acc: '#f0b90b', vwap: '#4aa3ff', mut: '#7d8896' };
  const dayOf = (t) => Math.floor(t / 86400);
  const loc = (t) => new Date(t * 1000);
  const fmtNum = (x, d = 1) => Number(x).toLocaleString('pl-PL', { minimumFractionDigits: d, maximumFractionDigits: d });

  const base = {
    layout: { background: { color: '#0e1116' }, textColor: '#d5dbe3' },
    grid: { vertLines: { color: '#1a212b' }, horzLines: { color: '#1a212b' } },
    crosshair: { mode: 0 },
    autoSize: true,
    rightPriceScale: { minimumWidth: 84, borderColor: '#232b36' },
    timeScale: {
      timeVisible: true, secondsVisible: false, rightOffset: 10, borderColor: '#232b36',
      tickMarkFormatter: (t, type) => type >= 3
        ? loc(t).toLocaleTimeString('pl-PL', { hour: '2-digit', minute: '2-digit' })
        : loc(t).toLocaleDateString('pl-PL', { day: '2-digit', month: '2-digit' }),
    },
    localization: { timeFormatter: (t) => loc(t).toLocaleString('pl-PL', { dateStyle: 'short', timeStyle: 'short' }) },
  };

  const chart = L.createChart(mainEl, { ...base, leftPriceScale: { visible: true, minimumWidth: 84, borderVisible: false, ticksVisible: false } });
  const sub = L.createChart(subEl, { ...base, leftPriceScale: { visible: true, minimumWidth: 84, borderColor: '#232b36' } });

  const candleS = chart.addCandlestickSeries({
    upColor: COL.up, downColor: COL.dn, borderVisible: false, wickUpColor: COL.up, wickDownColor: COL.dn,
  });
  const vwapS = chart.addLineSeries({ color: COL.vwap, lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
  const deltaS = sub.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
  const cvdS = sub.addLineSeries({ priceScaleId: 'left', color: COL.acc, lineWidth: 2, priceLineVisible: false });

  let syncing = false;
  const link = (a, b) => a.timeScale().subscribeVisibleLogicalRangeChange((r) => {
    if (syncing || !r) return;
    syncing = true; b.timeScale().setVisibleLogicalRange(r); syncing = false;
  });
  link(chart, sub); link(sub, chart);

  // ---------------------------------------------------------------- state
  let cfg = null;
  let list = [];            // closed candles + (last) forming candle, as JSON from the server
  let pos = new Map();      // candle time -> logical index
  let zones = [], signals = [], levels = {};
  let priceLines = [];

  const rebuildPos = () => { pos = new Map(list.map((c, i) => [c.time, i])); };
  const posOf = (t) => {
    if (pos.has(t)) return pos.get(t);
    if (!list.length || t < list[0].time) return 0;
    return list.length - 1;
  };

  const vwapData = () => list.map((c, i) =>
    (i < list.length - 1 && dayOf(list[i + 1].time) !== dayOf(c.time)) ? { time: c.time } : { time: c.time, value: c.vwap });
  const deltaPt = (c) => ({ time: c.time, value: c.delta, color: c.delta >= 0 ? COL.up : COL.dn });

  function setAll() {
    candleS.setData(list.map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close })));
    vwapS.setData(vwapData());
    deltaS.setData(list.map(deltaPt));
    cvdS.setData(list.map((c) => ({ time: c.time, value: c.cvd })));
  }

  function upsert(c) {
    const last = list[list.length - 1];
    if (last && last.time === c.time) list[list.length - 1] = c;
    else { list.push(c); pos.set(c.time, list.length - 1); }
    candleS.update({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close });
    deltaS.update(deltaPt(c));
    cvdS.update({ time: c.time, value: c.cvd });
    vwapS.update({ time: c.time, value: c.vwap });
    $('price').textContent = fmtNum(c.close);
    const d = $('dlt');
    d.textContent = 'delta ' + fmtNum(c.delta, 2);
    d.className = 'pill ' + (c.delta >= 0 ? 'ok' : 'bad');
  }

  function applyOverlay(m) {
    const stats = m.scalp;
    $('results').hidden = !stats;
    $('radar-title').textContent = stats ? 'Scalping złota' : 'IFVG Radar';
    if (stats) {
      for (const key of ['base', 'filtered']) {
        const row = stats[key];
        $(key + '-n').textContent = row.n;
        $(key + '-win').textContent = row.n ? fmtNum(100 * row.wins / row.n, 1) + '%' : '–';
        $(key + '-avg').textContent = row.n ? fmtNum(row.net / row.n, 3) : '–';
      }
      $('memory').textContent = `Próbki LONG ${stats.memory_long}, SHORT ${stats.memory_short}. Minimum ${cfg.scalp_min_samples} na kierunek. Koszt ${fmtNum(cfg.scalp_cost, 2)} USDT na jednostkę.`;
    }
    zones = m.zones || []; signals = m.signals || []; levels = m.levels || {};
    candleS.setMarkers(
      signals.slice().sort((a, b) => a.t - b.t).map((s) => ({
        time: s.t, position: s.direction === 'long' ? 'belowBar' : 'aboveBar',
        color: s.direction === 'long' ? COL.up : COL.dn,
        shape: s.direction === 'long' ? 'arrowUp' : 'arrowDown',
        text: s.kind.toUpperCase() + (s.direction === 'long' ? ' L' : ' S'),
      })));
    priceLines.forEach((p) => candleS.removePriceLine(p));
    priceLines = [];
    [['PDH', levels.pdh], ['PDL', levels.pdl]].forEach(([title, price]) => {
      if (price) priceLines.push(candleS.createPriceLine({ price, color: COL.mut, lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title }));
    });
    renderPanel();
  }

  // ---------------------------------------------------------------- side panel
  function renderPanel() {
    const box = $('signals');
    if (!signals.length) {
      box.innerHTML = '<div class="empty">Brak sygnałów. Detektor działa na zamknięciu świecy.</div>';
    } else {
      box.innerHTML = signals.slice().reverse().slice(0, 30).map((s) => {
        const f = s.flags || {};
        const chip = (k, label) => `<span class="chip ${f[k] ? 'on' : ''}">${label}</span>`;
        return `<div class="sig" data-t="${s.t}">
          <div class="h"><span class="${s.direction}">${s.direction === 'long' ? '▲ LONG' : '▼ SHORT'}</span>
            <span>${s.kind === 'cisd' ? 'CISD' : 'IFVG'} · RR ${s.rr}</span></div>
          <div style="color:#7d8896">${loc(s.t).toLocaleString('pl-PL', { dateStyle: 'short', timeStyle: 'short' })}</div>
          <div class="g"><div>wejście<b>${fmtNum(s.entry)}</b></div><div>SL<b>${fmtNum(s.stop)}</b></div>
            <div>TP (${s.target_kind})<b>${fmtNum(s.target)}</b></div></div>
          <div>${s.kind === 'cisd'
            ? chip('swept_swing', 'grab swing') + chip('at_swing', 'tap swing') + chip('swept_pd', 'PDH/PDL') + chip('in_fvg', 'FVG') + chip('v_shape', 'V') + chip('disp', 'displacement') + chip('delta', 'delta') + chip('cvd_div', 'CVD div') + chip('absorption', 'absorpcja')
            : chip('sweep', 'sweep') + chip('delta', 'delta') + chip('cvd_div', 'CVD div') + chip('absorption', 'absorpcja')}</div>
        </div>`;
      }).join('');
      box.querySelectorAll('.sig').forEach((el) => el.addEventListener('click', () => {
        const p = posOf(Number(el.dataset.t));
        chart.timeScale().setVisibleLogicalRange({ from: p - 70, to: p + 30 });
      }));
    }
    const n = (st) => zones.filter((z) => z.state === st).length;
    $('zstats').textContent = `FVG: ${n('fvg')} · IFVG (czeka na retest): ${n('ifvg')} · użyte: ${n('done')}`;
  }

  // ---------------------------------------------------------------- overlay drawing
  function resizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    canvas.width = mainEl.clientWidth * dpr;
    canvas.height = mainEl.clientHeight * dpr;
    canvas.style.width = mainEl.clientWidth + 'px';
    canvas.style.height = mainEl.clientHeight + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  new ResizeObserver(resizeCanvas).observe(mainEl);

  function draw() {
    requestAnimationFrame(draw);
    const W = mainEl.clientWidth, H = mainEl.clientHeight;
    ctx.clearRect(0, 0, W, H);
    if (!list.length) return;
    const ts = chart.timeScale();
    let plotW = W, plotH = H, leftW = 0;
    try {
      leftW = chart.priceScale('left').width();
      plotW = W - leftW - chart.priceScale('right').width();
      plotH = H - ts.height();
    } catch (e) { /* ignore */ }
    ctx.save();
    ctx.translate(leftW, 0);  // logical x coordinates are relative to the pane, not the container
    ctx.beginPath(); ctx.rect(0, 0, plotW, plotH); ctx.clip();

    const X = (p) => ts.logicalToCoordinate(p);
    const Y = (px) => candleS.priceToCoordinate(px);
    const lastPos = list.length - 1;
    const bar = (X(lastPos) ?? 0) - (X(lastPos - 1) ?? 0) || 6;

    // zones
    for (const z of zones) {
      const x1 = X(posOf(z.t_start));
      const endPos = z.t_end ? posOf(z.t_end) + 1 : lastPos + 8;
      const x2 = X(endPos);
      const yT = Y(z.top), yB = Y(z.bottom);
      if (x1 == null || x2 == null || yT == null || yB == null) continue;
      const bull = z.kind === 'bull';
      let fill, stroke, label;
      if (z.state === 'fvg') {
        fill = bull ? 'rgba(38,166,154,.16)' : 'rgba(239,83,80,.16)';
        stroke = bull ? 'rgba(38,166,154,.45)' : 'rgba(239,83,80,.45)';
        label = 'FVG';
      } else {
        const done = z.state === 'done';
        fill = done ? 'rgba(240,185,11,.12)' : 'rgba(240,185,11,.25)';
        stroke = done ? 'rgba(240,185,11,.4)' : 'rgba(240,185,11,.95)';
        label = 'IFVG ' + (z.direction === 'long' ? '▲' : '▼') + (done ? ' ✓' : '');
      }
      ctx.fillStyle = fill; ctx.strokeStyle = stroke; ctx.lineWidth = z.state === 'ifvg' ? 1.5 : 1;
      ctx.setLineDash(z.state === 'fvg' ? [4, 3] : []);
      const x = Math.min(x1, x2), w = Math.abs(x2 - x1), y = Math.min(yT, yB), h = Math.max(Math.abs(yB - yT), 1);
      ctx.fillRect(x, y, w, h); ctx.strokeRect(x, y, w, h);
      ctx.setLineDash([]);
      if (h > 9) { ctx.fillStyle = stroke; ctx.font = '10px system-ui'; ctx.fillText(label, x + 4, y + 10); }
    }

    // trade boxes (entry / stop / target) for the most recent signals
    for (const s of signals.slice(-12)) {
      const p = posOf(s.t);
      const x1 = X(p), x2 = X(p + 22);
      const yE = Y(s.entry), yS = Y(s.stop), yTp = Y(s.target);
      if (x1 == null || x2 == null || yE == null || yS == null || yTp == null) continue;
      ctx.fillStyle = 'rgba(239,83,80,.14)';
      ctx.fillRect(x1, Math.min(yE, yS), x2 - x1, Math.abs(yS - yE));
      ctx.fillStyle = 'rgba(38,166,154,.14)';
      ctx.fillRect(x1, Math.min(yE, yTp), x2 - x1, Math.abs(yTp - yE));
      ctx.strokeStyle = 'rgba(213,219,227,.7)'; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x1, yE); ctx.lineTo(x2, yE); ctx.stroke();
      ctx.fillStyle = '#d5dbe3'; ctx.font = '10px system-ui';
      ctx.fillText('RR ' + s.rr, x1 + 4, Math.min(yE, yTp) + 11);
    }
    ctx.restore();
  }
  requestAnimationFrame(draw);

  // ---------------------------------------------------------------- data + websocket
  let connected = false;
  function showConnection() {
    const el = $('conn');
    const last = list[list.length - 1];
    const ok = connected && last && cfg && (Date.now() / 1000 - last.time <= 2 * cfg.tf_sec);
    el.textContent = !connected ? 'offline' : !last ? 'czeka na dane' : !ok ? 'dane opóźnione' : cfg.feed === 'mock' ? 'symulacja' : 'live';
    el.className = 'pill ' + (ok ? 'ok' : 'bad');
  }
  setInterval(showConnection, 1000);

  function snapshot(s) {
    cfg = s.config;
    $('sym').textContent = `${cfg.feed === 'mock' ? 'MOCK' : 'Binance'} · ${cfg.symbol} · ${cfg.timeframe} · ${cfg.market}`;
    list = s.candles.slice();
    if (s.forming) list.push(s.forming);
    rebuildPos();
    setAll();
    applyOverlay(s);
    const c = list[list.length - 1];
    if (c) { $('price').textContent = fmtNum(c.close); }
    chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, list.length - 120), to: list.length + 10 });
  }

  function connect() {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    let ping;
    ws.onopen = () => { connected = true; showConnection(); ping = setInterval(() => ws.readyState === 1 && ws.send('ping'), 25000); };
    ws.onclose = () => { connected = false; clearInterval(ping); showConnection(); setTimeout(connect, 2000); };
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.type === 'snapshot') snapshot(m);
      else if (m.type === 'tick') upsert(m.candle);
      else if (m.type === 'close') {
        const prev = list[list.length - 2];
        upsert(m.candle);
        if (m.forming) upsert(m.forming);
        if (prev && dayOf(prev.time) !== dayOf(m.candle.time)) vwapS.setData(vwapData());
        applyOverlay(m);
      }
    };
  }

  connect();
})();
