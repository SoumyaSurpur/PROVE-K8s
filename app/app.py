"""Demo service with REAL, switchable faults. Standard library only.
MODE=web      : answers GET / (burns ~25 ms CPU) and exposes /metrics, /inject
MODE=loadgen  : sends steady traffic to TARGETS (comma separated URLs), /inject?fault=surge
Faults (GET /inject?fault=...):
  memleak : really allocates ~LEAK_MB_S MB/s of RSS until restarted
  cpuhog  : busy threads whose duty cycle ramps up, slowing this pod only
  surge   : (loadgen) request rate ramps up
  reset   : clear faults
BAD_RELEASE=1 (env) simulates a faulty release: +350 ms latency, 25% HTTP 500, error logs.
"""
import json, os, sys, threading, time, urllib.request, collections, random, ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

MODE = os.getenv("MODE", "web"); PORT = int(os.getenv("PORT", "8080"))
POD = os.getenv("POD_NAME", "local"); BAD_MODE = os.getenv("BAD_RELEASE", "0")
BAD = BAD_MODE in ("1", "gradual")
BAD_STARTED = time.monotonic()


def release_fault_profile(elapsed):
    if BAD_MODE == "1":
        return 0.35, 0.25

    if BAD_MODE == "gradual":
        elapsed = max(0.0, elapsed)
        delay = min(0.35, elapsed * 0.003)
        error_probability = min(
            0.25,
            max(0.0, elapsed - 90.0) * 0.005
        )
        return delay, error_probability

    return 0.0, 0.0

LEAK_MB_S = float(os.getenv("LEAK_MB_S", "2.5")); WORK_MS = float(os.getenv("WORK_MS", "25"))
BASE_RPS = float(os.getenv("BASE_RPS", "8"))
lock = threading.Lock(); window = collections.deque()  # (ts, latency_ms, ok)
state = {"leak": False, "hog": False, "surge": False}; hog_duty = [0.0]; leaked = []; rps_now = [BASE_RPS]

def rss_mb():
    if os.name == "nt":
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]
        c = Counters(); c.cb = ctypes.sizeof(c)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_bool
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True); kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
        return c.PrivateUsage / (1024 * 1024)
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS"): return int(line.split()[1]) / 1024
    raise RuntimeError("resident memory metric is unavailable")

def burn(ms):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end: pass

def leaker():
    while True:
        time.sleep(1)
        if state["leak"]: leaked.append(bytearray(b"\x01") * int(LEAK_MB_S * 1024 * 1024))

def hogger():
    while True:
        if state["hog"]:
            hog_duty[0] = min(0.95, hog_duty[0] + 0.01)  # ramp ~ +5%/s with 100 ms slices
            burn(100 * hog_duty[0]); time.sleep(0.1 * (1 - hog_duty[0]) + 0.001)
        else:
            hog_duty[0] = 0.0; time.sleep(0.2)

def metrics():
    now = time.time()
    with lock:
        while window and window[0][0] < now - 10: window.popleft()
        lats = sorted(x[1] for x in window); n = len(lats)
        errs = sum(1 for x in window if not x[2])
    p95 = lats[min(n - 1, int(0.95 * n))] if n else 0.0
    return {"pod": POD, "mem_mb": rss_mb(), "cpu_s": time.process_time(), "p95_ms": p95,
            "rps": n / 10.0, "err_rate": (errs / n) if n else 0.0, "bad_release": BAD, "ts": now}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/metrics": return self._send(200, json.dumps(metrics()))
        if u.path == "/healthz": return self._send(200, "ok", "text/plain")
        if u.path == "/inject":
            f = q.get("fault", [""])[0]
            if f == "memleak": state["leak"] = True
            elif f == "cpuhog": state["hog"] = True
            elif f == "surge": state["surge"] = True
            elif f == "reset": state.update(leak=False, hog=False, surge=False); leaked.clear(); rps_now[0] = BASE_RPS
            else: return self._send(400, '{"error":"unknown fault"}')
            return self._send(200, json.dumps({"ok": True, "state": state}))
        t0 = time.perf_counter(); ok = True
        burn(WORK_MS)
        if BAD:
            delay, error_probability = release_fault_profile(
                time.monotonic() - BAD_STARTED
            )
            time.sleep(delay)
            if random.random() < error_probability:
                ok = False
                print(
                    f"ERROR upstream timeout calling payments-api after {delay * 1000:.0f}ms",
                    flush=True
                )
        ms = (time.perf_counter() - t0) * 1000
        with lock: window.append((time.time(), ms, ok))
        self._send(200 if ok else 500, "ok" if ok else "error", "text/plain")

def loadgen():
    targets = os.getenv("TARGETS", "http://web:80").split(","); i = 0
    def one(url):
        try: urllib.request.urlopen(url, timeout=5).read()
        except Exception: pass
    while True:
        if state["surge"]: rps_now[0] = min(45.0, rps_now[0] + 1.0)
        for _ in range(int(rps_now[0])):
            threading.Thread(target=one, args=(targets[i % len(targets)],), daemon=True).start(); i += 1
            time.sleep(1.0 / max(rps_now[0], 1) * 0.9)
        time.sleep(0.05)

if __name__ == "__main__":
    if MODE == "loadgen": threading.Thread(target=loadgen, daemon=True).start()
    else:
        threading.Thread(target=leaker, daemon=True).start(); threading.Thread(target=hogger, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
