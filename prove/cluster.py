"""Cluster adapters. KubectlCluster talks to a real Kubernetes cluster through kubectl.
LocalCluster runs the same demo app as real OS processes (used for testing without Docker/kind)."""
import json, os, socket, subprocess, sys, time, threading, urllib.request, tempfile

class ClusterError(RuntimeError):
    def __init__(self, message, *, operation=None, retryable=False):
        super().__init__(message); self.operation, self.retryable = operation, retryable

class Cluster:
    """Interface. Every method returns plain dicts/lists."""
    def pods(self): ...                    # [{name, ready, restarts, bad_release, phase, last_state}]
    def metrics(self, pod): ...            # app /metrics dict
    def deployment(self): ...              # {replicas, ready, revision}
    def logs(self, pod, n=15): ...
    def events(self, n=15): ...
    def restart_pod(self, pod): ...
    def scale_to(self, n): ...
    def rollback(self): ...
    def dry_run(self, action): ...
    def inject(self, fault, pod=None): ...
    def reset(self): ...
    def snapshot(self): ...
    def restore(self, snapshot): ...

# ----------------------------------------------------------------- real Kubernetes
class KubectlCluster(Cluster):
    def __init__(self, cfg, context=None):
        self.ns, self.dep, self.lg = cfg["namespace"], cfg["deployment"], cfg["loadgen"]
        self.ctx = ["--context", context] if context else []

    def k(self, *args, inp=None, timeout=60, check=True, retries=2):
        cmd = ["kubectl", *self.ctx, "-n", self.ns, *args]
        for attempt in range(retries + 1):
            try:
                p = subprocess.run(cmd, input=inp, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=timeout)
                if check and p.returncode: raise ClusterError(f"kubectl {' '.join(args)}: {p.stderr.strip()[:300]}", operation="kubectl")
                return p.stdout
            except (subprocess.TimeoutExpired, OSError) as e:
                if attempt >= retries:
                    raise ClusterError(f"kubectl {' '.join(args)} failed after {attempt + 1} bounded attempt(s): {e}",
                                       operation="kubectl", retryable=True) from e
                time.sleep(min(0.25 * (2 ** attempt), 1.0))

    def _get(self, pod, path, port=8080, retries=2):
        return self.k("get", "--raw", f"/api/v1/namespaces/{self.ns}/pods/{pod}:{port}/proxy{path}", timeout=15, retries=retries)

    def _pods(self, app):
        items = json.loads(self.k("get", "pods", "-l", f"app={app}", "-o", "json", retries=2))["items"]; out = []
        for p in items:
            if p["metadata"].get("deletionTimestamp"): continue
            cs = (p["status"].get("containerStatuses") or [{}])[0]
            env = {e["name"]: e.get("value") for e in p["spec"]["containers"][0].get("env", [])}
            out.append({"name": p["metadata"]["name"], "ready": bool(cs.get("ready")),
                        "restarts": cs.get("restartCount", 0), "bad_release": env.get("BAD_RELEASE") in ("1", "gradual"),
                        "phase": p["status"].get("phase"),
                        "last_state": (cs.get("lastState") or {}).get("terminated", {}).get("reason")})
        return out

    def pods(self): return self._pods("web")
    def metrics(self, pod): return json.loads(self._get(pod, "/metrics"))
    def deployment(self):
        d = json.loads(self.k("get", "deploy", self.dep, "-o", "json", retries=2))
        return {"replicas": d["spec"]["replicas"], "ready": d["status"].get("readyReplicas", 0),
                "revision": int(d["metadata"]["annotations"].get("deployment.kubernetes.io/revision", 0))}
    def snapshot(self):
        d = json.loads(self.k("get", "deploy", self.dep, "-o", "json", retries=2))
        c = d["spec"]["template"]["spec"]["containers"][0]
        return {"backend": "kubernetes", "replicas": d["spec"]["replicas"],
                "revision": int(d["metadata"]["annotations"].get("deployment.kubernetes.io/revision", 0)),
                "image": c.get("image"), "env": {e["name"]: e.get("value") for e in c.get("env", [])},
                "pods": sorted(p["name"] for p in self.pods()), "ready": d["status"].get("readyReplicas", 0)}
    def restore(self, snapshot):
        if snapshot.get("backend") != "kubernetes": raise ClusterError("snapshot backend mismatch", operation="restore")
        current = self.snapshot()
        if current["image"] != snapshot["image"] or current["env"] != snapshot["env"]:
            if not snapshot.get("revision"): raise ClusterError("cannot restore deployment without a recorded revision", operation="restore")
            self.k("rollout", "undo", f"deploy/{self.dep}", f"--to-revision={snapshot['revision']}", retries=0)
        if current["replicas"] != snapshot["replicas"]: self.scale_to(snapshot["replicas"])
        self.k("rollout", "status", f"deploy/{self.dep}", "--timeout=120s", timeout=130, retries=1)
        after = self.snapshot()
        ok = (after["replicas"] == snapshot["replicas"] and after["image"] == snapshot["image"]
              and after["env"] == snapshot["env"] and after["ready"] == snapshot["replicas"])
        result = {"verified": ok, "expected": snapshot, "actual": after, "pod_set_changed": after["pods"] != snapshot["pods"]}
        if not ok: raise ClusterError("deployment restore did not match snapshot", operation="restore")
        return result
    def logs(self, pod, n=15): return self.k("logs", pod, f"--tail={n}", check=False, timeout=15, retries=2)[-1500:]
    def events(self, n=15):
        items = json.loads(self.k("get", "events", "--sort-by=.lastTimestamp", "-o", "json", retries=2))["items"][-n:]
        from datetime import datetime, timezone

        current_time = datetime.now(timezone.utc)
        current_pods = {p["name"] for p in self.pods()}
        result = []

        for e in items:
            obj = e.get("involvedObject", {})
            name = obj.get("name", "")
            kind = obj.get("kind", "")

            timestamp = (
                (e.get("series") or {}).get("lastObservedTime")
                or e.get("lastTimestamp")
                or e.get("eventTime")
                or e.get("metadata", {}).get("creationTimestamp")
            )

            age = None

            if timestamp:
                try:
                    observed = datetime.fromisoformat(
                        timestamp.replace("Z", "+00:00")
                    )
                    age = (current_time - observed).total_seconds()
                except (ValueError, TypeError):
                    pass

            current_object = (
                name in current_pods
                if kind == "Pod"
                else kind == "Deployment" and name == self.dep
            )

            recent = age is not None and 0 <= age <= 120

            result.append({
                "reason": e.get("reason"),
                "object": name,
                "object_kind": kind,
                "message": e.get("message", "")[:160],
                "timestamp": timestamp,
                "age_s": round(age, 1) if age is not None else None,
                "current_object": current_object,
                "freshness": (
                    "recent_current_object"
                    if recent and current_object
                    else "historical_or_unconfirmed"
                )
            })

        return result

    def restart_pod(self, pod): self.k("delete", "pod", pod, "--wait=false", retries=0)
    def scale_to(self, n): self.k("scale", f"deploy/{self.dep}", f"--replicas={n}", retries=0)
    def rollback_target(self):
        deployment = json.loads(
            self.k("get", "deploy", self.dep, "-o", "json")
        )

        uid = deployment["metadata"]["uid"]

        current = int(
            deployment["metadata"]["annotations"].get(
                "deployment.kubernetes.io/revision", 0
            )
        )

        if current <= 0:
            raise ClusterError("current revision unavailable")

        data = json.loads(
            self.k("get", "rs", "-o", "json")
        )

        candidates = []

        for rs in data.get("items", []):
            metadata = rs.get("metadata", {})

            owned = any(
                owner.get("uid") == uid
                and owner.get("kind") == "Deployment"
                and owner.get("controller") is True
                for owner in metadata.get("ownerReferences", [])
            )

            if not owned:
                continue

            revision = int(
                metadata.get("annotations", {}).get(
                    "deployment.kubernetes.io/revision", 0
                )
            )

            if not 0 < revision < current:
                continue

            containers = (
                rs["spec"]["template"]["spec"]["containers"]
            )

            for container in containers:
                if container.get("name") != "web":
                    continue

                env = {
                    e["name"]: e.get("value")
                    for e in container.get("env", [])
                }

                if (
                    env.get("BAD_RELEASE") == "0"
                    and container.get("image") == "prove-web:1"
                ):
                    candidates.append(revision)

        if not candidates:
            raise ClusterError(
                "no eligible rollback revision found"
            )

        return max(candidates)

    def rollback(self, revision=None):
        target = self.rollback_target()

        if revision is not None and revision != target:
            raise ClusterError(
                "rollback target changed after validation"
            )

        self.k(
            "rollout", "undo", f"deploy/{self.dep}",
            f"--to-revision={target}",
            retries=0
        )

        self.k(
            "rollout", "status", f"deploy/{self.dep}",
            "--timeout=120s", timeout=130, retries=1
        )
    def dry_run(self, a):
        t = a["type"]
        if t == "restart_pod": self.k("delete", "pod", a["pod"], "--dry-run=server")
        elif t == "scale_up": self.k("scale", f"deploy/{self.dep}", f"--replicas={a['replicas']}", "--dry-run=server")
        elif t == "rollback":
            target = self.rollback_target()
            self.k(
                "rollout", "undo", f"deploy/{self.dep}",
                f"--to-revision={target}",
                "--dry-run=server"
            )
            a["target_revision"] = target
    def inject(self, fault, pod=None):
        if fault in ("badrelease", "badrelease_gradual"):
            mode = "gradual" if fault == "badrelease_gradual" else "1"
            self.k("set", "env", f"deploy/{self.dep}", f"BAD_RELEASE={mode}", retries=0)
            return
        if fault == "surge":
            lg = self._pods("loadgen")[0]["name"]; self._get(lg, "/inject?fault=surge", retries=0); return
        pods = self.pods(); target = pod or pods[0]["name"]
        self._get(target, f"/inject?fault={fault}", retries=0)
    def reset(self):
        d = json.loads(self.k("get", "deploy", self.dep, "-o", "json"))
        env = {e["name"]: e.get("value") for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
        if env.get("BAD_RELEASE") in ("1", "gradual"): self.rollback()
        if d["spec"]["replicas"] != 2: self.scale_to(2)
        try: self._get(self._pods("loadgen")[0]["name"], "/inject?fault=reset")
        except Exception: pass
        for p in self.pods(): self.restart_pod(p["name"])
        self.k("rollout", "status", f"deploy/{self.dep}", "--timeout=120s", timeout=130)
        time.sleep(5)

# ----------------------------------------------------------------- local processes (testing)
class LocalCluster(Cluster):
    """Same app, real processes. Memory limit is enforced by a watchdog (like an OOM kill)."""
    def __init__(self, cfg, base_port=18080, replicas=2):
        self.cfg, self.base, self.bad, self.replicas = cfg, base_port, False, replicas
        self.procs = {}; self.next_id = 0; self.revision = 1; self.history = [False]; self.ev = []
        self.lock = threading.RLock(); self.stop = False
        self.app = os.path.join(os.path.dirname(__file__), "..", "app", "app.py")
        self.loadgen = None; self.lg_port = base_port + 99
        for _ in range(replicas): self._spawn()
        self._start_loadgen()
        threading.Thread(target=self._watchdog, daemon=True).start()

    @staticmethod
    def _port_free(port):
        with socket.socket() as sk:
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try: sk.bind(("0.0.0.0", port)); return True
            except OSError: return False

    def _launch(self, name, port, log):
        """Start one pod process. Waits for the port to be free and retries if the child dies at once."""
        for _ in range(50):
            if self._port_free(port): break
            time.sleep(0.1)
        env = dict(os.environ, MODE="web", PORT=str(port), POD_NAME=name, BAD_RELEASE="1" if self.bad else "0")
        for _ in range(3):
            stream = open(log, "a")
            try: p = subprocess.Popen([sys.executable, "-u", self.app], env=env, stdout=stream, stderr=subprocess.STDOUT)
            finally: stream.close()
            time.sleep(0.3)
            if p.poll() is None: return p
            time.sleep(0.5)
        return p

    def _spawn(self):
        with self.lock:
            self.next_id += 1; name = f"web-{self.next_id}"; port = self.base + self.next_id; log = os.path.join(tempfile.gettempdir(), f"{name}.log")
            open(log, "w").close()
            self.procs[name] = {"p": self._launch(name, port, log), "port": port, "restarts": 0, "bad": self.bad, "born": time.time(), "log": log}
            self.ev.append({"reason": "Created", "object": name, "message": "pod started"}); return name

    def _respawn(self, name, oom=False):
        """Kill (if alive), wait for exit and port release, start again. Safe if the pod was scaled away meanwhile."""
        with self.lock:
            v = self.procs.get(name)
            if v is None: return False
            if v["p"].poll() is None: v["p"].kill()
            try: v["p"].wait(timeout=5)
            except Exception: pass
            p = self._launch(name, v["port"], v["log"])
            self.procs[name] = {"p": p, "port": v["port"], "restarts": v["restarts"] + (1 if oom else 0), "bad": self.bad, "born": time.time(), "log": v["log"]}
            return True

    def _targets(self): return ",".join(f"http://127.0.0.1:{v['port']}/" for v in self.procs.values())
    def _start_loadgen(self):
        if self.loadgen: self.loadgen.kill(); self.loadgen.wait()
        env = dict(os.environ, MODE="loadgen", PORT=str(self.lg_port), TARGETS=self._targets())
        self.loadgen = subprocess.Popen([sys.executable, "-u", self.app], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def _get(self, port, path):
        return urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=4).read().decode()

    def _watchdog(self):
        while not self.stop:
            time.sleep(1)
            for name in list(self.procs):
                v = self.procs.get(name)
                if v is None: continue
                try:
                    m = json.loads(self._get(v["port"], "/metrics"))
                    if m["mem_mb"] > self.cfg["mem_limit_mb"]:
                        with self.lock:
                            if self.procs.get(name) is v:       # still the same incarnation
                                self.ev.append({"reason": "OOMKilled", "object": name, "message": f"container exceeded memory limit {self.cfg['mem_limit_mb']}Mi"})
                                self._respawn(name, oom=True)
                except Exception: pass

    def pods(self):
        out = []
        with self.lock: items = list(self.procs.items())
        for n, v in items:
            ready = v["p"].poll() is None
            if ready:
                try: urllib.request.urlopen(f"http://127.0.0.1:{v['port']}/healthz", timeout=0.5).read()
                except Exception: ready = False
            out.append({"name": n, "ready": ready, "restarts": v["restarts"], "bad_release": v["bad"], "phase": "Running", "last_state": None})
        return out
    def metrics(self, pod): return json.loads(self._get(self.procs[pod]["port"], "/metrics"))
    def deployment(self): return {"replicas": self.replicas, "ready": sum(p["ready"] for p in self.pods()), "revision": self.revision}
    def snapshot(self):
        with self.lock:
            return {"backend": "local", "replicas": self.replicas, "revision": self.revision,
                    "history": list(self.history), "bad_release": self.bad, "image": "local", "env": {"BAD_RELEASE": "1" if self.bad else "0"},
                    "pods": sorted(self.procs), "ready": sum(p["ready"] for p in self.pods())}
    def restore(self, snapshot):
        if snapshot.get("backend") != "local": raise ClusterError("snapshot backend mismatch", operation="restore")
        with self.lock:
            if self.bad != snapshot["bad_release"]: self._rollout(snapshot["bad_release"])
            self.scale_to(snapshot["replicas"])
            self.revision = snapshot["revision"]; self.history = list(snapshot["history"])
            after = self.snapshot()
            ok = (after["replicas"] == snapshot["replicas"] and after["bad_release"] == snapshot["bad_release"]
                  and after["revision"] == snapshot["revision"] and after["pods"] == snapshot["pods"])
        result = {"verified": ok, "expected": snapshot, "actual": after, "pod_set_changed": after["pods"] != snapshot["pods"]}
        if not ok: raise ClusterError("local process restore did not match snapshot", operation="restore")
        return result
    def logs(self, pod, n=15):
        try: return "".join(open(self.procs[pod]["log"]).readlines()[-n:])[-1500:]
        except Exception: return ""
    def events(self, n=15): return self.ev[-n:]
    def restart_pod(self, pod):
        with self.lock:
            if pod in self.procs:
                self.ev.append({"reason": "Killing", "object": pod, "message": "pod deleted; deployment recreates it"})
                self._respawn(pod)
    def scale_to(self, n):
        with self.lock:
            while len(self.procs) < n: self._spawn()
            while len(self.procs) > n:
                name = sorted(self.procs)[-1]; self.procs[name]["p"].kill(); self.procs[name]["p"].wait(); self.procs.pop(name)
            self.replicas = n; self.ev.append({"reason": "ScalingReplicaSet", "object": "web", "message": f"scaled to {n}"})
            self._start_loadgen()
    def _rollout(self, bad):
        with self.lock:
            self.bad = bad; self.revision += 1; self.history.append(bad)
            self.ev.append({"reason": "ScalingReplicaSet", "object": "web", "message": f"new revision {self.revision} rolled out"})
            for n in list(self.procs): self._respawn(n)
    def rollback(self):
        with self.lock:
            if len(self.history) < 2: raise ClusterError("no previous revision")
            self._rollout(self.history[-2])
        time.sleep(1)
    def dry_run(self, a):
        if a["type"] == "restart_pod" and a["pod"] not in self.procs: raise ClusterError("pod not found")
        if a["type"] == "rollback" and len(self.history) < 2: raise ClusterError("no previous revision")
    def inject(self, fault, pod=None):
        if fault == "badrelease_gradual":
            raise ClusterError("Gradual release currently requires Kubernetes")
        if fault == "badrelease": self._rollout(True); return
        if fault == "surge": self._get(self.lg_port, "/inject?fault=surge"); return
        with self.lock: target = pod or sorted(self.procs)[0]
        self._get(self.procs[target]["port"], f"/inject?fault={fault}")
    def reset(self):
        with self.lock:
            if self.bad: self._rollout(False)
            self.scale_to(2)
            for n in list(self.procs): self._respawn(n)
            self._start_loadgen()      # a fresh loadgen also clears a surge
        time.sleep(4)
    def close(self):
        self.stop = True
        with self.lock:
            for v in list(self.procs.values()):
                if v["p"].poll() is None: v["p"].kill(); v["p"].wait(timeout=5)
        if self.loadgen and self.loadgen.poll() is None: self.loadgen.kill(); self.loadgen.wait(timeout=5)
