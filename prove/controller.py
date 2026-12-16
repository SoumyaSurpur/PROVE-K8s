"""Real-time loop: Watch -> Predict -> LLM agent -> Gate -> Act -> SPRT verify -> undo/replan -> Learn."""
import json, os, statistics, threading, time, collections, math
from .predictor import Predictor
from .agent import run_agent
from .verify import RecoverySPRT
from .llm import LLMError
from .retrieval import RunbookRetriever

class Controller:
    def __init__(self, cluster, llm, cfg, mode="prove", say=print, rag_enabled=True):
        self.c, self.llm, self.cfg, self.mode, self.say = cluster, llm, cfg, mode, say   # mode: prove | reactive | off
        self.thr = {"mem": cfg["mem_alarm_frac"] * cfg["mem_limit_mb"], "cpu": cfg["cpu_alarm_frac"] * cfg["cpu_limit"], "lat": cfg["slo_ms"]}
        self.pred = Predictor(cfg, self.thr)
        self.lock = threading.Lock(); self.ticks = collections.deque(maxlen=900); self.n = 0
        self.events = []; self.incidents = []; self.status = "warming up"; self.busy = False
        self.prev_cpu = {}; self.pod_restarts = {}; self.missing_ticks = collections.defaultdict(int); self.known_pods = set()
        self.monitoring_blind_ticks = cfg.get("monitoring_blind_ticks", 3)
        self.metric_health = {"last_scrape_at": None, "scrape_age_s": None, "scrape_failures": 0,
                              "stale_pods": [], "blind_pods": [], "fresh_pods": 0}
        self.stop = False; self.last_action = {}; self.alarm_q = []; self.needs_human = False; self.handoff = None; self.awaiting_record = None
        self.rag_enabled = rag_enabled
        self.retriever = RunbookRetriever(os.path.join(os.path.dirname(__file__), "..", "runbooks"))
        self.rollout = {"revision": None, "previous_revision": None, "change_observed_at": None, "last_checked_at": None}
        self.warm_stress = []; self.sprt_params = None; self.warm_signals = collections.defaultdict(list)
        os.makedirs(cfg["state_dir"], exist_ok=True)
        self.inc_path = os.path.join(cfg["state_dir"], "incidents.jsonl")
        self.pending_path = os.path.join(cfg["state_dir"], "incident_pending.json")
        self.review_path = os.path.join(
            cfg["state_dir"], "human_review.json"
        )
        self._recover_pending()
        self._load_human_review()

    # ---------------------------------------------------------------- watch
    def log(self, kind, msg, **kw):
        e = {"t": round(time.time(), 1), "kind": kind, "msg": msg, **kw}; self.events.append(e); self.say(f"[{kind}] {msg}")

    def _persist_pending(self, data):
        tmp = self.pending_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, default=str); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, self.pending_path)

    def _append_incident(self, rec):
        with open(self.inc_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n"); f.flush(); os.fsync(f.fileno())

    def _recover_pending(self):
        if not os.path.exists(self.pending_path): return
        try:
            with open(self.pending_path, encoding="utf-8") as f: pending = json.load(f)
            outcome = "escalated: controller restarted during incident; human review required"
            result = None
            if pending.get("snapshot") is not None:
                result = self.c.restore(pending["snapshot"])
                outcome = "reconciled: unfinished action restored to snapshot; human review required"
            rec = {"incident_id": pending.get("incident_id"), "t_alarm": pending.get("t_alarm", time.time()),
                   "alarm": pending.get("alarm"), "attempts": pending.get("attempts", []), "outcome": outcome,
                   "reconciliation": result, "t_end": time.time()}
            self._append_incident(rec); os.remove(self.pending_path)
            self.log("reconcile", outcome)
        except Exception as e:
            self.log("escalate", f"unfinished incident reconciliation failed: {e}; inspect pending state at {self.pending_path}")
    def scrape(self):
        now = time.time(); failures = 0
        try: pods = self.c.pods()
        except Exception as e:
            blind = []
            for name in list(self.known_pods):
                self.missing_ticks[name] += 1
                if self.missing_ticks[name] >= self.monitoring_blind_ticks:
                    blind.append(name)
                    if self.missing_ticks[name] == self.monitoring_blind_ticks:
                        self.log("monitoring_blind", f"pod inventory unavailable; no fresh metrics for {name}")
            self.metric_health.update(last_scrape_at=now, scrape_age_s=0.0, scrape_failures=self.metric_health["scrape_failures"] + 1,
                                      stale_pods=sorted(self.known_pods), blind_pods=blind, fresh_pods=0)
            self.log("monitoring_blind", f"pod inventory scrape failed: {e}")
            return [], {}
        per = {}; stale = []; blind = []; fresh = 0
        current_names = {p["name"] for p in pods}
        self.known_pods = current_names
        for old in set(self.prev_cpu) - current_names:
            self.prev_cpu.pop(old, None); self.pod_restarts.pop(old, None); self.missing_ticks.pop(old, None); self.pred.reset_series(old)
        for p in pods:
            name = p["name"]
            if not p["ready"]:
                self.missing_ticks[name] += 1; stale.append(name)
            else:
                try:
                    m = self.c.metrics(name); ts = float(m["ts"]); received_at = time.time()
                    if not math.isfinite(ts) or ts > received_at + self.cfg["tick_s"] or received_at - ts > self.cfg["metric_stale_ticks"] * self.cfg["tick_s"]:
                        raise ValueError("sample timestamp is invalid, future-dated, or stale")
                    fields = {k: float(m[k]) for k in ("mem_mb", "cpu_s", "p95_ms", "rps", "err_rate")}
                    if any(not math.isfinite(v) or v < 0 for v in fields.values()) or fields["err_rate"] > 1:
                        raise ValueError("sample contains a missing, negative, or non-finite metric")
                    if self.pod_restarts.get(name) != p.get("restarts", 0):
                        self.prev_cpu.pop(name, None); self.pred.reset_series(name)
                        self.pod_restarts[name] = p.get("restarts", 0)
                    prev = self.prev_cpu.get(name); cpu = None
                    if prev and ts > prev[1] and fields["cpu_s"] >= prev[0]: cpu = (fields["cpu_s"] - prev[0]) / (ts - prev[1])
                    # Counter decreases indicate a process reset even if restartCount lagged.
                    if prev and fields["cpu_s"] < prev[0]: self.pred.reset_series(name)
                    self.prev_cpu[name] = (fields["cpu_s"], ts); self.missing_ticks[name] = 0; fresh += 1
                    per[name] = {"mem_mb": round(fields["mem_mb"], 1), "cpu": None if cpu is None else round(cpu, 3), "p95_ms": round(fields["p95_ms"], 1),
                                 "rps": round(fields["rps"], 2), "err": round(fields["err_rate"], 3), "restarts": p["restarts"], "sample_ts": ts, "sample_age_s": round(max(0, received_at-ts), 2)}
                except Exception as e:
                    failures += 1; self.missing_ticks[name] += 1; stale.append(name)
                    self.prev_cpu.pop(name, None); self.pred.reset_series(name)
                    self.log("scrape", f"metrics unavailable for {name}: {e}")
            if self.missing_ticks[name] >= self.monitoring_blind_ticks:
                blind.append(name)
                if self.missing_ticks[name] == self.monitoring_blind_ticks:
                    self.log("monitoring_blind", f"no fresh metrics for {name} over {self.missing_ticks[name]} ticks")
        self.metric_health = {"last_scrape_at": time.time(), "scrape_age_s": 0.0, "scrape_failures": self.metric_health["scrape_failures"] + failures,
                              "stale_pods": sorted(set(stale)), "blind_pods": blind, "fresh_pods": fresh}
        return pods, per

    def observe_deployment(self):
        if self.c is None: return
        try: dep = self.c.deployment()
        except Exception: return
        now = time.time(); revision = dep.get("revision")
        if self.rollout["revision"] is None:
            self.rollout["revision"] = revision
        elif revision != self.rollout["revision"]:
            self.rollout["previous_revision"] = self.rollout["revision"]
            self.rollout["revision"] = revision
            self.rollout["change_observed_at"] = now
        self.rollout["last_checked_at"] = now

    @staticmethod
    def _slope_per_minute(rows, pod, metric):
        points = [(float(t["t"]), float(t["pods"][pod][metric])) for t in rows
                  if pod in t.get("pods", {}) and t["pods"][pod].get(metric) is not None]
        if len(points) < 2: return None
        origin = points[0][0]; xs = [p[0] - origin for p in points]; ys = [p[1] for p in points]
        xb = sum(xs) / len(xs); yb = sum(ys) / len(ys)
        den = sum((x - xb) ** 2 for x in xs)
        if not den: return None
        return (sum((x - xb) * (y - yb) for x, y in zip(xs, ys)) / den) * 60

    def evidence_summary(self, alarm):
        """Build a compact, sanitized, explicitly untrusted live evidence snapshot."""
        from .retrieval import sanitize_untrusted
        self.observe_deployment()
        with self.lock: history = list(self.ticks)[-12:]
        latest = history[-1] if history else {}
        pods = latest.get("pods", {}); rows = []
        for name, p in sorted(pods.items()):
            rows.append({"pod": sanitize_untrusted(name, 120), "memory_mb": p.get("mem_mb"),
                         "memory_slope_mb_min": self._slope_per_minute(history, name, "mem_mb"),
                         "cpu_cores": p.get("cpu"), "p95_ms": p.get("p95_ms"),
                         "error_rate": p.get("err"), "restarts": p.get("restarts"),
                         "sample_age_s": p.get("sample_age_s")})
        differences = []
        for field in ("memory_mb", "cpu_cores", "p95_ms", "error_rate"):
            vals = [(r["pod"], r[field]) for r in rows if isinstance(r.get(field), (int, float))]
            if len(vals) < 2: continue
            med = statistics.median(v for _, v in vals)
            if field == "memory_mb": outliers = [n for n, v in vals if v > max(med * 1.5, med + 5)]
            elif field == "cpu_cores": outliers = [n for n, v in vals if v > max(med * 1.8, 0.5 * self.cfg["cpu_limit"])]
            elif field == "p95_ms": outliers = [n for n, v in vals if v > max(med * 1.8, med + 25)]
            else: outliers = [n for n, v in vals if v > max(med * 2.0, med + 0.05)]
            differences.append({"metric": field, "median": med, "outlier_pods": outliers})
        recent_events = []
        if self.c is not None:
            try:
                for e in self.c.events(8)[-8:]:
                    recent_events.append({"reason": sanitize_untrusted(e.get("reason", ""), 80),
                                          "object": sanitize_untrusted(e.get("object", ""), 120),
                                          "message": sanitize_untrusted(e.get("message", ""), 240),
                                          "timestamp": sanitize_untrusted(str(e.get("timestamp") or ""), 80),
                                          "age_s": e.get("age_s"),
                                          "current_object": e.get("current_object"),
                                          "freshness": sanitize_untrusted(e.get("freshness", "unknown"), 80)})
            except Exception: pass
        rollout = dict(self.rollout)
        rollout["change_age_s"] = None if rollout["change_observed_at"] is None else max(0, round(time.time() - rollout["change_observed_at"], 1))
        rollout["change_time_source"] = "controller observation; approximate"
        alarm_fields = {k: alarm.get(k) for k in ("kind", "series", "current", "forecast", "upper", "threshold", "eta_s")}
        return {"format": "per-pod table with rows and outlier comparisons", "alarm_forecast": alarm_fields, "pod_table": rows, "pod_differences": differences,
                "recent_events": recent_events, "rollout": rollout}
    def tick(self):
        pods, per = self.scrape(); cfg = self.cfg
        if self.n % 5 == 0: self.observe_deployment()
        expected_replicas = None
        if self.busy:
            try:
                expected_replicas = self.c.deployment()["replicas"]
            except Exception:
                pass
        lat_values = [v["p95_ms"] for v in per.values() if v["rps"] > 0.3]
        lat = max(lat_values) if lat_values else None
        err = max([v["err"] for v in per.values()] or [0.0]); rps = sum(v["rps"] for v in per.values())
        stress_values = ([lat / cfg["slo_ms"]] if lat is not None else []) + [v["mem_mb"] / cfg["mem_limit_mb"] for v in per.values()] + [(v["cpu"] or 0) / cfg["cpu_limit"] for v in per.values()]
        stress = max(stress_values) if stress_values else None
        violation = lat is not None and lat > cfg["slo_ms"] or err > 0.05 or any(not p["ready"] for p in pods) or bool(self.metric_health["blind_pods"]) or any(v["mem_mb"] > 0.98 * cfg["mem_limit_mb"] for v in per.values())
        vals = {"lat": ("lat", lat)} if lat is not None else {}
        for k, v in per.items():
            vals["mem:" + k] = ("mem", v["mem_mb"])
            if v["cpu"] is not None: vals["cpu:" + k] = ("cpu", v["cpu"])
        alarms = self.pred.update(vals)
        stress = max(stress, self.pred.max_ratio) if per else None   # missing metrics never become healthy evidence
        if self.mode == "reactive":      # same LLM, but only triggers once the threshold has actually been crossed
            alarms = [{"series": k, "kind": kd, "current": round(v, 3), "threshold": round(self.thr[kd], 3), "eta_s": 0, "forecast": None, "upper": None}
                      for k, (kd, v) in vals.items() if v is not None and v >= self.thr[kd]]
        if stress is not None and not self.pred.calibrating and not self.busy and self.sprt_params is None and len(self.warm_stress) >= 15:
            self.sprt_params = (statistics.mean(self.warm_stress[-30:]), statistics.pstdev(self.warm_stress[-30:]))
        if stress is not None and (self.pred.calibrating or self.sprt_params is None): self.warm_stress.append(stress)
        if stress is not None and not violation and not self.busy:
            signal_values = {"lat": lat}
            for name, v in per.items():
                signal_values["mem:" + name] = v["mem_mb"]
                if v["cpu"] is not None: signal_values["cpu:" + name] = v["cpu"]
            for series, value in signal_values.items():
                kind = series.split(":", 1)[0]
                if value is not None and value < 0.6 * self.thr[kind]:
                    self.warm_signals[series].append(value / self.thr[kind])
                    del self.warm_signals[series][:-500]
        with self.lock:
            self.n += 1
            ready = sum(p["ready"] for p in pods)
            self.ticks.append({"t": round(time.time(), 1), "lat": lat, "rps": round(rps, 1), "err": err if per else None,
                               "stress": None if stress is None else round(stress, 3), "violation": violation,
                               "pods": per, "ready": ready,
                               "expected_replicas": expected_replicas,
                               "inventory_count": len(pods),
                               "restart_counters": {
                                   p["name"]: p.get("restarts", 0)
                                   for p in pods
                               },
                               "bad_release": any(p.get("bad_release") for p in pods), "readiness_ok": bool(pods) and ready == len(pods), "alarm": bool(alarms),
                               "active_alarms": [dict(a) for a in alarms]})
        if alarms and not self.busy and self.mode != "off" and not self.pred.calibrating:
            if self.needs_human:
                self.log("handoff_monitor", f"observed {len(alarms)} alarm(s) while incident {self.handoff} awaits review; actions paused")
            else:
                self.alarm_q.append(sorted(alarms, key=lambda a: (a["eta_s"] is None, a["eta_s"] or 0))[0])
        return alarms
    def monitor(self):
        while not self.stop:
            t0 = time.time()
            try: self.tick()
            except Exception as e: self.log("warn", f"tick failed: {e}")
            time.sleep(max(0, self.cfg["tick_s"] - (time.time() - t0)))
    def wait_ticks(self, k):
        target = self.n + k
        while self.n < target and not self.stop: time.sleep(0.2)

    # ---------------------------------------------------------------- tools offered to the LLM (read only)
    def tools(self):
        c = self.c
        def metrics(_):
            with self.lock: last = self.ticks[-1] if self.ticks else {}
            return {"pods": last.get("pods", {}), "service_p95_ms": last.get("lat"), "service_error_rate": last.get("err"), "slo_p95_ms": self.cfg["slo_ms"],
                    "mem_limit_mb": self.cfg["mem_limit_mb"], "cpu_limit_cores": self.cfg["cpu_limit"]}

        def history(args):
            from .retrieval import sanitize_untrusted
            allowed = {"mem_mb": "mem_mb", "cpu": "cpu", "p95_ms": "p95_ms", "err": "err", "rps": "rps"}
            if not isinstance(args, dict) or set(args) != {"pod", "metric", "minutes"}:
                raise ValueError("history requires exactly pod, metric, and minutes")
            pod, metric, minutes = args["pod"], args["metric"], args["minutes"]
            if not isinstance(pod, str) or not pod or sanitize_untrusted(pod, 120) != pod:
                raise ValueError("invalid pod name")
            if not isinstance(metric, str) or metric not in allowed: raise ValueError("unknown history metric")
            if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not math.isfinite(minutes) or minutes <= 0:
                raise ValueError("minutes must be a positive number")
            window_s = min(float(minutes), 10.0) * 60.0
            now = time.time()
            with self.lock:
                ticks = list(self.ticks)
                known = set(self.known_pods) | {name for tick in ticks for name in tick.get("pods", {})}
            if pod not in known: raise ValueError("unknown pod")
            cutoff = now - window_s
            values = []
            for tick in ticks:
                stamp = tick.get("t")
                row = tick.get("pods", {}).get(pod, {})
                value = row.get(allowed[metric])
                if isinstance(stamp, (int, float)) and cutoff <= stamp <= now and isinstance(value, (int, float)) and math.isfinite(value):
                    values.append((float(stamp), float(value)))
            values.sort(key=lambda p: p[0])
            if values:
                xs = [x[0] - values[0][0] for x in values]; ys = [x[1] for x in values]
                xb = sum(xs) / len(xs); yb = sum(ys) / len(ys); den = sum((x - xb) ** 2 for x in xs)
                slope = None if den == 0 else sum((x - xb) * (y - yb) for x, y in zip(xs, ys)) / den * 60.0
                sampled = values
                if len(values) > 12:
                    last = len(values) - 1
                    sampled = [values[int(i * last / 11)] for i in range(12)]
                return {"start": values[0][0], "end": values[-1][0], "min": round(min(ys), 4), "max": round(max(ys), 4),
                        "slope_per_minute": None if slope is None else round(slope, 4),
                        "points": [[round(t, 2), round(v, 4)] for t, v in sampled]}
            return {"start": None, "end": None, "min": None, "max": None, "slope_per_minute": None, "points": []}
        return {"pods": lambda a: c.pods(), "metrics": metrics, "events": lambda a: c.events(),
                "deployment": lambda a: c.deployment(),
                "logs": lambda a: c.logs(str(a.get("pod", "")), 15) if a.get("pod") in {p["name"] for p in c.pods()} else "unknown pod",
                "history": history}

    # ---------------------------------------------------------------- gate / act / undo
    def _predictive_rollback_evidence(self, changed):
        with self.lock:
            history = list(self.ticks)[-20:]

        now = time.time()
        threshold = self.cfg["slo_ms"]
        max_gap = self.cfg["tick_s"] * 3
        horizon = self.cfg["horizon_ticks"] * self.cfg["tick_s"]

        points = []

        for tick in reversed(history):
            stamp = tick.get("t")
            lat = tick.get("lat")

            if stamp is None or stamp < changed:
                break

            if not 0 <= now - stamp <= 40:
                break

            if lat is None or not math.isfinite(lat) or lat < 0:
                break

            if tick.get("readiness_ok") is not True:
                break

            if not tick.get("pods"):
                break

            if any(
                pod.get("sample_age_s") is None
                or not 0 <= pod["sample_age_s"] <= max_gap
                for pod in tick["pods"].values()
            ):
                break

            if points and not 0 < points[-1][0] - stamp <= max_gap:
                break

            points.append((stamp, lat))

        points.reverse()

        if len(points) < 5:
            return False, "insufficient fresh post-rollout trend"

        if now - points[-1][0] > max_gap:
            return False, "stale latency trend"

        duration = points[-1][0] - points[0][0]

        if duration < 8:
            return False, "latency trend duration too short"

        values = [v for _, v in points]
        current = values[-1]

        if not 0.5 * threshold <= current < threshold:
            return False, "latency outside preventive rollback range"

        growth = current - values[0]

        if growth < 0.10 * threshold:
            return False, "insufficient latency growth"

        rising = sum(
            b > a for a, b in zip(values, values[1:])
        )

        if rising / (len(values) - 1) < 0.70:
            return False, "latency increase is not sustained"

        alarms = history[-1].get("active_alarms", [])

        for alarm in alarms:
            if alarm.get("kind") != "lat":
                continue

            eta = alarm.get("eta_s")
            forecast = alarm.get("forecast")
            upper = alarm.get("upper")

            if not all(
                isinstance(v, (int, float)) and math.isfinite(v)
                for v in (eta, forecast, upper)
            ):
                continue

            if abs(alarm.get("current", -1000) - current) > 1:
                continue

            if (
                0 < eta <= horizon
                and forecast >= threshold
                and upper >= threshold
            ):
                return True, "sustained post-rollout latency with predicted SLO breach"

        return False, "no current predictive latency alarm"

    def _rollback_evidence(self, dep):
        self.observe_deployment()

        with self.lock:
            history = list(self.ticks)[-3:]

        if len(history) < 3:
            return False, "insufficient monitoring history"

        now = time.time()
        max_age = self.cfg["tick_s"] * 3

        if not 0 <= now - history[-1]["t"] <= max_age:
            return False, "monitoring evidence is stale"

        changed = self.rollout.get("change_observed_at")
        previous = self.rollout.get("previous_revision")
        current = dep.get("revision")

        if previous is None or changed is None:
            return False, "no observed deployment revision change"

        if current != self.rollout.get("revision"):
            return False, "deployment revision evidence mismatch"

        if previous == current:
            return False, "no distinct previous revision"

        if not 0 <= now - changed <= 300:
            return False, "no recent deployment revision change"

        degraded = 0

        for tick in history:
            if tick["t"] < changed:
                continue

            lat = tick.get("lat")
            err = tick.get("err")
            readiness = tick.get("readiness_ok")

            if (
                (lat is not None and lat > self.cfg["slo_ms"])
                or (err is not None and err > 0.05)
                or readiness is False
            ):
                degraded += 1

        if degraded < 2:
            return self._predictive_rollback_evidence(changed)

        return True, "recent rollout with current degradation"

    def _resource_evidence(self, a, dep):
        with self.lock:
            history = list(self.ticks)[-5:]

        if len(history) < 3:
            return False, "insufficient resource history"

        now = time.time()
        max_age = self.cfg["tick_s"] * 3

        latest = history[-1]

        if not 0 <= now - latest["t"] <= max_age:
            return False, "stale resource evidence"

        pods = latest.get("pods", {})

        if not pods:
            return False, "no current pod metrics"

        def predictive_memory_pressure(name):
            limit = self.cfg["mem_limit_mb"]
            threshold = self.thr["mem"]

            with self.lock:
                recent = list(self.ticks)[-20:]

            points = []

            for tick in reversed(recent):
                stamp = tick.get("t")
                row = tick.get("pods", {}).get(name, {})
                value = row.get("mem_mb")

                if stamp is None or not 0 <= now - stamp <= 30:
                    break

                if value is None or not math.isfinite(value):
                    break

                if row.get("sample_age_s", 0) > max_age:
                    break

                if points:
                    newer_stamp, newer_value = points[-1]

                    if newer_stamp - stamp > max_age:
                        break

                    if newer_value < value - 0.05 * limit:
                        break

                points.append((stamp, value))

            points.reverse()

            if len(points) < 5:
                return False

            duration = points[-1][0] - points[0][0]

            if duration < 8:
                return False

            values = [v for _, v in points]
            growth = values[-1] - values[0]

            rising = sum(
                b > a for a, b in zip(values, values[1:])
            )

            if rising < math.ceil(0.70 * (len(values) - 1)):
                return False

            if growth < 0.10 * limit:
                return False

            if values[-1] < 0.50 * limit:
                return False

            slope = growth / duration

            if slope <= 0:
                return False

            eta = max(0, (threshold - values[-1]) / slope)

            return eta <= (
                self.cfg["horizon_ticks"] * self.cfg["tick_s"]
            )

        def sustained_pressure(name, metric, limit):
            values = [
                t.get("pods", {}).get(name, {}).get(metric)
                for t in history
            ]

            if any(v is None for v in values):
                return False

            if values[-1] >= 0.90 * limit:
                return True

            rising = sum(
                b > a for a, b in zip(values, values[1:])
            )

            return (
                rising >= 3
                and values[-1] >= 0.60 * limit
                and values[-1] - values[0] >= 0.10 * limit
            )

        if a["type"] == "restart_pod":
            name = a["pod"]
            row = pods.get(name)

            if row is None:
                return False, "target pod metrics unavailable"

            if sustained_pressure(
                name, "mem_mb", self.cfg["mem_limit_mb"]
            ):
                return True, "pod memory pressure"

            if predictive_memory_pressure(name):
                return True, "sustained predictive memory pressure"

            if sustained_pressure(
                name, "cpu", self.cfg["cpu_limit"]
            ):
                return True, "pod CPU pressure"

            recent = history[-3:]

            failures = sum(
                (
                    t.get("pods", {}).get(name, {}).get("err")
                    or 0
                ) > 0.05
                for t in recent
            )

            if failures >= 2:
                return True, "sustained pod errors"

            return False, "no supported pod-specific degradation"

        if a["type"] == "scale_up":
            if len(pods) != dep["replicas"]:
                return False, "incomplete replica metrics"

            pressured = sum(
                sustained_pressure(
                    name, "cpu", self.cfg["cpu_limit"]
                )
                for name in pods
            )

            if pressured >= max(2, math.ceil(len(pods) / 2)):
                return True, "distributed CPU pressure"

            recent = history[-3:]

            high_latency = sum(
                t.get("lat") is not None
                and t["lat"] > self.cfg["slo_ms"]
                for t in recent
            )

            cpu_values = [
                row.get("cpu") for row in pods.values()
            ]

            if all(v is not None for v in cpu_values):
                average_cpu = sum(cpu_values) / len(cpu_values)

                if (
                    high_latency >= 2
                    and average_cpu >= 0.60 * self.cfg["cpu_limit"]
                ):
                    return True, "latency and distributed resource pressure"

            return False, "insufficient evidence for scaling"

        return False, "unsupported resource action"

    def gate(self, a):
        if a["type"] == "none": return False, "agent chose no action"
        pods = {p["name"] for p in self.c.pods()}; dep = self.c.deployment()
        if a["type"] == "restart_pod" and a["pod"] not in pods: return False, "unknown pod"
        if a["type"] == "scale_up":
            if dep["replicas"] + 1 > self.cfg["max_replicas"]: return False, "replica maximum reached"
            a["replicas"] = dep["replicas"] + 1
        if a["type"] in ("restart_pod", "scale_up"):
            allowed, reason = self._resource_evidence(a, dep)
            if not allowed:
                return False, reason

        if a["type"] == "rollback":
            allowed, reason = self._rollback_evidence(dep)
            if not allowed:
                return False, reason

        key = (a["type"], a.get("pod"))
        if time.time() - self.last_action.get(key, 0) < self.cfg["cooldown_s"]: return False, "cooldown active"
        try: self.c.dry_run(a)
        except Exception as e: return False, f"dry-run failed: {e}"
        return True, "ok"
    def act(self, a, snap):
        if a["type"] == "restart_pod": self.c.restart_pod(a["pod"])
        elif a["type"] == "scale_up": self.c.scale_to(a["replicas"])
        elif a["type"] == "rollback":
            if "target_revision" in a:
                self.c.rollback(revision=a["target_revision"])
            else:
                self.c.rollback()
        self.last_action[(a["type"], a.get("pod"))] = time.time()
    def undo(self, a, snap):
        result = self.c.restore(snap)
        if not result.get("verified"):
            raise RuntimeError("cluster restore did not verify against its pre-action snapshot")
        if a["type"] == "restart_pod" and result.get("pod_set_changed"):
            raise RuntimeError("restart_pod cannot recreate the original pod identity; declarative state restored, human review required")
        return result
    def _ongoing_memory_growth(self, name):
        with self.lock:
            history = list(self.ticks)[-16:]

        now = time.time()
        limit = self.cfg["mem_limit_mb"]
        max_gap = self.cfg["tick_s"] * 3
        points = []

        for tick in reversed(history):
            stamp = tick.get("t")
            row = tick.get("pods", {}).get(name, {})
            value = row.get("mem_mb")

            if stamp is None or not 0 <= now - stamp <= 30:
                break

            if value is None or not math.isfinite(value):
                break

            if row.get("sample_age_s", 0) > max_gap:
                break

            if points:
                newer_stamp, newer_value = points[-1]

                if newer_stamp - stamp > max_gap:
                    break

                if newer_value < value - 0.05 * limit:
                    break

            points.append((stamp, value))

        points.reverse()

        if len(points) < 5:
            return False

        duration = points[-1][0] - points[0][0]

        if duration < 8:
            return False

        values = [v for _, v in points]

        rising = sum(
            b > a for a, b in zip(values, values[1:])
        )

        growth = values[-1] - values[0]

        return (
            rising >= math.ceil(0.70 * (len(values) - 1))
            and growth >= 0.05 * limit
        )

    def _deployment_healthy(self, tick):
        pods = tick.get("pods", {})
        expected = tick.get("expected_replicas")

        if not expected or not pods:
            return False

        if not (
            len(pods) == expected
            == tick.get("inventory_count")
            == tick.get("ready")
        ):
            return False

        if not tick.get("readiness_ok") or tick.get("bad_release"):
            return False

        lat = tick.get("lat")
        err = tick.get("err")

        if lat is None or err is None:
            return False

        if not (0 <= lat < self.thr["lat"] and 0 <= err <= 0.05):
            return False

        for pod in pods.values():
            cpu = pod.get("cpu")
            mem = pod.get("mem_mb")

            if cpu is None or mem is None:
                return False

            if not (0 <= cpu < self.thr["cpu"]):
                return False

            if not (0 <= mem < self.thr["mem"]):
                return False

        return True

    def _persistent_alarm(self, alarm):
        if self.mode == "off" or self.needs_human:
            return None

        with self.lock:
            recent = list(self.ticks)[-3:]

        if len(recent) < 3:
            return None

        threshold = alarm.get("threshold")
        series = alarm.get("series")
        max_age = self.cfg["tick_s"] * 3

        if not threshold or not series:
            return None

        now = time.time()
        values = []
        stamps = []

        for tick in recent:
            stamp = tick.get("t")

            if stamp is None or not 0 <= now - stamp <= max_age:
                return None

            if series.startswith(("cpu:", "mem:")):
                name = series.split(":", 1)[1]
                row = tick.get("pods", {}).get(name)

                if not row:
                    return None

                age = row.get("sample_age_s")

                if age is None or not 0 <= age <= max_age:
                    return None

                metric = (
                    "cpu" if series.startswith("cpu:")
                    else "mem_mb"
                )

                value = row.get(metric)

            elif series == "lat":
                value = tick.get("lat")

            else:
                return None

            if value is None or not math.isfinite(value):
                return None

            if value < threshold:
                return None

            values.append(value)
            stamps.append(stamp)

        if any(b <= a for a, b in zip(stamps, stamps[1:])):
            return None

        updated = dict(alarm)
        updated["current"] = values[-1]
        updated["eta_s"] = 0
        updated["persistent_samples"] = len(values)

        return updated

    def _competing_alarm(self, current_alarm):
        if self.mode == "off" or self.needs_human:
            return None

        with self.lock:
            tick = dict(self.ticks[-1]) if self.ticks else {}

        stamp = tick.get("t")

        if stamp is None:
            return None

        if not 0 <= time.time() - stamp <= self.cfg["tick_s"] * 3:
            return None

        candidates = []

        for alarm in tick.get("active_alarms", []):
            if alarm["series"] == current_alarm["series"]:
                continue

            threshold = alarm.get("threshold")
            value = alarm.get("current")
            eta = alarm.get("eta_s")

            if not threshold or value is None:
                continue

            breached = value >= threshold

            urgent = (
                eta is not None
                and 0 <= eta <=
                self.cfg["horizon_ticks"] * self.cfg["tick_s"]
            )

            if not breached and not urgent:
                continue

            candidates.append(dict(alarm))

        if not candidates:
            return None

        def priority(a):
            return (
                a["current"] < a["threshold"],
                a.get("eta_s") is None,
                a.get("eta_s") or 0,
                -a["current"] / a["threshold"]
            )

        return min(candidates, key=priority)

    def verify(self, alarm=None, interruptible=False):
        """Verify recovery on the alarm's own normalized metric and dependent health signals.

        The trigger metric is divided by its configured SLO/limit. The alternative mean is
        the alarm evidence ratio (forecast upper bound when available), floored at 1.05
        because 1.0 is the declared limit and a tiny separation is not a useful SPRT.
        """
        alarm = alarm or {"series": "lat", "kind": "lat", "threshold": self.cfg["slo_ms"], "current": self.cfg["slo_ms"]}
        series = alarm["series"]; threshold = float(alarm.get("threshold") or self.thr[alarm["kind"]])
        healthy = self.warm_signals.get(series, [])
        if len(healthy) < self.cfg.get("sprt_min_healthy_samples", 15):
            return {"verdict": "inconclusive", "samples": 0, "reason": "insufficient healthy warmup for trigger signal"}
        evidence = alarm.get("upper") or alarm.get("forecast") or alarm.get("current") or threshold
        state = RecoverySPRT(healthy, float(evidence) / threshold, self.cfg["sprt_alpha"], self.cfg["sprt_beta"],
                             self.cfg.get("sprt_min_samples", 6), self.cfg.get("recovery_stability_samples", 3))
        deadline = time.monotonic() + self.cfg.get("recovery_timeout_s", 90)
        settle_deadline = min(
            deadline,
            time.monotonic() + self.cfg["settle_s"]
        )

        while time.monotonic() < settle_deadline and not self.stop:
            if interruptible:
                competing = self._competing_alarm(alarm)

                if competing is None:
                    competing = self._persistent_alarm(alarm)

                if competing is not None:
                    return {
                        "verdict": "replan",
                        "samples": 0,
                        "trigger": series,
                        "new_alarm": competing,
                        "reason": ("persistent same alarm during settling" if competing["series"] == series else "competing urgent alarm during settling")
                    }

            time.sleep(
                min(0.2, max(0, settle_deadline - time.monotonic()))
            )
        if time.monotonic() >= deadline:
            return {"verdict": "inconclusive", "samples": 0, "trigger": series, "reason": "recovery timeout during settling"}
        last_n = self.n; stable = 0; verdict = "inconclusive"; dependent_failure = None
        while state.n < self.cfg["sprt_max_samples"] and time.monotonic() < deadline and not self.stop:
            if interruptible:
                competing = self._competing_alarm(alarm)

                if competing is None:
                    competing = self._persistent_alarm(alarm)

                if competing is not None:
                    return {
                        "verdict": "replan",
                        "samples": state.n,
                        "trigger": series,
                        "new_alarm": competing,
                        "reason": ("persistent same alarm during verification" if competing["series"] == series else "competing urgent alarm during verification")
                    }

            if self.n == last_n:
                time.sleep(min(0.1, max(0, deadline - time.monotonic()))); continue
            last_n = self.n
            with self.lock: tick = dict(self.ticks[-1]) if self.ticks else {}
            if tick.get("stress") is None: continue
            x = self._trigger_ratio(series, tick, threshold)
            if x is None or not math.isfinite(x): continue
            if not self._deployment_healthy(tick):
                state.stable = 0
                dependent_failure = "deployment health checks failed"
                continue

            growing_pods = [
                name for name in tick.get("pods", {})
                if self._ongoing_memory_growth(name)
            ]

            if growing_pods:
                state.stable = 0
                dependent_failure = (
                    "ongoing memory growth: "
                    + ", ".join(growing_pods)
                )
                continue

            dependent_failure = None
            step = state.add(x, tick.get("err"), tick.get("readiness_ok", False))
            if step in ("recovered", "degraded"):
                verdict = step; break
        return {"verdict": verdict, "samples": state.n, "llr": round(state.llr, 2), "mu0": round(state.mu0, 3), "mu1": round(state.mu1, 3),
                "trigger": series, "stable_samples": state.stable, "reason": dependent_failure or state.dependent_reason}

    def _trigger_ratio(self, series, tick, threshold):
        if series == "lat":
            value = tick.get("lat")
        elif series.startswith(("mem:", "cpu:")):
            pods = tick.get("pods", {})
            name = series.split(":", 1)[1]
            metric = "mem_mb" if series.startswith("mem:") else "cpu"

            if name in pods:
                value = pods[name].get(metric)
            else:
                values = [pod.get(metric) for pod in pods.values()]
                if not values or any(v is None for v in values):
                    return None
                value = max(values)
        else:
            return None

        return None if value is None else float(value) / threshold

    # ---------------------------------------------------------------- one incident
    def memory(self, alarm=None):
        if not self.rag_enabled: return {"backend": "disabled", "query": "", "chunks": []}
        alarm = alarm or {}
        with self.lock: tick = dict(self.ticks[-1]) if self.ticks else {}
        evidence = [str(alarm.get(k, "")) for k in ("kind", "series", "current", "threshold", "forecast", "eta_s")]
        series = str(alarm.get("series", ""))
        if series.startswith("mem:"): evidence.extend(("one pod memory rising RSS memory leak"))
        if series.startswith("cpu:"): evidence.extend(("one hot pod CPU saturation throttling limit"))
        if tick.get("err") is not None and tick.get("err", 0) > 0.05: evidence.extend(("HTTP 500 errors latency jump all pods faulty release"))
        if tick.get("ready") is not None and tick.get("pods") and tick["ready"] < len(tick["pods"]):
            evidence.extend(("pod not Ready CrashLoopBackOff readiness probe restart"))
        if tick.get("rps", 0) > 0 and tick.get("pods"):
            cpus = [p.get("cpu") or 0 for p in tick["pods"].values()]
            if cpus and min(cpus) > 0.6 * self.cfg["cpu_limit"]:
                evidence.extend(("request rate traffic surge all pods hot capacity"))
        if self.c is not None:
            try:
                events = self.c.events(8)
                evidence.extend(str(e.get("reason", "")) + " " + str(e.get("message", "")) for e in events[-8:])
            except Exception: pass
        query = " ".join(evidence)
        refs = self.retriever.retrieve(query, top_k=3)
        # Similar incident memory is advisory and bounded.
        try:
            prior = []; failures = collections.Counter()
            if os.path.exists(self.inc_path):
                with open(self.inc_path, encoding="utf-8") as f:
                    for line in f.readlines()[-100:]:
                        r = json.loads(line)
                        if (r.get("alarm") or {}).get("kind") == alarm.get("kind"):
                            attempts = [
                                {
                                    "action": a.get("action"),
                                    "gate": a.get("gate"),
                                    "executed": a.get("t_acted") is not None,
                                    "status": a.get(
                                        "action_status",
                                        "execution_completed"
                                        if a.get("t_acted") is not None
                                        else "execution_not_confirmed"
                                    ),
                                    "verify": a.get("verify")
                                }
                                for a in r.get("attempts", [])
                            ]
                            prior.append({"alarm": r.get("alarm"), "attempts": attempts, "outcome": r.get("outcome")})
                            for a in r.get("attempts", []):
                                if (
                                    a.get("t_acted") is not None
                                    and (a.get("action") or {}).get("type") in
                                    ("restart_pod", "scale_up", "rollback")
                                    and (a.get("verify") or {}).get("verdict") != "recovered"
                                ):
                                    failures[json.dumps(a["action"], sort_keys=True)] += 1
            refs["past_incidents"] = {"recent": prior[-3:], "failed_action_counts_for_alarm_kind": dict(failures)}
        except Exception: refs["past_incidents"] = []
        return refs

    def _save_human_review(self, rec):
        tmp = self.review_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.review_path)

    def _load_human_review(self):
        if not os.path.exists(self.review_path):
            return

        with open(self.review_path, encoding="utf-8") as f:
            rec = json.load(f)

        self.needs_human = True
        self.handoff = rec["incident_id"]
        self.awaiting_record = rec
        self.status = f"NEEDS HUMAN: incident {self.handoff}"
        self.log("reconcile", "Restored pending human review")

    def _clear_human_review(self):
        try:
            os.remove(self.review_path)
        except FileNotFoundError:
            pass

    def _handoff(self, rec, reason):
        rec["outcome"] = "awaiting_human"; rec["status"] = "awaiting_human"; rec["handoff_reason"] = reason
        self.needs_human = True; self.handoff = rec["incident_id"]; self.awaiting_record = rec
        self.status = f"NEEDS HUMAN: incident {rec['incident_id']} ({reason})"
        path = os.path.join(self.cfg["state_dir"], f"handoff_{rec['incident_id']}.md")
        lines = [f"# Incident handoff {rec['incident_id']}", "", f"Reason: {reason}", f"Alarm: `{json.dumps(rec.get('alarm'), default=str)}`", "", "## Evidence summary", "```json", json.dumps(rec.get("evidence_summary", {}), indent=2, default=str), "```", "", "## Diagnosis and attempts"]
        for i, a in enumerate(rec.get("attempts", []), 1): lines += [f"{a.get('t_decided', '')} — {i}. `{a.get('action')}` gate={a.get('gate')} verify={a.get('verify')} undo={a.get('undo', a.get('exception_undo', 'not applicable'))}"]
        lines += ["", "## Recent timeline"]
        lines += [f"- {e.get('t')}: [{e.get('kind')}] {e.get('msg')}" for e in self.events[-30:]]
        lines += ["", "## Suggested next steps", "Inspect the live pods, events, deployment revision, and failed SPRT evidence. Approve only a typed catalogue action after review, or dismiss the incident."]
        os.makedirs(self.cfg["state_dir"], exist_ok=True)
        with open(path, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
        rec["handoff_path"] = path
        self._save_human_review(rec)
        self.log("escalate", f"incident {rec['incident_id']} awaits human review; handoff: {path}")

    def approve(self, incident_id, action):
        """Execute one caller-selected catalogue action through the live gate and SPRT."""
        if not self.needs_human or incident_id != self.handoff or not self.awaiting_record:
            return {"ok": False, "error": "incident is not awaiting human review"}
        if not isinstance(action, dict) or action.get("type") not in ("restart_pod", "scale_up", "rollback") or set(action) != ({"type", "pod"} if action.get("type") == "restart_pod" else {"type"}):
            return {"ok": False, "error": "action is not in the typed catalogue"}
        a = dict(action); rec = self.awaiting_record
        ok, why = self.gate(a)
        if not ok: return {"ok": False, "error": "gate blocked: " + why}
        snap = self.c.snapshot(); att = {"action": a, "gate": why, "human_approved": True, "t_decided": time.time()}; rec["attempts"].append(att)
        self._persist_pending({"incident_id": incident_id, "alarm": rec["alarm"], "attempts": rec["attempts"], "snapshot": snap, "state": "human_action"})
        try:
            self.act(a, snap); att["verify"] = self.verify(rec["alarm"])
            if att["verify"]["verdict"] == "recovered":
                self._clear_human_review()
                rec["outcome"] = "recovered after human approval"; self.needs_human = False; self.handoff = None; self.awaiting_record = None
                try: os.remove(self.pending_path)
                except FileNotFoundError: pass
                self._append_incident({"incident_id": incident_id, "t_update": time.time(), "outcome": rec["outcome"], "human_action": att})
                return {"ok": True, "outcome": rec["outcome"]}
            att["undo"] = self.undo(a, snap)
            try: os.remove(self.pending_path)
            except FileNotFoundError: pass
            self._append_incident({"incident_id": incident_id, "t_update": time.time(), "outcome": "human-approved action failed and was undone", "human_action": att})
            return {"ok": False, "error": "SPRT did not verify recovery; action was undone", "verify": att["verify"]}
        except Exception:
            self.undo(a, snap); raise

    def dismiss(self, incident_id):
        if not self.needs_human or incident_id != self.handoff: return {"ok": False, "error": "incident is not awaiting human review"}
        self._clear_human_review()
        self.awaiting_record["outcome"] = "dismissed by human"; self.needs_human = False; self.handoff = None; self.awaiting_record = None
        self._append_incident({"incident_id": incident_id, "t_update": time.time(), "outcome": "dismissed by human"})
        self.status = "warming" if self.pred.calibrating else "watching"
        self.log("reconcile", f"Human review dismissed for incident {incident_id}")
        return {"ok": True, "outcome": "dismissed"}
    def _recovery_attribution(self, started_at, attempts):
        with self.lock:
            history = list(self.ticks)

        baseline = [
            t for t in history
            if t.get("t", 0) <= started_at
            and t.get("restart_counters")
        ]

        observed = (
            dict(baseline[-1]["restart_counters"])
            if baseline else {}
        )

        restart_events = []
        samples = 0

        for tick in history:
            if tick.get("t", 0) < started_at:
                continue

            counters = tick.get("restart_counters", {})

            if not counters:
                continue

            samples += 1

            for name, count in counters.items():
                previous = observed.get(name)

                if previous is not None and count > previous:
                    restart_events.append({
                        "pod": name,
                        "time": tick["t"],
                        "previous_count": previous,
                        "current_count": count,
                        "increase": count - previous
                    })

                observed[name] = count

        executed = [
            a for a in attempts
            if a.get("t_acted") is not None
        ]

        uncertain_execution = any(
            a.get("action_status") == "execution_started"
            for a in attempts
        )

        if uncertain_execution:
            source = "uncertain"

        elif executed and restart_events:
            source = "mixed_or_uncertain"

        elif executed:
            source = "prove_action_observed"

        elif restart_events:
            source = "native_container_restart"

        elif baseline and samples:
            source = "no_restart_observed"

        else:
            source = "insufficient_evidence"

        return {
            "source": source,
            "restart_events": restart_events,
            "restart_count_increase": sum(
                e["increase"] for e in restart_events
            ),
            "executed_actions": len(executed),
            "inventory_samples": samples,
            "baseline_available": bool(baseline)
        }

    def handle(self, alarm):
        self.busy = True; t0 = time.time()
        rec = {"incident_id": f"{int(t0 * 1000)}-{self.n}", "t_alarm": round(t0, 1), "alarm": alarm,
               "mode": self.mode, "attempts": [], "outcome": None}
        self.status = f"incident: {alarm['series']}"
        self.log("alarm", f"{alarm['series']} now {alarm['current']} (limit {alarm['threshold']}), ETA {alarm['eta_s']}s")
        feedback = []; active_action = None; active_snapshot = None; failed = set(); failed_count = 0; blocked = collections.Counter(); rounds = 0; candidates = []; cursor = 0; low_conf_seen = False; last_res = {}
        try:
            summary = self.evidence_summary(alarm); rec["evidence_summary"] = summary
            self._persist_pending({"incident_id": rec["incident_id"], "t_alarm": rec["t_alarm"], "alarm": alarm,
                                   "attempts": rec["attempts"], "state": "diagnosing"})
            max_rounds = self.cfg.get("max_failed_attempts", 5) * 3

            while (
                failed_count < self.cfg.get("max_failed_attempts", 5)
                and rounds < max_rounds
            ):
                rounds += 1
                try:
                    if cursor >= len(candidates):
                        summary = self.evidence_summary(alarm)
                        rec["latest_evidence_summary"] = summary
                        refs = self.memory(alarm)

                        res = run_agent(
                            self.llm,
                            {
                                "alarm": alarm,
                                "memory": refs,
                                "evidence_summary": summary
                            },
                            self.tools(),
                            self.cfg,
                            feedback
                        )
                    else:
                        res = None
                except Exception as e:
                    self.log("escalate", f"LLM failure ({type(e).__name__}): {e}"); self._handoff(rec, "LLM request failure" if isinstance(e, LLMError) and e.status is not None else "LLM diagnosis or response failure"); break
                if res is not None:
                    last_res = res
                    rec["diagnosis"] = res["diagnosis"]; rec["confidence"] = res["confidence"]
                    rec["candidates"] = res["candidates"]
                    if res["confidence"] < self.cfg.get("confidence_threshold", 0.5):
                        if low_conf_seen: self._handoff(rec, "confidence remained below threshold"); break
                        low_conf_seen = True; feedback.append({"result": "confidence below threshold; perform one more inspection round"}); candidates = []; cursor = 0; continue
                    candidates = res["candidates"]; cursor = 0
                    if not any(json.dumps(c.get("action"), sort_keys=True) not in failed for c in candidates):
                        self._handoff(rec, "model proposed only actions that already failed"); break
                if cursor >= len(candidates):
                    candidates = []; feedback.append({"result": "previous candidate set exhausted", "attempts": rec["attempts"][-3:]}); continue
                item = candidates[cursor]; cursor += 1; a = item["action"]
                fingerprint = json.dumps(a, sort_keys=True)
                if fingerprint in failed:
                    feedback.append({
                        "action": a,
                        "status": "executed_failed",
                        "result": "Previously executed without verified recovery; do not repeat"
                    })
                    continue

                if blocked[fingerprint] >= 2:
                    feedback.append({
                        "action": a,
                        "status": "blocked",
                        "result": "Safety rejection retry budget exhausted; action was not executed"
                    })
                    continue
                self.log("llm", f"diagnosis: {rec.get('diagnosis', '')} -> {a}")
                att = {"action": dict(a), "diagnosis": rec.get("diagnosis", ""), "confidence": rec.get("confidence"), "rationale": item["rationale"], "expected_effect": item["expected_effect"],
                       "tools": [t["tool"] for t in last_res.get("trace", [])], "reference_use": last_res.get("reference_use", "not stated"),
                       "rag_chunk_ids": last_res.get("rag_chunk_ids", []), "t_decided": round(time.time(), 1)}
                rec["rag_chunk_ids"] = sorted(set(rec.get("rag_chunk_ids", []) + att["rag_chunk_ids"]))
                rec["retrieval_backend"] = refs.get("backend", "none")
                ok, why = self.gate(a); att["gate"] = why
                if not ok:
                    self.log("gate", f"blocked: {why}")
                    att["action_status"] = "blocked"

                    feedback.append({
                        "action": dict(a),
                        "status": "blocked",
                        "executed": False,
                        "result": "Safety gate rejected action before execution: " + why
                    })

                    rec["attempts"].append(att)
                    blocked[fingerprint] += 1
                    if a["type"] == "none":
                        att["action_status"] = "no_action"
                        v = self.verify(alarm, True)
                        att["verify"] = v
                        self.log("verify", f"No-action verification: {v}")

                        if v["verdict"] == "replan":
                            new_alarm = v["new_alarm"]

                            same_alarm = (
                                new_alarm["series"] == alarm["series"]
                            )

                            if same_alarm:
                                count = rec.get(
                                    "persistent_replans", 0
                                )

                                if count >= 2:
                                    self._handoff(
                                        rec,
                                        "persistent alarm replanning exhausted"
                                    )
                                    break

                                rec["persistent_replans"] = count + 1

                            rec.setdefault("alarm_transitions", []).append({
                                "time": time.time(),
                                "previous_alarm": dict(alarm),
                                "new_alarm": dict(new_alarm),
                                "reason": v.get("reason")
                            })

                            feedback.append({
                                "status": "replan",
                                "executed": False,
                                "result": (
                                    "No-action decision failed: original "
                                    "alarm remains above threshold. "
                                    "Inspect current resource pressure "
                                    "and reconsider remediation."
                                    if same_alarm else
                                    "A competing urgent alarm appeared"
                                ),
                                "new_alarm": dict(new_alarm)
                            })

                            alarm = dict(new_alarm)
                            rec["active_alarm"] = alarm

                            self.status = f"incident: {alarm['series']}"

                            self.log(
                                "replan",
                                f"Switching incident trigger to {alarm['series']}"
                            )

                            blocked.clear()
                            candidates = []
                            cursor = 0
                            low_conf_seen = False

                            self._persist_pending({
                                "incident_id": rec["incident_id"],
                                "t_alarm": rec["t_alarm"],
                                "alarm": alarm,
                                "attempts": rec["attempts"],
                                "state": "diagnosing"
                            })

                            continue

                        if v["verdict"] == "recovered":
                            rec["outcome"] = "resolved_without_action"
                            rec["final_action"] = {"type": "none"}
                            break
                        self._handoff(rec, "no-action health verification failed")
                        break
                    self._persist_pending({"incident_id": rec["incident_id"], "t_alarm": rec["t_alarm"], "alarm": alarm,
                                           "attempts": rec["attempts"], "state": "diagnosing"})
                    continue
                snap = self.c.snapshot(); att["snapshot"] = snap; att["inverse"] = "restore and verify pre-action deployment snapshot"; rec["attempts"].append(att)
                active_action, active_snapshot = a, snap
                self._persist_pending({"incident_id": rec["incident_id"], "t_alarm": rec["t_alarm"], "alarm": alarm,
                                       "attempts": rec["attempts"], "state": "action_pending", "action": a, "snapshot": snap})
                att["action_status"] = "execution_started"
                self.act(a, snap)
                att["t_acted"] = round(time.time(), 1)
                att["action_status"] = "executed"
                self.log("act", f"executed {a}")
                v = self.verify(alarm); att["verify"] = v; self.log("verify", f"SPRT: {v}")
                self._persist_pending({"incident_id": rec["incident_id"], "t_alarm": rec["t_alarm"], "alarm": alarm,
                                       "attempts": rec["attempts"], "state": "verifying", "action": a, "snapshot": snap})
                if v["verdict"] == "recovered":
                    att["action_status"] = "recovered"
                    rec["outcome"] = "recovered"
                    rec["final_action"] = a
                    break
                att["undo"] = self.undo(a, snap); self.log("undo", f"{att['undo']}")
                active_action, active_snapshot = None, None
                att["action_status"] = "executed_failed"

                feedback.append({
                    "action": dict(a),
                    "status": "executed_failed",
                    "executed": True,
                    "result": f"SPRT verdict {v['verdict']}; action was undone"
                })
                failed.add(fingerprint); failed_count += 1
                self._persist_pending({"incident_id": rec["incident_id"], "t_alarm": rec["t_alarm"], "alarm": alarm,
                                       "attempts": rec["attempts"], "state": "diagnosing"})
            if rec["outcome"] is None:
                self._handoff(
                    rec,
                    "maximum failed fix attempts reached"
                    if failed_count >= self.cfg.get("max_failed_attempts", 5)
                    else "bounded candidate evaluation ended without verified recovery"
                )
        except Exception as e:
            rec["outcome"] = f"escalated: incident exception ({type(e).__name__})"
            self.log("escalate", f"incident failed safely: {e}")
            if active_action is not None:
                try:
                    result = self.undo(active_action, active_snapshot)
                    if rec["attempts"]: rec["attempts"][-1]["exception_undo"] = result
                    self.log("undo", f"exception compensation verified: {result}")
                except Exception as undo_error:
                    rec["outcome"] += "; compensation failed; human intervention required"
                    self.log("escalate", f"compensation failed: {undo_error}")
            if not self.needs_human:
                self._handoff(rec, f"incident exception ({type(e).__name__})")
        finally:
            rec["t_end"] = round(time.time(), 1); rec["seconds"] = round(rec["t_end"] - t0, 1)
            rec["recovery_attribution"] = self._recovery_attribution(
                t0, rec["attempts"]
            )

            source = rec["recovery_attribution"]["source"]

            if (
                rec["outcome"] == "resolved_without_action"
                and source == "native_container_restart"
            ):
                rec["outcome"] = "native_kubernetes_recovery"

            self.log("attribution", f"Recovery source: {source}")

            rec["llm_calls"] = list(self.llm.calls[-12:]) if self.llm else []
            try: self._append_incident(rec); self.incidents.append(rec)
            except Exception as e: self.log("escalate", f"incident log write failed: {e}")
            try:
                if os.path.exists(self.pending_path): os.remove(self.pending_path)
            except Exception as e: self.log("escalate", f"could not clear pending incident marker: {e}")
            self.alarm_q.clear(); self.pred.clear(); self.busy = False
            if not self.needs_human: self.status = "watching"
        return rec

    def run(self, until=None):
        threading.Thread(target=self.monitor, daemon=True).start()
        while not self.stop and not (until and until()):
            if self.needs_human:
                self.alarm_q.clear()
                time.sleep(0.3)
                continue
            if self.pred.calibrating:
                self.status = f"warming up ({len(self.pred.resid['lat'])}/{self.cfg['min_residuals']} calibration samples)"
            elif self.status.startswith("warming"): self.status = "watching"; self.log("ready", "predictor calibrated on live healthy data; watching")
            if self.alarm_q and self.mode != "off" and not self.needs_human: self.handle(self.alarm_q.pop(0))
            time.sleep(0.3)
