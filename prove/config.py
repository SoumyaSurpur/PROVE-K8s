CFG = {
    "namespace": "prove", "deployment": "web", "loadgen": "loadgen",
    "slo_ms": 250.0, "mem_limit_mb": 200.0, "cpu_limit": 0.30,   # must match k8s/app.yaml
    "tick_s": 2.0, "window": 10, "horizon_ticks": 15,           # OLS window, forecast horizon (30 s)
    "metric_stale_ticks": 2, "monitoring_blind_ticks": 3,
    "alpha": 0.05, "min_residuals": 25, "margin_floor": 0.03,   # conformal
    "mem_alarm_frac": 0.90, "cpu_alarm_frac": 0.95, "alarm_hits": 2,
    "max_replicas": 5, "min_replicas": 2, "cooldown_s": 45,
    "max_tool_turns": 5, "max_attempts": 2, "max_failed_attempts": 5, "confidence_threshold": 0.5,
    "sprt_alpha": 0.05, "sprt_beta": 0.10, "sprt_max_samples": 30, "sprt_min_samples": 6,
    "recovery_timeout_s": 90, "recovery_stability_samples": 3, "settle_s": 20,
    "provider": "grok", "model": "grok-4.7", "llm_timeout_s": 60, "llm_retries": 2, "llm_backoff_s": 0.5,
    "state_dir": "results",
}
