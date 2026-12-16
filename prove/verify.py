"""Sequential Probability Ratio Test on a stress score (live). Healthy mean/sigma are MEASURED during warm-up."""
import math, statistics

def sprt_step(llr, x, mu0, mu1, sigma):
    return llr + (mu1 - mu0) / sigma ** 2 * (x - (mu0 + mu1) / 2)   # log f(x|degraded)/f(x|healthy)

class Sprt:
    def __init__(self, mu0, sigma, mu1=1.0, alpha=0.05, beta=0.10):
        self.mu0, self.mu1, self.s = mu0, mu1, max(sigma, 0.05)
        self.up, self.lo = math.log((1 - beta) / alpha), math.log(beta / (1 - alpha)); self.llr = 0.0; self.n = 0
    def add(self, x):
        self.n += 1; self.llr = sprt_step(self.llr, x, self.mu0, self.mu1, self.s)
        return "degraded" if self.llr >= self.up else "recovered" if self.llr <= self.lo else "continue"

class RecoverySPRT:
    """Per-trigger recovery test with dependent health checks and relapse stability."""
    def __init__(self, healthy, evidence_ratio, alpha=0.05, beta=0.10, min_samples=6, stability_samples=3):
        if len(healthy) < 2: raise ValueError("at least two healthy calibration samples are required")
        self.mu0 = statistics.mean(healthy); self.sigma = max(statistics.pstdev(healthy) * 1.5, 0.05)
        self.mu1 = max(1.05, min(2.0, float(evidence_ratio)))
        self.sprt = Sprt(self.mu0, self.sigma, self.mu1, alpha, beta)
        self.min_samples, self.stability_samples = min_samples, stability_samples
        self.stable = 0; self.dependent_reason = None

    @property
    def n(self): return self.sprt.n

    @property
    def llr(self): return self.sprt.llr

    def add(self, x, error_rate=0.0, ready=True):
        if error_rate is None or error_rate > 0.05:
            self.dependent_reason = "error rate exceeded 5%"; self.stable = 0; return "degraded"
        if not ready:
            self.dependent_reason = "not all pods are ready"; self.stable = 0; return "degraded"
        self.dependent_reason = None
        state = self.sprt.add(x)
        if state == "degraded": self.stable = 0; return state
        if state == "recovered":
            # A statistical boundary crossing is only a recovery candidate. The
            # triggering metric must also be below its declared SLO/limit.
            if x >= 1.0: self.stable = 0; return "degraded"
            self.stable += 1
            if self.n >= self.min_samples and self.stable >= self.stability_samples: return "recovered"
            return "continue"
        self.stable = 0
        return "continue"
