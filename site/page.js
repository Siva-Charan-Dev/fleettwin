const $ = id => document.getElementById(id), API = 'https://meri.digitraffic.fi/api/', DAY = 864e5;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const el = (t, x, c) => { const e = document.createElement(t); if (x !== undefined) e.textContent = x; if (c) e.className = c; return e; };
const F = o => new Intl.DateTimeFormat('en-GB', {timeZone: 'Europe/Helsinki', ...o});
const long = F({weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}), short = F({weekday: 'short', hour: '2-digit', minute: '2-digit'}), day = F({weekday: 'short', day: 'numeric'});
const T = m => long.format(m * 6e4), S = m => short.format(m * 6e4), min = s => Date.parse(s) / 6e4, clock = () => Date.now() / 6e4;
const money = x => Math.round(x).toLocaleString('en'), iso = t => new Date(t).toISOString().slice(0, 19) + 'Z';
const span = m => { const a = Math.abs(Math.round(m)), h = Math.floor(a / 60), r = a % 60; return h ? `${h} h${r ? ` ${r} min` : ''}` : `${r} min`; };
const WHO = {'Own truck': 'our own truck', Contract: 'the contract haulier', Regional: 'the regional haulier', Spot: 'a spot haulier'};
let f, ships = [], sel = null, dots = [], fixes = {};

async function get(path) { const r = await fetch(API + path); if (!r.ok) throw Error(r.status); return r.json(); }
function read(calls) {
  const out = [];
  for (const p of calls) for (const a of p.portAreaDetails) {
    const port = f.ports[p.portToVisit + '/' + a.portAreaCode];
    if (port && a.eta && a.etaTimestamp) out.push({id: p.portCallId, name: p.vesselName, mmsi: p.mmsi, imo: p.imoLloyds, port, eta: min(a.eta), said: min(a.etaTimestamp), ata: a.ata ? min(a.ata) : null});
  }
  return out.filter(s => s.said < s.eta);
}
function likely(s, now) { const a = futures(errors(f, s.eta, s.said), s.eta, now); return [interp(.1, U, a), interp(.9, U, a), a]; }

