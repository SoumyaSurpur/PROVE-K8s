"""Online early-warning predictor: short-window linear trend + split-conformal margin.
Calibrated LIVE on the system's own healthy warm-up (no offline training data needed).
Series kinds: mem (MB), cpu (cores used), lat (ms). Alarm = upper bound at horizon >= threshold, twice in a row."""
import math, collections

def conformal_q(vals, alpha):
    s = sorted(vals); k = min(len(s), max(1, math.ceil((len(s) + 1) * (1 - alpha)))); return s[k - 1]

def ols_forecast(ys, h):
    n = len(ys); xs = range(n); xb = (n - 1) / 2; yb = sum(ys) / n
    den = sum((x - xb) ** 2 for x in xs) or 1.0
    slope = sum((x - xb) * (y - yb) for x, y in zip(xs, ys)) / den
    return ys[-1] + slope * h, slope          # extrapolate from the last point

class Predictor:
    def __init__(self, cfg, thresholds):
        self.cfg, self.thr = cfg, thresholds   # thresholds: {"mem": MB, "cpu": cores, "lat": ms}
        self.hist = collections.defaultdict(lambda: collections.deque(maxlen=cfg["window"]))
        self.pending = collections.defaultdict(collections.deque)   # (due_tick, forecast) per series
        self.resid = {k: [] for k in thresholds}; self.tick = 0; self.hits = collections.defaultdict(int)
        self.calibrating = True; self.max_ratio = 0.0     # worst forecast-upper / threshold across series (1.0 = alarm level)

    def margin(self, kind):
        floor = self.cfg["margin_floor"] * self.thr[kind]
        if len(self.resid[kind]) < self.cfg["min_residuals"]: return None
        return max(conformal_q(self.resid[kind], self.cfg["alpha"]), floor)

    @property
    def ready(self): return all(self.margin(k) is not None for k in self.thr)

    def update(self, values):
        """values: {series_name: (kind, value)}. Returns list of alarms for this tick."""
        self.tick += 1; alarms = []; H = self.cfg["horizon_ticks"]; ratios = []
        values = {name: (kind, v) for name, (kind, v) in values.items()
                  if kind in self.thr and isinstance(v, (int, float)) and math.isfinite(v) and v >= 0}
        for name, (kind, v) in values.items():
            h = self.hist[name]; h.append(v)
            q = self.pending[name]
            while q and q[0][0] <= self.tick:            # forecast made H ticks ago now has ground truth
                due, f, healthy = q.popleft()
                if due == self.tick and healthy and self.calibrating: self.resid[kind].append(abs(v - f))
            if len(h) < self.cfg["window"]: continue
            f, slope = ols_forecast(list(h), H)
            healthy_now = v < 0.6 * self.thr[kind]
            q.append((self.tick + H, f, healthy_now))
            m = self.margin(kind)
            if m is None: continue
            upper = f + m; ratios.append(max(upper, 0.0) / self.thr[kind]); trip = upper >= self.thr[kind] and slope > 0

            if kind in ("cpu", "lat"):
                recent = list(h)[-5:]
                threshold = self.thr[kind]

                rising = sum(
                    b > a for a, b in zip(recent, recent[1:])
                )

                meaningful_growth = (
                    recent[-1] - recent[0]
                    >= 0.10 * threshold
                )

                sustained = (
                    rising >= 3 and meaningful_growth
                )

                forecast_support = f >= 0.80 * threshold

                trip = (
                    v >= threshold
                    or (
                        trip
                        and sustained
                        and forecast_support
                    )
                )

            self.hits[name] = self.hits[name] + 1 if trip else 0
            if (
                self.hits[name] >= self.cfg["alarm_hits"]
                or (kind in ("cpu", "lat") and v >= self.thr[kind])
            ):
                eta = (self.thr[kind] - v) / (slope / self.cfg["tick_s"]) if slope > 0 else None
                alarms.append({"series": name, "kind": kind, "current": round(v, 3), "forecast": round(f, 3),
                               "upper": round(upper, 3), "threshold": round(self.thr[kind], 3),
                               "eta_s": None if eta is None else round(max(eta, 0), 1), "margin": round(m, 3)})
        for name in list(self.hist):                      # forget pods that no longer exist
            if name not in values: self.hist.pop(name, None); self.pending.pop(name, None); self.hits.pop(name, None)
        self.max_ratio = max(ratios) if ratios else 0.0
        if self.ready: self.calibrating = False
        return alarms

    def clear(self):
        self.hits.clear()

    def reset_series(self, name):
        """Discard all forecast state for a pod incarnation or an invalid sample."""
        for key in (name, "mem:" + name, "cpu:" + name):
            self.hist.pop(key, None); self.pending.pop(key, None); self.hits.pop(key, None)
