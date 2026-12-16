# Reliability correction build

Changes: Gemini requests use a system instruction plus serialized conversation transcript and JSON-object response mode; HTTP error messages are bounded and the current API key is redacted; HTTP errors no longer consume JSON repair attempts; candidate schema instructions are explicit; metric timestamps are validated against receipt time, not scrape start. Safety catalogue and validation remain strict.

Validation: 49 tests passed across 11 individually executed test modules (including three new regressions). Full discovery timed out; local restart suite not verified. No live Kubernetes or provider API validation was performed in this environment. Gemini compatibility changes are hypotheses, not a confirmed fix for HTTP 400. NVIDIA schema reliability requires live testing.

Unchanged limitations: pending file is an in-flight transaction marker, intentionally cleared after handoff; durable human review across restarts is not implemented. Predictor false alarms, replacement-pod verification and compensation semantics remain unchanged. No changes to prediction thresholds or SPRT guarantees.

Extract into a new folder. Keep the old controller stopped. Set LLM_API_KEY in the terminal without sharing it. Use existing kind-prove cluster; no setup or teardown needed if healthy. Run smoke and then run with --provider gemini --model gemini-3.1-flash-lite --base-url https://generativelanguage.googleapis.com/v1beta/openai --context kind-prove. Wait for calibration before injecting a fault. Preserve prior results separately.