function list() {
  const now = clock();
  $('when').textContent = ships.length ? `${ships.length} expected in the next seven days. All times are Finnish time.` : 'No container ship is announced for these three ports right now.';
  $('ships').replaceChildren(...ships.map(s => {
    const li = el('li'), b = el('button'), [lo, hi] = likely(s, now);
    b.append(el('b', s.name), el('span', S(s.eta), 'r'), el('small', s.port[2] + (now > s.eta ? ', overdue' : '')), el('small', `likely ${S(lo)} to ${S(hi)}`, 'r'));
    b.setAttribute('aria-pressed', s === sel); b.onclick = () => { sel = s; list(); plan(); map(); }; li.append(b); return li;
  }));
}
function plan() {
  if (!sel) return;
  $('plan').hidden = false;
  const now = clock(), city = f.cities[$('city').value], [lo, hi, arrivals] = likely(sel, now), slack = +$('slack').value, t = trip(sel.port, city);
  const tank = {...t, due: sel.eta + f.handling + t.drive + slack * 60}, use = $('own').checked ? f : {...f, hauliers: f.hauliers.filter(h => h.name !== 'Own truck')}, opts = booking(use, tank, arrivals, now);
  $('sv').textContent = `${slack} h`;
  $('pt').textContent = `One tank on ${sel.name}, from ${sel.port[2]} to ${$('city').value}`;
  $('ps').textContent = `Announced for ${T(sel.eta)}, last updated ${span(now - sel.said)} ago. If that announcement stands, the ship arrives between ${T(lo)} and ${T(hi)} eight times out of ten. The delivery is due ${T(tank.due)}.`;
  const book = opts.reduce((a, b) => b.best[1] < a.best[1] ? b : a), wait = opts.reduce((a, b) => b.later < a.later ? b : a), now_ = book.best[1] < wait.later - 1e-9;
  $('answer').textContent = now_ ? `Book ${WHO[book.h.name]} for ${T(book.best[0])}` : `Don't book yet. Call ${WHO[wait.h.name]} once the ship is in`;
  $('why').textContent = now_ ? `Expected cost ${money(book.best[1])}, waiting and lateness included. Waiting for the ship first would cost ${money(wait.later)}.` : `Expected cost ${money(wait.later)}. ${isFinite(book.best[1]) ? `The best booking today would cost ${money(book.best[1])}.` : ''}`;
  $('opts').replaceChildren(...opts.map(o => { const r = el('tr'); r.append(...[o.h.name, money(o.price), `${o.h.notice / 60} h`, T(o.best[0]), money(o.best[1]), money(o.later)].map(x => el('td', x))); return r; }));
  chart(opts, now_ ? book : null, lo, hi, now);
}
function chart(opts, best, lo, hi, now) {
  const W = Math.max(320, $('chart').clientWidth), H = 270, L = 44, R = 12, B = 44, top = 22, NS = 'http://www.w3.org/2000/svg';
  const a = Math.floor(Math.max(now, lo - 600) / 60) * 60, z = Math.ceil((hi + f.handling + 1080) / 60) * 60, seen = opts.map(o => ({o, p: o.slots.filter(s => s[0] >= a && s[0] <= z)})).filter(x => x.p.length > 1);
  const lowest = Math.min(...seen.flatMap(x => x.p.map(p => p[1]))), y0 = Math.floor(lowest * .9 / 50) * 50, y1 = Math.min(Math.max(...seen.flatMap(x => x.p.map(p => p[1]))), lowest * 2.1) * 1.03;
  const X = t => L + (t - a) / (z - a) * (W - L - R), Y = v => top + (1 - (v - y0) / (y1 - y0)) * (H - top - B);
  const s = document.createElementNS(NS, 'svg'), add = (n, at, text) => { const e = document.createElementNS(NS, n); for (const k in at) e.setAttribute(k, at[k]); if (text !== undefined) e.textContent = text; s.append(e); return e; };
  s.setAttribute('viewBox', `0 0 ${W} ${H}`); s.setAttribute('role', 'img'); s.setAttribute('aria-label', 'Expected cost for each haulier by booked pickup time. The table below holds the best option of each.');
  add('defs', {}).innerHTML = `<clipPath id="k"><rect x="${L}" y="${top - 8}" width="${W - L - R + 6}" height="${H - top - B + 8}"/></clipPath>`;
  const x0 = Math.max(L, X(lo + f.handling)), x1 = X(hi + f.handling);
  add('rect', {x: x0, y: top, width: x1 - x0, height: H - top - B, fill: css('--band')}); add('text', {x: (x0 + x1) / 2, y: top - 7, 'text-anchor': 'middle', fill: css('--soft')}, 'tank probably ready');
  const step = [50, 100, 200, 500, 1000].find(q => (y1 - y0) / q <= 5) || 2000;
  for (let v = Math.ceil(y0 / step) * step; v <= y1; v += step) { add('line', {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: css('--line')}); add('text', {x: L - 8, y: Y(v) + 4, 'text-anchor': 'end', fill: css('--soft')}, money(v)); }
  const every = [180, 360, 720, 1440].find(q => (z - a) / q <= (W - L - R) / 72) || 2880;
  for (let t = Math.ceil(a / every) * every; t <= z; t += every) add('text', {x: X(t), y: H - B + 18, 'text-anchor': 'middle', fill: css('--soft')}, S(t));
  add('text', {x: L, y: H - 6, fill: css('--soft')}, 'Expected cost if a truck is booked for this time');
  const ends = [];
  seen.sort((p, q) => (p.o === best) - (q.o === best)).forEach(({o, p}) => {
    const on = o === best;
    add('polyline', {points: p.map(q => `${X(q[0]).toFixed(1)},${Y(q[1]).toFixed(1)}`).join(' '), fill: 'none', stroke: css(on ? '--main' : '--axis'), 'stroke-width': on ? 2.5 : 2, 'stroke-linejoin': 'round', 'clip-path': 'url(#k)'});
    const e = p.reduce((q, r) => r[1] <= q[1] + 1e-9 ? r : q), x = X(e[0]);
    ends.push({o, on, x: Math.min(W - R - 40, Math.max(L + 40, x)), y: Y(e[1])});
  });
  ends.forEach(e => add('text', {x: e.x, y: e.y - 11, 'text-anchor': 'end', fill: css(e.on ? '--ink' : '--soft'), 'font-weight': e.on ? 600 : 400}, e.o.h.name));
  if (best) { const [bx, by] = [X(best.best[0]), Y(best.best[1])]; if (bx >= L && bx <= W - R) add('circle', {cx: bx, cy: by, r: 6, fill: css('--main'), stroke: css('--surface'), 'stroke-width': 2}); }
  const cross = add('line', {y1: top, y2: H - B, stroke: css('--soft'), visibility: 'hidden'}), tip = el('div'); tip.id = 'tip'; tip.hidden = true;
  s.onpointermove = e => {
    const r = s.getBoundingClientRect(), t = Math.round((a + ((e.clientX - r.left) * W / r.width - L) / (W - L - R) * (z - a)) / 60) * 60;
    if (t < a || t > z) return s.onpointerleave();
    const x = X(t) * r.width / W; cross.setAttribute('x1', X(t)); cross.setAttribute('x2', X(t)); cross.setAttribute('visibility', 'visible');
    tip.replaceChildren(el('div', T(t)), ...opts.map(o => { const p = o.slots.find(q => q[0] === t); return el('div', `${o.h.name}: ${p ? money(p[1]) : 'too short notice'}`); }));
    tip.hidden = false; tip.style.top = '30px'; tip.style.left = (x > r.width / 2 ? x - tip.offsetWidth - 10 : x + 10) + 'px';
  };
  s.onpointerleave = () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); };
  $('chart').replaceChildren(s, tip);
}
function map() {
  const c = $('c'), g = c.getContext('2d'), d = Math.min(devicePixelRatio || 1, 2), w = c.clientWidth, h = c.clientHeight; c.width = w * d; c.height = h * d; g.setTransform(d, 0, 0, d, 0, 0);
  const la = [58.6, 61.9], lo = [18.2, 29.4], k = Math.cos(60.3 * Math.PI / 180), s = Math.min(w / ((lo[1] - lo[0]) * k), h / (la[1] - la[0])), P = (a, o) => [w / 2 + (o - (lo[0] + lo[1]) / 2) * k * s, h / 2 - (a - (la[0] + la[1]) / 2) * s];
  g.fillStyle = css('--sea'); for (const [o, a] of dots) { const p = P(a, o); g.beginPath(); g.arc(...p, 2.2, 0, 7); g.fill(); }
  g.font = '13px system-ui,sans-serif'; g.fillStyle = css('--soft');
  for (const [n, a, o] of [['Tallinn', 59.44, 24.75], ['Stockholm', 59.33, 18.07], ['Turku', 60.45, 22.27], ['Tampere', 61.5, 23.76], ['St Petersburg', 59.94, 30.2]]) { const p = P(a, o), r = p[0] > w - 90; g.textAlign = r ? 'right' : 'left'; g.fillText(n, r ? w - 8 : Math.max(6, p[0] + 5), p[1] + 4); }
  for (const q of Object.values(f.ports)) { const [x, y] = P(q[0], q[1]); g.fillStyle = css('--ink'); g.fillRect(x - 4, y - 4, 8, 8); g.textAlign = 'center'; g.font = '600 13px system-ui,sans-serif'; g.fillText(q[2], x, y - 11); }
  g.textAlign = 'left';
  for (const v of [...ships].sort((a, b) => (a === sel) - (b === sel))) {
    const q = fixes[v.id]; if (!q) continue; const [x, y] = P(q[1], q[0]); if (x < 0 || y < 0 || x > w || y > h) continue; const t = P(v.port[0], v.port[1]);
    g.strokeStyle = css('--main'); g.lineWidth = v === sel ? 2 : 1; g.setLineDash([3, 4]); g.beginPath(); g.moveTo(x, y); g.lineTo(...t); g.stroke(); g.setLineDash([]);
    g.beginPath(); g.arc(x, y, v === sel ? 7 : 5, 0, 7); g.fillStyle = css('--main'); g.fill(); g.strokeStyle = css('--surface'); g.lineWidth = 2; g.stroke(); g.fillStyle = css('--ink'); g.font = `${v === sel ? 600 : 400} 13px system-ui,sans-serif`; g.fillText(v.name, x + 10, y + 16);
  }
}
function grade(calls) {
  const cut = min(f.trained_until + 'T00:00:00Z'), past = calls.filter(s => s.ata && s.said >= cut && s.said < s.ata).sort((a, b) => b.ata - a.ata);
  const rows = past.map(s => { const q = errors(f, s.eta, s.said); return {s, lo: s.eta + q[0], hi: s.eta + q[4], ok: s.ata >= s.eta + q[0] && s.ata <= s.eta + q[4]}; });
  const n = rows.filter(r => r.ok).length, off = rows.map(r => Math.abs(r.s.ata - r.s.eta)).sort((a, b) => a - b);
  $('score').textContent = rows.length ? `${n} of the last ${rows.length} arrivals fell inside the range (${Math.round(100 * n / rows.length)}%, aim 80%)` : 'No finished arrivals yet';
  $('gs').textContent = `The forecast learned from ${f.calls.toLocaleString('en')} arrivals before ${F({day: 'numeric', month: 'long', year: 'numeric'}).format(new Date(f.trained_until))} and is graded here only on container ships announced since, up to 30 days back.` + (rows.length ? ` Half of them missed their announced time by more than ${span(off[off.length >> 1])}.` : '') + ' The archive keeps only the last announced time of each ship. Earlier times that were corrected later are missing, so real uncertainty days ahead is larger than shown.';
  $('past').replaceChildren(...rows.map(r => { const t = el('tr'); t.append(...[r.s.name, r.s.port[2], T(r.s.eta), `${S(r.lo)} to ${S(r.hi)}`, T(r.s.ata), r.ok ? 'Yes' : 'No'].map(x => el('td', x))); return t; }));
}
async function positions() {
  const [l, v] = await Promise.all([get('ais/v1/locations'), get('ais/v1/vessels')]), fresh = l.features.filter(x => Date.now() - x.properties.timestampExternal < 36e5), at = new Map(fresh.map(x => [x.mmsi, x.geometry.coordinates]));
  const byImo = new Map(v.filter(x => x.imo).map(x => [x.imo, x.mmsi])); dots = [...at.values()]; fixes = {};
  for (const s of ships) { const p = at.get(byImo.get(s.imo) || s.mmsi); if (p) fixes[s.id] = p; }
  $('maplabel').textContent = `${dots.length} ships in Finnish coverage at ${F({hour: '2-digit', minute: '2-digit'}).format(new Date())}, ${Object.keys(fixes).length} of the container ships among them`; map();
}
function track(b) {
  const n = b.tanks, {engine: e, rule: r} = b.planners, pct = x => `${(100 * x).toFixed(1)}%`, when = s => S(min(s)), c = b.change;
  const rows = (id, list) => $(id).replaceChildren(...list.map(cells => { const t = el('tr'); t.append(...cells.map(x => { const [a, s] = [].concat(x), d = el('td', a); if (s) d.append(el('small', s)); return d; })); return t; }));
  $('verdict').textContent = !n ? 'No tank has been delivered yet' : !c ? `Too early to say: ${n} ${n === 1 ? 'tank' : 'tanks'} delivered so far`
    : c.high < 0 ? `The engine is ${pct(-c.value)} cheaper so far` : c.low > 0 ? `The simple rule is ${pct(c.value)} cheaper so far` : 'No clear difference so far';
  $('vs').textContent = `Running since ${T(min(b.started))}, last run ${T(min(b.updated))}. ` + (c ? `${n} tanks from ${b.ships} ships. The engine\u2019s cost against the rule is probably between ${pct(c.low)} and ${pct(c.high)}. ` : 'A verdict needs at least 100 tanks over four weeks. ')
    + (n ? `The engine was cheaper for ${b.engine_cheaper}, the rule for ${b.rule_cheaper}, and ${b.same} cost the same. ` : '') + (b.missed_hours ? `${b.missed_hours} hourly runs did not happen. Nothing was decided in those hours. ` : '') + (b.cancelled ? `${b.cancelled} tanks were dropped because their ship never came. ` : '');
  $('totals').hidden = !n; if (n) rows('tt', [['Engine', e], ['Simple rule', r]].map(([name, x]) => [name, money(x.cost), pct(x.late), x.bookings.toFixed(1)]));
  const plan = x => x ? [x.haulier, (x.collected ? 'collected ' : '') + when(x.time)] : ['Waiting', 'nothing booked'];
  $('openbox').hidden = !b.open.length; rows('to', b.open.map(t => [[t.ship, t.port], t.arrived ? [when(t.announced), 'arrived ' + when(t.arrived)] : when(t.announced), t.city, plan(t.engine), plan(t.rule)]));
  $('donebox').hidden = !b.latest.length; rows('td', b.latest.map(t => [t.ship, when(t.arrival), t.city, [money(t.engine.cost), t.engine.haulier], [money(t.rule.cost), t.rule.haulier]]));
}
function abroad(b) {
  const ports = Object.entries(b.ports), n = ports.reduce((a, [, p]) => a + p.arrivals, 0), pct = x => `${Math.round(100 * x)}%`, when = s => S(min(s));
  const rows = (id, list) => $(id).replaceChildren(...list.map(cells => { const t = el('tr'); t.append(...cells.map(x => el('td', x))); return t; }));
  const result = (c, other) => !c ? 'Too early to say' : c.high < 0 ? `Forecast ${pct(-c.value)} better` : c.low > 0 ? `${other} ${pct(c.value)} better` : 'No clear difference';
  $('av').textContent = !n ? 'No ship has arrived yet' : ports.some(([, p]) => p.change) ? ports.map(([k, p]) => `${k}: ${result(p.change, 'Announced time').toLowerCase()}`).join('. ') : `Too early to say: ${n} ${n === 1 ? 'ship has' : 'ships have'} arrived so far`;
  const lost = ports.reduce((a, [, p]) => a + Object.values(p.dropped).reduce((x, y) => x + y, 0), 0);
  $('an').textContent = `Running since ${T(min(b.started))}, last run ${T(min(b.updated))}. A verdict needs at least 200 arrivals over four weeks in a port. ` + (lost ? `${lost} ships were left out: they changed destination, were never seen at a quay, or came more than two days off. ` : '') + (b.missed_hours ? `${b.missed_hours} hourly runs did not happen. ` : '');
  $('abox').hidden = !n; rows('ta', ports.flatMap(([k, p]) => { const l = p.local; return [
    [`${k}, learned in Finland`, p.arrivals, ...(p.arrivals ? [pct(p.in_range), p.loss_forecast, `${p.loss_announced} for the announced time`] : ['', '', '']), result(p.change, 'Announced time')],
    [`${k}, with local correction`, l.arrivals, ...(l.arrivals ? [pct(l.in_range), l.loss, `${l.loss_forecast} without it`] : ['', '', '']), p.arrivals < l.starts_after ? `Starts after ${l.starts_after} arrivals` : result(l.change, 'Without it')]]; }));
  const next = ports.flatMap(([k, p]) => p.next.map(s => [s.ship, k, when(s.announced), `${when(s.low)} to ${when(s.high)}`])), last = ports.flatMap(([k, p]) => p.latest.map(s => [s.ship, k, when(s.announced), `${when(s.p10)} to ${when(s.p90)}`, when(s.arrived), s.in_range === '1' ? 'Yes' : 'No']));
  $('anext').hidden = !next.length; rows('tn', next); $('alast').hidden = !last.length; rows('tl', last);
}
async function start() {
  f = await (await fetch('forecast.json')).json();
  $('city').replaceChildren(...Object.keys(f.cities).sort().map(c => el('option', c))); $('city').value = 'Tampere';
  $('city').onchange = $('slack').oninput = $('own').onchange = plan;
  const now = Date.now(), calls = read((await get(`port-call/v1/port-calls?vesselTypeCode=50&etaFrom=${iso(now - 30 * DAY)}&etaTo=${iso(now + 7 * DAY)}&from=${iso(now - 120 * DAY)}`)).portCalls);
  ships = calls.filter(s => !s.ata && s.eta > now / 6e4 - 1440).sort((a, b) => a.eta - b.eta); sel = ships.find(s => s.eta > now / 6e4 + 1500) || ships[0] || null;
  list(); plan(); grade(calls); map();
  await positions().catch(() => { $('maplabel').textContent = 'Live positions are not available right now'; });
  setInterval(() => { list(); positions().catch(() => {}); }, 120000);
}
let rs; onresize = () => { clearTimeout(rs); rs = setTimeout(() => { if (f) { map(); plan(); } }, 150); };
matchMedia('(prefers-color-scheme:dark)').onchange = () => { if (f) { map(); plan(); } };
fetch('https://raw.githubusercontent.com/Siva-Charan-Dev/fleettwin/ship-times/track/scoreboard.json').then(r => { if (!r.ok) throw Error(r.status); return r.json(); }).then(track)
  .catch(() => { $('verdict').textContent = 'The track record is not available right now'; });
fetch('https://raw.githubusercontent.com/Siva-Charan-Dev/fleettwin/port-times/scoreboard.json').then(r => { if (!r.ok) throw Error(r.status); return r.json(); }).then(abroad)
  .catch(() => { $('av').textContent = 'The port test is not available right now'; });
start().catch(() => { $('when').textContent = 'The live ship feed is not answering. Please reload in a minute.'; $('score').textContent = 'Not available right now'; });
