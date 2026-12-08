// Xpores: Forecast, Camp spot and Logbook tabs.
// Polls the board once a second; the clock hand moves smoothly in between.

const $ = (id) => document.getElementById(id);

const NIGHT_END_H = 7.2; // night = the first 90 s of each 5-minute day
const STORM_LIKELY = 20; // % storm chance that counts as "storm likely"
const PAST_H = 12;
const FUTURE_H = 24;
const CHECK_S = 10; // camp spot check length

// live alert label -> status banner
const STATUS = {
  calm: ['clear', 'CLEAR'],
  soon: ['potential', 'POTENTIAL DANGER'],
  storm: ['danger', 'DANGER'],
  clearing: ['calming', 'CALMING'],
};
const CAMP = {
  good: ['clear', 'GOOD SPOT', "Cool, dry air: spores can't grow here."],
  ok: ['ok', 'OK SPOT', 'A little warm: a few spores may grow over time.'],
  risky: ['potential', 'RISKY', 'Warm and humid: spores grow well here.'],
  bad: ['danger', "DON'T CAMP", 'Hot and humid: this spot is full of toxic spores.'],
};

let clockBase = null; // { hour, dayS, at }
let lastStatus = null;
const wrap24 = (h) => ((h % 24) + 24) % 24;
const isNight = (h) => wrap24(h) < NIGHT_END_H;
const fmtDur = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
function hourNow() {
  if (!clockBase) return 0;
  return wrap24(clockBase.hour + ((performance.now() - clockBase.at) / 1000) * (24 / clockBase.dayS));
}

// ------------------------------------------------------------------- tabs
function showPage(name) {
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.toggle('on', b.dataset.page === name));
  document.querySelectorAll('.page').forEach((p) => (p.hidden = p.id !== `page-${name}`));
  history.replaceState(null, '', `#${name}`);
  if (name === 'forecast' && lastStatus) renderCharts(lastStatus);
}
document.querySelectorAll('#tabs button').forEach((b) => (b.onclick = () => showPage(b.dataset.page)));
if (['camp', 'logbook'].includes(location.hash.slice(1))) showPage(location.hash.slice(1));

// ------------------------------------------------------------------- clock
function polar(h, r) {
  const a = (h / 24) * 2 * Math.PI;
  return [50 + r * Math.sin(a), 50 - r * Math.cos(a)];
}
function arc(h0, h1, r) {
  const [a, b] = polar(h0, r), [c, d] = polar(h1, r);
  return `M${a.toFixed(2)},${b.toFixed(2)} A${r},${r} 0 ${h1 - h0 > 12 ? 1 : 0} 1 ${c.toFixed(2)},${d.toFixed(2)}`;
}
$('arc-day').setAttribute('d', arc(NIGHT_END_H, 24, 42));
$('arc-day').setAttribute('stroke', 'var(--day)');
$('arc-day').setAttribute('opacity', '.35');
$('arc-night').setAttribute('d', arc(0, NIGHT_END_H, 42));
$('arc-night').setAttribute('stroke', 'var(--night)');
$('arc-night').setAttribute('opacity', '.7');

function tickClock() {
  if (clockBase) {
    const h = hourNow();
    const night = isNight(h);
    const col = night ? 'var(--night)' : 'var(--day)';
    const [hx, hy] = polar(h, 30), [dx, dy] = polar(h, 42);
    $('hand').setAttribute('x2', hx.toFixed(2));
    $('hand').setAttribute('y2', hy.toFixed(2));
    $('hand').setAttribute('stroke', col);
    $('hand-dot').setAttribute('cx', dx.toFixed(2));
    $('hand-dot').setAttribute('cy', dy.toFixed(2));
    $('hand-dot').setAttribute('fill', col);
    $('hub').setAttribute('fill', col);
    $('phase').textContent = night ? 'Night' : 'Day';
    const left = Math.max(1, Math.round(night ? NIGHT_END_H - h : 24 - h));
    $('phase-sub').textContent = night ? `Sunrise in ~${left} h` : `Night falls in ~${left} h`;
  }
  requestAnimationFrame(tickClock);
}

