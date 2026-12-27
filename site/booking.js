// The booking calculation for one tank. Same formulas as src/fleettwin/booking.py; tests/test_site.py holds
// both to the same numbers. Times are minutes since 1970.
const HOUR = 60, GRID = [0, .1, .25, .5, .75, .9, .98, 1], U = Array.from({length: 24}, (_, i) => (i + .5) / 24);
const mean = a => a.reduce((s, x) => s + x, 0) / a.length;
function interp(x, xs, ys) {
  if (x <= xs[0]) return ys[0];
  for (let i = 1; i < xs.length; i++) if (x <= xs[i]) return xs[i] === xs[i - 1] ? ys[i] : ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1]);
  return ys[ys.length - 1];
}
const errors = (f, eta, said) => f.errors[f.notice_hours.filter(h => (eta - said) / 60 >= h).length];
function futures(q, eta, now) {
  const lo = Math.max(1, q[1] - q[0]), hi = Math.max(1, q[4] - q[3]);
  const v = [q[0] - 1.5 * lo, ...q, q[4] + 1.5 * hi, q[4] + 5 * hi].map(x => eta + x), past = interp(now, v, GRID);
  return U.map(u => Math.max(now + 15, interp(past + u * (1 - past), GRID, v)));
}
function crow(a, b) {
  const r = Math.PI / 180, p = a[0] * r, q = b[0] * r, h = Math.sin((q - p) / 2) ** 2 + Math.cos(p) * Math.cos(q) * Math.sin((b[1] - a[1]) * r / 2) ** 2;
  return 12742 * Math.asin(Math.min(1, Math.sqrt(h)));
}
const trip = (port, city) => { const km = 1.3 * Math.max(8, crow(port, city)); return {km: Math.round(km), drive: km / 65 * 60 + (km > 290 ? 45 : 0) + 45}; };
function booking(f, tank, arrivals, now) {
  const ready = arrivals.map(a => a + f.handling), price = h => h.fixed + h.per_km * tank.km;
  const late = p => mean(f.drive.map(d => { const x = p + tank.drive * d - tank.due; return x > 0 ? f.late_once + f.late_hour * x / HOUR : 0; }));
  const after = h => ready.map(r => price(h) + late(Math.max(r, r - f.handling + h.notice)));
  const spots = f.hauliers.filter(h => h.trucks >= f.plenty).map(after), rescue = ready.map((_, i) => Math.min(...spots.map(s => s[i])));
  const last = Math.ceil(Math.max(...ready, tank.due) / HOUR) + 24;
  return f.hauliers.map(h => {
    const slots = [];
    for (let s = Math.ceil((now + h.notice) / HOUR); s <= last; s++) {
      const slot = s * HOUR;
      slots.push([slot, mean(ready.map((r, i) => {
        const wait = Math.max(0, r - slot);
        return wait <= h.max_wait ? price(h) + h.wait_hour * Math.max(0, wait - h.free_wait) / HOUR + late(Math.max(r, slot)) : h.wasted * price(h) + rescue[i];
      }))]);
    }
    return {h, price: price(h), slots, best: slots.reduce((a, b) => b[1] < a[1] - 1e-9 ? b : a, [0, Infinity]), later: mean(after(h))};
  });
}