// ------------------------------------------------------------------- forecast
function renderStatus(ai) {
  const el = $('status');
  const r = ai && ai.result;
  if (!r || !r.label) {
    el.dataset.s = 'waiting';
    $('status-word').textContent = 'STARTING';
    $('status-sure').textContent = '';
    return;
  }
  const [cls, word] = STATUS[r.label] || ['waiting', r.label.toUpperCase()];
  el.dataset.s = cls;
  $('status-word').textContent = word;
  $('status-sure').textContent = `${Math.round(r.confidence * 100)} % sure`;
}

function drawChart(id, cfg) {
  const svg = $(id);
  const W = Math.max(300, svg.clientWidth || 900);
  const H = svg.clientHeight || 200;
  const L = 40, R = 10, T = 10, B = 26;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  const x = (v) => L + ((v + PAST_H) / (PAST_H + FUTURE_H)) * (W - L - R);
  const y = (v) => T + (1 - (v - cfg.min) / (cfg.max - cfg.min)) * (H - T - B);
  const nowH = hourNow();
  let s = '';

  let st = null; // night bands
  for (let v = -PAST_H; v <= FUTURE_H + 0.01; v += 0.25) {
    const n = v < FUTURE_H && isNight(nowH + v);
    if (n && st === null) st = v;
    if (!n && st !== null) {
      s += `<rect x="${x(st)}" y="${T}" width="${x(v) - x(st)}" height="${H - T - B}" fill="var(--nightband)" opacity=".6"/>`;
      st = null;
    }
  }
  cfg.ticks.forEach((t) => {
    s += `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" stroke="var(--grid)"/>`;
    s += `<text x="${L - 8}" y="${y(t) + 4}" fill="var(--dim)" font-size="12" text-anchor="end">${t}${cfg.unit}</text>`;
  });
  [[-12, '12 h ago'], [-6, '6 h ago'], [0, 'Now'], [6, 'In 6 h'], [12, 'In 12 h'], [18, 'In 18 h'], [24, 'In 24 h']]
    .forEach(([v, t], i, a) => {
      const anchor = i === 0 ? 'start' : i === a.length - 1 ? 'end' : 'middle';
      s += `<text x="${x(v)}" y="${H - 6}" fill="${v === 0 ? 'var(--text)' : 'var(--dim)'}" font-size="12" font-weight="${v === 0 ? 600 : 400}" text-anchor="${anchor}">${t}</text>`;
    });

  const path = (pts) => {
    let d = '', pen = false;
    pts.forEach((p) => {
      if (p.v == null) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${x(p.x).toFixed(1)},${y(Math.max(cfg.min, Math.min(cfg.max, p.v))).toFixed(1)}`;
      pen = true;
    });
    return d;
  };
  // forecast: one faded dashed line (what was expected in the past, the forecast ahead)
  const fc = [...cfg.expected, ...cfg.future];
  if (fc.length) s += `<path d="${path(fc)}" fill="none" stroke="${cfg.color}" stroke-width="2" stroke-dasharray="7 6" opacity=".4"/>`;
  // measured: bold, with a soft fill underneath
  const ms = cfg.measured.filter((p) => p.v != null);
  if (ms.length > 1) {
    const d = path(ms);
    s += `<path d="${d}L${x(ms[ms.length - 1].x)},${y(cfg.min)}L${x(ms[0].x)},${y(cfg.min)}Z" fill="${cfg.color}" opacity=".10"/>`;
    s += `<path d="${d}" fill="none" stroke="${cfg.color}" stroke-width="3" stroke-linejoin="round"/>`;
  }
  s += `<line x1="${x(0)}" x2="${x(0)}" y1="${T}" y2="${H - B}" stroke="#8a929b" stroke-width="1"/>`;
  if (ms.length) {
    const last = ms[ms.length - 1].v;
    s += `<circle cx="${x(0)}" cy="${y(Math.max(cfg.min, Math.min(cfg.max, last)))}" r="6" fill="${cfg.color}" stroke="var(--card)" stroke-width="2"/>`;
  }
  svg.innerHTML = s;
}

function niceTempRange(values) {
  let lo = Math.floor(Math.min(...values)), hi = Math.ceil(Math.max(...values));
  if (hi - lo < 4) { const m = Math.round((lo + hi) / 2); lo = m - 2; hi = m + 2; }
  const step = hi - lo <= 8 ? 2 : Math.ceil((hi - lo) / 4);
  hi = lo + Math.ceil((hi - lo) / step) * step;
  const ticks = [];
  for (let t = lo; t <= hi; t += step) ticks.push(t);
  return { min: lo, max: hi, ticks };
}

function renderCharts(d) {
  if ($('page-forecast').hidden) return;
  const past = d.past || [];
  const pts = (d.weather && d.weather.points) || [];

  drawChart('chart-storm', {
    min: 0, max: 100, ticks: [0, 25, 50, 75, 100], unit: '%', color: 'var(--storm)',
    measured: past.map((p) => ({ x: -p.ago_h, v: p.storm })).sort((a, b) => a.x - b.x),
    expected: past.map((p) => ({ x: -p.ago_h, v: p.usual_storm })).sort((a, b) => a.x - b.x),
    future: pts.map((p) => ({ x: p.in_hours, v: p.storm_chance })),
  });

  const tMeasured = past.map((p) => ({ x: -p.ago_h, v: p.temperature })).sort((a, b) => a.x - b.x);
  const tExpected = past.map((p) => ({ x: -p.ago_h, v: p.usual_temperature })).sort((a, b) => a.x - b.x);
  const tFuture = pts.map((p) => ({ x: p.in_hours, v: p.temperature }));
  const vals = [...tMeasured, ...tExpected, ...tFuture].map((p) => p.v).filter((v) => v != null);
  if (vals.length) {
    drawChart('chart-temp', { ...niceTempRange(vals), unit: '°', color: 'var(--temp)',
      measured: tMeasured, expected: tExpected, future: tFuture });
  }
}

function renderSummaries(d) {
  const pts = (d.weather && d.weather.points) || [];
  const now = pts[0] || {};
  // storm summary
  const el = $('storm-summary');
  const risky = pts.filter((p) => (p.storm_chance ?? 0) >= STORM_LIKELY);
  el.classList.toggle('warn', risky.length > 0);
  if (!pts.some((p) => p.storm_chance != null)) el.textContent = 'No forecast model loaded';
  else if (!risky.length) el.textContent = 'No storm expected in the next 24 h';
  else {
    const peak = Math.max(...pts.map((p) => p.storm_chance ?? 0));
    el.textContent = risky[0].in_hours === 0
      ? `Storm risk right now · up to ${peak} %`
      : `Storm likely in ~${risky[0].in_hours} h · up to ${peak} %`;
  }
  // measured vs expected
  const sNow = now.storm_chance, sExp = now.usual_storm_chance;
  if (sNow != null && sExp != null) {
    const diff = sNow - sExp;
    const word = diff >= 10 ? 'stormier than expected' : diff <= -10 ? 'calmer than expected' : 'as expected';
    $('storm-compare').innerHTML = `Right now: <b>${sNow} %</b> · forecast expected <b>${sExp} %</b>, ${word}`;
  }
  const tNow = d.current && d.current.temperature, tExp = now.usual_temperature;
  if (tNow != null && tExp != null) {
    const diff = tNow - tExp;
    const word = Math.abs(diff) < 1 ? 'as expected' : `${Math.abs(diff).toFixed(0)}° ${diff > 0 ? 'warmer' : 'cooler'} than expected`;
    $('temp-compare').innerHTML = `Right now: <b>${tNow.toFixed(1)}°</b> · forecast expected <b>${tExp.toFixed(1)}°</b>, ${word}`;
  }
}

function renderForecast(d) {
  lastStatus = d;
  renderStatus(d.ai);
  if (d.current) {
    $('temp-now').textContent = `${d.current.temperature.toFixed(1)}°`;
    $('hum-now').textContent = `${d.current.humidity.toFixed(0)} %`;
    $('lv-temp').textContent = `${d.current.temperature.toFixed(1)}°`;
    $('lv-hum').textContent = `${d.current.humidity.toFixed(0)} %`;
  }
  if (d.planet) clockBase = { hour: d.planet.hour, dayS: d.planet.day_s, at: performance.now() };
  renderSummaries(d);
  renderCharts(d);
}

$('restart').onclick = async () => {
  if (!confirm('Restart the day at midnight?')) return;
  await fetch('/planet/start');
};

// ------------------------------------------------------------------- camp spot
let checking = false;
$('checkbtn').onclick = () => {
  if (checking) return;
  checking = true;
  $('checkbtn').disabled = true;
  $('camp-title').textContent = 'Checking the air…';
  $('camp-sub').textContent = 'Keep Xpores still for a few seconds.';
  const t0 = Date.now();
  const tick = setInterval(async () => {
    const f = Math.min(1, (Date.now() - t0) / (CHECK_S * 1000));
    $('ring-fg').style.strokeDashoffset = 327 * (1 - f);
    if (f < 1) return;
    clearInterval(tick);
    try {
      const r = await (await fetch(`/camp/check?seconds=${CHECK_S}`)).json();
      if (r.ready) showVerdict(r);
      else resetCamp('No readings yet. Is the sensor connected?');
    } catch (e) {
      resetCamp('Could not reach Xpores. Try again.');
    }
    checking = false;
  }, 50);
};

function showVerdict(r) {
  const [cls, word, line] = CAMP[r.level] || CAMP.ok;
  $('camp-start').hidden = true;
  $('verdict').hidden = false;
  $('verdict').dataset.s = cls;
  $('v-word').textContent = word;
  $('v-days').textContent = r.days < 1 ? 'less than a day' : `${r.days} day${r.days === 1 ? '' : 's'}`;
  $('v-line').textContent = line;
  $('v-temp').textContent = `${r.temperature.toFixed(1)}°`;
  $('v-hum').textContent = `${Math.round(r.humidity)} %`;
  $('v-spores').textContent = `${r.spores} %`;
  $('v-marker').style.left = `${Math.min(99, Math.max(1, r.spores))}%`;
  $('v-why').hidden = false;
}

function resetCamp(msg) {
  $('verdict').hidden = true;
  $('v-why').hidden = true;
  $('camp-start').hidden = false;
  $('checkbtn').disabled = false;
  $('ring-fg').style.strokeDashoffset = 327;
  $('camp-title').textContent = 'Is this a good camp spot?';
  $('camp-sub').textContent = msg || 'Hold Xpores up in the open air, then check.';
}
$('again').onclick = () => resetCamp();

// ------------------------------------------------------------------- logbook
function fmtTotal(s) {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}
function renderLogbook(l) {
  $('bigrec').classList.toggle('on', l.recording);
  $('bigrec-label').textContent = l.recording ? 'Stop recording' : 'Start recording';
  $('log-state').textContent = l.recording ? 'Recording the weather every second' : 'Not recording';
  $('live').classList.toggle('on', l.recording);
  $('lv-time').textContent = fmtDur(l.recording ? l.session_s : 0);
  $('lv-count').textContent = l.recording ? l.session_rows : 0;
  const m = $('markstorm');
  m.disabled = !l.recording;
  m.classList.toggle('on', l.storm);
  m.textContent = l.storm ? 'Spore storm happening · tap when it is over' : 'Mark spore storm';
  $('tot-time').textContent = fmtTotal(l.total_s);
  $('tot-days').textContent = l.planet_days;
  $('tot-storms').textContent = l.storms;
  $('tot-size').textContent = `${l.size_kb} KB`;
}
$('bigrec').onclick = async () => {
  const on = $('bigrec').classList.contains('on');
  renderLogbook(await (await fetch(on ? '/logbook/stop' : '/logbook/start')).json());
};
$('markstorm').onclick = async () => renderLogbook(await (await fetch('/logbook/storm')).json());

// ------------------------------------------------------------------- polling
async function poll() {
  try {
    const d = await (await fetch('/status')).json();
    if (d.ready) renderForecast(d);
  } catch (e) {
    $('status').dataset.s = 'waiting';
    $('status-word').textContent = 'NO CONNECTION';
    $('status-sure').textContent = '';
  }
  try { renderLogbook(await (await fetch('/logbook/status')).json()); } catch (e) { /* try again next second */ }
}
window.addEventListener('resize', () => lastStatus && renderCharts(lastStatus));

poll();
setInterval(poll, 1000);
requestAnimationFrame(tickClock);
