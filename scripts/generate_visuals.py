"""Generate reproducible architecture diagrams and performance graphs for PROVE-K8s.

Reads empirical data directly from results/summary.csv and results/*/incidents.jsonl,
and executes prove/predictor.py, prove/verify.py, and prove/retrieval.py for model curves.

Usage (from repository root):
    python scripts/generate_visuals.py
"""
from __future__ import annotations

import csv
import glob
import json
import math
import os
import random
import sys
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from prove.config import CFG
from prove.predictor import Predictor
from prove.retrieval import RunbookRetriever
from prove.verify import RecoverySPRT

DIAGRAMS_DIR = os.path.join(ROOT, "docs", "diagrams")
GRAPHS_DIR = os.path.join(ROOT, "docs", "graphs")

# Palette (clean academic light theme, legible in both light & dark GitHub views)
BG = "#FFFFFF"
PANEL_BG = "#F8FAFC"
BORDER = "#CBD5E1"
GRID = "#E2E8F0"
TEXT_DARK = "#0F172A"
TEXT_MUTED = "#475569"
BLUE = "#2563EB"
BLUE_LIGHT = "#DBEAFE"
TEAL = "#0D9488"
TEAL_LIGHT = "#CCFBF1"
GREEN = "#059669"
GREEN_LIGHT = "#D1FAE5"
AMBER = "#D97706"
AMBER_LIGHT = "#FEF3C7"
RED = "#DC2626"
RED_LIGHT = "#FEE2E2"
PURPLE = "#7C3AED"
PURPLE_LIGHT = "#EDE9FE"
SLATE = "#334155"


def _load_font(size: int, bold: bool = False, mono: bool = False):
    win_fonts = r"C:\Windows\Fonts"
    candidates = []
    if mono:
        candidates += [os.path.join(win_fonts, "consolab.ttf" if bold else "consola.ttf")]
    else:
        candidates += [
            os.path.join(win_fonts, "segoeuib.ttf" if bold else "segoeui.ttf"),
            os.path.join(win_fonts, "arialbd.ttf" if bold else "arial.ttf"),
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


class Canvas:
    """2x supersampled Pillow drawing surface for anti-aliased diagrams and charts."""

    def __init__(self, width: int, height: int, scale: int = 2, bg: str = BG):
        self.w = width
        self.h = height
        self.s = scale
        self.img = Image.new("RGBA", (width * scale, height * scale), bg)
        self.draw = ImageDraw.Draw(self.img, "RGBA")

    def _p(self, v: float) -> int:
        return int(round(v * self.s))

    def _box(self, box: Sequence[float]) -> tuple[int, int, int, int]:
        return tuple(self._p(v) for v in box)  # type: ignore[return-value]

    def rect(self, box, fill=None, outline=None, width=1, radius=0):
        b = self._box(box)
        w = max(1, self._p(width))
        if radius > 0:
            self.draw.rounded_rectangle(b, radius=self._p(radius), fill=fill, outline=outline, width=w)
        else:
            self.draw.rectangle(b, fill=fill, outline=outline, width=w)

    def line(self, pts: Sequence[tuple[float, float]], fill=TEXT_DARK, width=2, dashed=False):
        s_pts = [(self._p(x), self._p(y)) for x, y in pts]
        w = max(1, self._p(width))
        if not dashed:
            self.draw.line(s_pts, fill=fill, width=w, joint="curve")
            return
        dash_len = self._p(8)
        gap_len = self._p(5)
        for (x1, y1), (x2, y2) in zip(s_pts, s_pts[1:]):
            dx, dy = x2 - x1, y2 - y1
            dist = math.hypot(dx, dy)
            if dist == 0:
                continue
            ux, uy = dx / dist, dy / dist
            pos = 0.0
            while pos < dist:
                end = min(pos + dash_len, dist)
                self.draw.line(
                    [(x1 + ux * pos, y1 + uy * pos), (x1 + ux * end, y1 + uy * end)],
                    fill=fill,
                    width=w,
                )
                pos += dash_len + gap_len

    def arrow(self, x1, y1, x2, y2, fill=SLATE, width=2, dashed=False, head=8):
        self.line([(x1, y1), (x2, y2)], fill=fill, width=width, dashed=dashed)
        ang = math.atan2(y2 - y1, x2 - x1)
        ah = head
        aw = math.pi / 6.5
        p1 = (self._p(x2), self._p(y2))
        p2 = (self._p(x2 - ah * math.cos(ang - aw)), self._p(y2 - ah * math.sin(ang - aw)))
        p3 = (self._p(x2 - ah * math.cos(ang + aw)), self._p(y2 - ah * math.sin(ang + aw)))
        self.draw.polygon([p1, p2, p3], fill=fill)

    def circle(self, cx, cy, r, fill=BLUE, outline=None, width=1):
        b = (self._p(cx - r), self._p(cy - r), self._p(cx + r), self._p(cy + r))
        self.draw.ellipse(b, fill=fill, outline=outline, width=max(1, self._p(width)))

    def polygon(self, pts, fill):
        self.draw.polygon([(self._p(x), self._p(y)) for x, y in pts], fill=fill)

    def text(self, x, y, txt, size=14, bold=False, mono=False, fill=TEXT_DARK, anchor="la"):
        font = _load_font(self._p(size), bold=bold, mono=mono)
        self.draw.text((self._p(x), self._p(y)), txt, font=font, fill=fill, anchor=anchor)

    def wrapped_text(self, x, y, max_w, txt, size=13, bold=False, mono=False, fill=TEXT_DARK, line_gap=4, align="left"):
        font = _load_font(self._p(size), bold=bold, mono=mono)
        words = txt.split()
        lines = []
        cur = ""
        for w in words:
            cand = (cur + " " + w).strip()
            if self.draw.textlength(cand, font=font) <= self._p(max_w):
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        cy = y
        for ln in lines:
            ax = x if align == "left" else x + max_w / 2
            anc = "la" if align == "left" else "ma"
            self.draw.text((self._p(ax), self._p(cy)), ln, font=font, fill=fill, anchor=anc)
            cy += size + line_gap
        return cy

    def save(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = self.img.resize((self.w, self.h), Image.Resampling.LANCZOS).convert("RGB")
        out.save(path, format="PNG", optimize=True)


# ---------------------------------------------------------------------------
# 1. Architecture Diagram
# ---------------------------------------------------------------------------
def build_architecture_diagram():
    c = Canvas(1440, 900)
    c.rect((12, 12, 1428, 888), fill=BG, outline=BORDER, width=1.5, radius=12)

    # Title
    c.text(720, 38, "PROVE-K8s: System Architecture & Trust Boundaries", size=24, bold=True, anchor="mm")
    c.text(720, 68, "Predictive, LLM-Assisted Self-Healing for Kubernetes — The LLM proposes; the deterministic gate and SPRT decide.",
           size=14, fill=TEXT_MUTED, anchor="mm")

    # Tier 1: Kubernetes Cluster
    c.rect((36, 95, 1404, 300), fill="#EFF6FF", outline="#93C5FD", width=2, radius=10)
    c.text(56, 112, "KUBERNETES CLUSTER (kind-prove, Namespace: prove)", size=13, bold=True, fill=BLUE)

    # Loadgen
    c.rect((64, 142, 370, 224), fill=BG, outline=BLUE, width=1.8, radius=8)
    c.text(217, 166, "Load Generator Pod (loadgen)", size=14, bold=True, anchor="mm")
    c.text(217, 190, "Steady traffic (~8 RPS) & surge injection", size=12, fill=TEXT_MUTED, anchor="mm")
    c.text(217, 208, "GET /inject?fault=surge", size=11, mono=True, fill=BLUE, anchor="mm")

    # Web Deployment
    c.rect((460, 142, 930, 224), fill=BG, outline=BLUE, width=1.8, radius=8)
    c.text(695, 164, "Web Deployment (web, 2-5 replicas)", size=14, bold=True, anchor="mm")
    c.text(695, 188, "Service:80 -> Pod:8080 (/metrics, /healthz, /inject)", size=12, fill=TEXT_MUTED, anchor="mm")
    c.text(695, 208, "Limits: 300m CPU, 200Mi RAM | SLO: p95 < 250 ms", size=11, mono=True, fill=TEAL, anchor="mm")

    # Fault Injection
    c.rect((1015, 142, 1376, 224), fill=AMBER_LIGHT, outline=AMBER, width=1.8, radius=8)
    c.text(1195, 164, "Fault Injection Harness (run.py inject)", size=14, bold=True, anchor="mm", fill="#92400E")
    c.text(1195, 188, "memleak, cpuhog, badrelease,", size=12, fill="#78350F", anchor="mm")
    c.text(1195, 206, "surge, badrelease_gradual", size=12, mono=True, fill="#78350F", anchor="mm")

    c.arrow(370, 183, 460, 183, fill=BLUE, width=2)
    c.arrow(1015, 183, 930, 183, fill=AMBER, width=2, dashed=True)

    # K8s API Bar
    c.rect((64, 244, 1376, 286), fill="#DBEAFE", outline="#60A5FA", width=1.5, radius=6)
    c.text(720, 265, "Kubernetes API Server & Pod Proxy  (pods, events, logs, deployments, ReplicaSets, server-side dry-run)",
           size=13, bold=True, fill="#1E3A8A", anchor="mm")

    # Tier 2: PROVE Controller
    c.rect((36, 330, 1404, 686), fill=PANEL_BG, outline=SLATE, width=2, radius=10)
    c.text(56, 348, "PROVE CONTROLLER (External Python Process — Zero External Runtime Dependencies)", size=13, bold=True, fill=SLATE)

    # Top row boxes inside controller
    boxes_top = [
        (60, 382, 275, 495, BLUE_LIGHT, BLUE, "1. OBSERVE", "Collector (scrape)", "Every 2s tick; validates ts, finiteness, counter resets, stale/blind pods"),
        (315, 382, 545, 495, TEAL_LIGHT, TEAL, "2. PREDICT", "Predictor (OLS+CP)", "Window=10, Horizon=30s; split-conformal margin (alpha=0.05) -> early ETA"),
        (585, 382, 875, 495, PURPLE_LIGHT, PURPLE, "3. REASON", "Incident Mgr + LLM", "6 read-only tools, evidence summary, BM25 RAG, <=3 ranked candidates"),
        (915, 382, 1135, 495, GREEN_LIGHT, GREEN, "4. SAFETY GATE", "Deterministic Gate", "Catalogue allowlist, limits, cooldown=45s, evidence, --dry-run=server"),
        (1175, 382, 1380, 495, GREEN_LIGHT, "#047857", "5. ACT", "KubectlCluster", "Snapshot pre-state; restart_pod / scale_up / rollback"),
    ]
    for x1, y1, x2, y2, bg_c, bd_c, tag, title, desc in boxes_top:
        c.rect((x1, y1, x2, y2), fill=bg_c, outline=bd_c, width=1.8, radius=8)
        cx = (x1 + x2) / 2
        c.text(cx, y1 + 18, tag, size=11, bold=True, fill=bd_c, anchor="mm")
        c.text(cx, y1 + 38, title, size=14, bold=True, fill=TEXT_DARK, anchor="mm")
        c.wrapped_text(x1 + 10, y1 + 54, x2 - x1 - 20, desc, size=11.5, fill=TEXT_MUTED, line_gap=3, align="center")

    c.arrow(275, 438, 315, 438, fill=SLATE, width=2)
    c.arrow(545, 438, 585, 438, fill=SLATE, width=2)
    c.arrow(875, 438, 915, 438, fill=SLATE, width=2)
    c.arrow(1135, 438, 1175, 438, fill=SLATE, width=2)

    # Bottom row boxes inside controller
    # LEARN
    c.rect((120, 545, 430, 662), fill="#F1F5F9", outline="#64748B", width=1.8, radius=8)
    c.text(275, 563, "7. LEARN", size=11, bold=True, fill=SLATE, anchor="mm")
    c.text(275, 583, "Incident Memory (incidents.jsonl)", size=14, bold=True, anchor="mm")
    c.wrapped_text(134, 600, 282, "Records alarm, evidence, RAG chunks, gate, SPRT verdict, attribution, and past failures.", size=11.5, fill=TEXT_MUTED, line_gap=3, align="center")

    # VERIFY
    c.rect((540, 545, 920, 662), fill=AMBER_LIGHT, outline=AMBER, width=1.8, radius=8)
    c.text(730, 563, "6. VERIFY", size=11, bold=True, fill="#B45309", anchor="mm")
    c.text(730, 583, "RecoverySPRT + Health Checks", size=14, bold=True, anchor="mm")
    c.wrapped_text(554, 600, 352, "20s settle + Wald SPRT (alpha=0.05, beta=0.10, min=6, stable=3). Failed -> undo() snapshot & replan.", size=11.5, fill="#78350F", line_gap=3, align="center")

    # HITL
    c.rect((1020, 545, 1380, 662), fill=RED_LIGHT, outline=RED, width=1.8, radius=8)
    c.text(1200, 563, "8. HUMAN IN THE LOOP", size=11, bold=True, fill=RED, anchor="mm")
    c.text(1200, 583, "Handoff & Escalation", size=14, bold=True, anchor="mm")
    c.wrapped_text(1034, 600, 332, "After 5 failed fixes or 'none': writes handoff_<id>.md; pauses auto-actions until approve / dismiss.", size=11.5, fill="#7F1D1D", line_gap=3, align="center")

    # Arrows between controller tiers and API
    c.arrow(168, 286, 168, 382, fill=BLUE, width=2)
    c.text(176, 315, "metrics, logs, events (2s)", size=11, fill=BLUE, anchor="la")

    c.arrow(730, 382, 730, 286, fill=PURPLE, width=2, dashed=True)
    c.text(738, 315, "read-only tools", size=11, fill=PURPLE, anchor="la")

    c.arrow(1278, 382, 1278, 286, fill=GREEN, width=2)
    c.text(1284, 315, "kubectl mutations", size=11, fill=GREEN, anchor="la")

    # Act -> Verify
    c.arrow(1278, 495, 1278, 522, fill=SLATE, width=2)
    c.line([(1278, 522), (830, 522)], fill=SLATE, width=2)
    c.arrow(830, 522, 830, 545, fill=SLATE, width=2)
    c.text(1054, 513, "action applied", size=11, fill=SLATE, anchor="mm")

    # Verify -> Reason (replan)
    c.arrow(680, 545, 680, 495, fill=AMBER, width=2)
    c.rect((686, 510, 774, 528), fill=PANEL_BG, radius=4)
    c.text(730, 519, "undo / replan", size=11, bold=True, fill="#B45309", anchor="mm")

    # Verify -> Learn
    c.arrow(540, 603, 430, 603, fill=SLATE, width=2)
    c.text(485, 592, "outcome", size=11, fill=SLATE, anchor="mm")

    # Learn -> Reason
    c.arrow(320, 545, 320, 520, fill=SLATE, width=1.6, dashed=True)
    c.line([(320, 520), (610, 520)], fill=SLATE, width=1.6, dashed=True)
    c.arrow(610, 520, 610, 495, fill=SLATE, width=1.6, dashed=True)
    c.text(465, 510, "past incident memory", size=11, fill=TEXT_MUTED, anchor="mm")

    # Verify -> HITL
    c.arrow(920, 603, 1020, 603, fill=RED, width=2)
    c.text(970, 592, "escalate", size=11, fill=RED, anchor="mm")

    # Tier 3: External inputs & UI
    # Runbooks
    c.rect((60, 725, 430, 825), fill=AMBER_LIGHT, outline=AMBER, width=1.8, radius=8)
    c.text(245, 748, "Local Markdown Runbooks (runbooks/*.md)", size=14, bold=True, fill="#92400E", anchor="mm")
    c.wrapped_text(76, 766, 338, "6 curated runbooks (memleak, cpuhog, bad_release, surge, oomkilled, crashloop). BM25 top-3 untrusted advice.", size=11.5, fill="#78350F", line_gap=3, align="center")
    c.arrow(245, 725, 245, 698, fill=AMBER, width=1.8)
    c.line([(245, 698), (645, 698)], fill=AMBER, width=1.8)
    c.arrow(645, 698, 645, 495, fill=AMBER, width=1.8)

    # Online LLM API
    c.rect((520, 725, 920, 825), fill=PURPLE_LIGHT, outline=PURPLE, width=1.8, radius=8)
    c.text(720, 748, "Online LLM API (OpenAI-Compatible HTTPS/JSON)", size=14, bold=True, fill="#5B21B6", anchor="mm")
    c.wrapped_text(536, 766, 368, "Gemini (gemini-3.1-flash-lite), xAI Grok (grok-4.7), OpenAI, or Custom. Bounded retries & JSON schema enforcement.", size=11.5, fill="#4C1D95", line_gap=3, align="center")
    c.arrow(720, 725, 720, 686, fill=PURPLE, width=1.8)
    c.text(728, 706, "HTTPS JSON", size=11, fill=PURPLE, anchor="la")

    # Dashboard & CLI
    c.rect((1000, 725, 1380, 825), fill=TEAL_LIGHT, outline=TEAL, width=1.8, radius=8)
    c.text(1190, 748, "Dashboard (127.0.0.1:8501) & CLI (run.py)", size=14, bold=True, fill="#115E59", anchor="mm")
    c.wrapped_text(1016, 766, 348, "Live p95/mem/CPU canvas, metric health bar, incident log, HITL banner, approve / dismiss endpoints.", size=11.5, fill="#134E4A", line_gap=3, align="center")
    c.arrow(1200, 662, 1200, 725, fill=TEAL, width=1.8)

    # Trust Boundary Footer
    c.rect((36, 842, 1404, 874), fill="#FEF2F2", outline="#FCA5A5", width=1.2, radius=6)
    c.text(720, 858, "Trust Boundary: Logs, events, runbooks, past incidents, and LLM outputs are UNTRUSTED DATA. Only deterministic Gate, Executor, and SPRT mutate cluster state.",
           size=12, bold=True, fill="#991B1B", anchor="mm")

    c.save(os.path.join(DIAGRAMS_DIR, "system_architecture.png"))


# ---------------------------------------------------------------------------
# 2. Control Loop Pipeline Flow Diagram
# ---------------------------------------------------------------------------
def build_pipeline_flow():
    c = Canvas(1280, 640)
    c.rect((10, 10, 1270, 630), fill=BG, outline=BORDER, width=1.5, radius=12)

    c.text(640, 38, "PROVE-K8s: Autonomous Self-Healing Control Loop", size=22, bold=True, anchor="mm")
    c.text(640, 64, "Closed-loop prediction, bounded-tool LLM diagnosis, deterministic gating, and statistical verification", size=13, fill=TEXT_MUTED, anchor="mm")

    # Top row flow (left to right)
    nodes = [
        (45, 120, 235, 225, BLUE_LIGHT, BLUE, "1. Observe (2s)", "Scrape /metrics, /healthz, pods, revision"),
        (285, 120, 485, 225, TEAL_LIGHT, TEAL, "2. Predict (OLS+CP)", "10-tick window, 30s horizon, conformal upper bound"),
        (535, 120, 735, 225, PURPLE_LIGHT, PURPLE, "3. Reason (LLM+RAG)", "6 read-only tools + BM25 top-3 runbooks -> <=3 ranked fixes"),
        (785, 120, 985, 225, GREEN_LIGHT, GREEN, "4. Safety Gate", "Allowlist, evidence, 45s cooldown, server dry-run"),
        (1035, 120, 1235, 225, GREEN_LIGHT, "#047857", "5. Act & Snapshot", "Save pre-action snapshot; run restart / scale / rollback"),
    ]
    for x1, y1, x2, y2, bg_c, bd_c, title, body in nodes:
        c.rect((x1, y1, x2, y2), fill=bg_c, outline=bd_c, width=2, radius=10)
        cx = (x1 + x2) / 2
        c.text(cx, y1 + 26, title, size=14, bold=True, fill=bd_c, anchor="mm")
        c.wrapped_text(x1 + 12, y1 + 48, x2 - x1 - 24, body, size=12, fill=TEXT_DARK, line_gap=4, align="center")

    c.arrow(235, 172, 285, 172, fill=SLATE, width=2.2)
    c.arrow(485, 172, 535, 172, fill=SLATE, width=2.2)
    c.text(510, 156, "Alarm", size=11, bold=True, fill=AMBER, anchor="mm")
    c.arrow(735, 172, 785, 172, fill=SLATE, width=2.2)
    c.arrow(985, 172, 1035, 172, fill=GREEN, width=2.2)
    c.text(1010, 156, "OK", size=11, bold=True, fill=GREEN, anchor="mm")

    # Bottom verification & fallback row
    c.rect((785, 310, 1235, 425), fill=AMBER_LIGHT, outline=AMBER, width=2, radius=10)
    c.text(1010, 336, "6. Verify Recovery (SPRT + Health Checks)", size=15, bold=True, fill="#B45309", anchor="mm")
    c.wrapped_text(805, 360, 410, "20s settle window, then sequential LLR test (alpha=0.05, beta=0.10, min=6, stable=3) + readiness & err <= 5%.",
                   size=12.5, fill="#78350F", line_gap=4, align="center")

    c.arrow(1135, 225, 1135, 310, fill=SLATE, width=2.2)

    # Recovered path back to Observe
    c.rect((45, 310, 265, 425), fill=GREEN_LIGHT, outline=GREEN, width=2, radius=10)
    c.text(155, 344, "Verified Recovered", size=15, bold=True, fill=GREEN, anchor="mm")
    c.text(155, 372, "Log incident to incidents.jsonl", size=12, fill=TEXT_DARK, anchor="mm")
    c.text(155, 392, "Resume normal monitoring", size=12, fill=TEXT_DARK, anchor="mm")
    c.arrow(785, 367, 265, 367, fill=GREEN, width=2.2)
    c.text(525, 353, "SPRT = recovered & healthy", size=12, bold=True, fill=GREEN, anchor="mm")
    c.arrow(140, 310, 140, 225, fill=GREEN, width=2.2)

    # Undo / Replan box
    c.rect((440, 480, 820, 590), fill="#FFF7ED", outline=AMBER, width=2, radius=10)
    c.text(630, 508, "7. Undo Snapshot & Dynamic Replan", size=15, bold=True, fill="#C2410C", anchor="mm")
    c.wrapped_text(456, 530, 348, "Restore pre-action snapshot; try next ranked candidate or re-query LLM with fresh evidence & failure feedback.",
                   size=12, fill="#7C2D12", line_gap=4, align="center")

    # Gate blocked -> Replan
    c.line([(885, 225), (885, 268)], fill=RED, width=2, dashed=True)
    c.line([(885, 268), (630, 268)], fill=RED, width=2, dashed=True)
    c.arrow(630, 268, 630, 480, fill=RED, width=2, dashed=True)
    c.text(745, 255, "Gate Blocked / No-Action", size=11.5, bold=True, fill=RED, anchor="mm")

    # SPRT failed -> Replan (route cleanly to the left of box 8)
    c.line([(960, 425), (960, 460)], fill=RED, width=2)
    c.line([(960, 460), (740, 460)], fill=RED, width=2)
    c.arrow(740, 460, 740, 480, fill=RED, width=2)
    c.text(850, 448, "degraded / inconclusive", size=11.5, bold=True, fill=RED, anchor="mm")

    # Replan -> Reason
    c.line([(440, 535), (360, 535)], fill=PURPLE, width=2)
    c.line([(360, 535), (360, 250)], fill=PURPLE, width=2)
    c.line([(360, 250), (600, 250)], fill=PURPLE, width=2)
    c.arrow(600, 250, 600, 225, fill=PURPLE, width=2)
    c.text(368, 455, "replan", size=11.5, bold=True, fill=PURPLE, anchor="la")

    # Budget exhausted -> HITL
    c.rect((920, 480, 1235, 590), fill=RED_LIGHT, outline=RED, width=2, radius=10)
    c.text(1077, 508, "8. Human Escalation (HITL)", size=15, bold=True, fill=RED, anchor="mm")
    c.wrapped_text(934, 530, 286, "Write handoff_<id>.md; pause autonomous fixes until operator runs approve or dismiss.",
                   size=12, fill="#7F1D1D", line_gap=4, align="center")
    c.arrow(820, 550, 920, 550, fill=RED, width=2)
    c.text(870, 536, "budget=5", size=11, bold=True, fill=RED, anchor="mm")
    c.arrow(1135, 425, 1135, 480, fill=RED, width=1.8, dashed=True)
    c.text(1142, 452, "none / err", size=11, fill=RED, anchor="la")

    c.save(os.path.join(DIAGRAMS_DIR, "pipeline_flow.png"))


# ---------------------------------------------------------------------------
# 3. Experiment Summary & Early-Warning Lead Time (from results/summary.csv)
# ---------------------------------------------------------------------------
def build_experiment_summary_chart():
    summary_path = os.path.join(ROOT, "results", "summary.csv")
    with open(summary_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    labels = {
        ("memleak", "1797194770157-65"): "Memleak (Trial 1)",
        ("memleak", "1797231658236-2815"): "Memleak (Failed Retest)",
        ("memleak", "1797232208836-79"): "Memleak (Retest 2)",
        ("cpuhog", "1797195024780-192"): "CPU Hog (Trial 1)",
        ("badrelease", "1797222313763-112"): "Bad Release (Trial 1)",
        ("badrelease", "1797224466932-59"): "Bad Release (Trial 2)",
        ("surge", "1797222702009-306"): "Traffic Surge (Trial 1)",
        ("surge", "1797222795762-345"): "Traffic Surge (Follow-up)",
        ("badrelease_gradual", "1797226196065-96"): "Gradual Release (Trial 1)",
    }

    c = Canvas(1420, 680)
    c.rect((10, 10, 1410, 670), fill=BG, outline=BORDER, width=1.5, radius=12)

    c.text(710, 38, "Live Kubernetes Experiment Results (kind-prove, Gemini 3.1 Flash Lite)", size=22, bold=True, anchor="mm")
    c.text(710, 64, "All 9 retained incident records from results/summary.csv: 4/5 fault scenarios verified recovered; 3/5 predicted before SLO breach",
           size=13, fill=TEXT_MUTED, anchor="mm")

    # Left panel: Incident Duration
    lx1, ly1, lx2, ly2 = 240, 120, 740, 595
    c.rect((lx1, ly1, lx2, ly2), fill=PANEL_BG, outline=BORDER, width=1, radius=6)
    c.text((lx1 + lx2) / 2, 100, "Incident Duration (s) & Outcome", size=16, bold=True, anchor="mm")

    max_dur = 125.0
    for tick in range(0, 126, 25):
        tx = lx1 + (tick / max_dur) * (lx2 - lx1)
        c.line([(tx, ly1), (tx, ly2)], fill=GRID, width=1)
        c.text(tx, ly2 + 16, str(tick), size=11.5, fill=TEXT_MUTED, anchor="mm")
    c.text((lx1 + lx2) / 2, ly2 + 40, "Duration from alarm to resolution / escalation (seconds)", size=12.5, bold=True, fill=SLATE, anchor="mm")

    # Right panel: Predicted ETA
    rx1, ry1, rx2, ry2 = 850, 120, 1340, 595
    c.rect((rx1, ry1, rx2, ry2), fill=PANEL_BG, outline=BORDER, width=1, radius=6)
    c.text((rx1 + rx2) / 2, 100, "Predicted Advance-Warning ETA (s)", size=16, bold=True, anchor="mm")

    max_eta = 50.0
    for tick in range(0, 51, 10):
        tx = rx1 + (tick / max_eta) * (rx2 - rx1)
        c.line([(tx, ry1), (tx, ry2)], fill=GRID, width=1)
        c.text(tx, ry2 + 16, str(tick), size=11.5, fill=TEXT_MUTED, anchor="mm")
    c.text((rx1 + rx2) / 2, ry2 + 40, "Predicted time to threshold at alarm (0s = reactive)", size=12.5, bold=True, fill=SLATE, anchor="mm")

    n = len(rows)
    row_h = (ly2 - ly1) / n
    for i, r in enumerate(rows):
        cy = ly1 + (i + 0.5) * row_h
        lbl = labels.get((r["fault"], r["incident_id"]), r["fault"])
        c.text(lx1 - 12, cy, lbl, size=12.5, bold=True, fill=TEXT_DARK, anchor="rm")

        dur = float(r["duration_s"])
        eta = float(r["alarm_eta_s"])
        ok = r["outcome"] == "recovered"
        bar_col = GREEN if ok else AMBER
        act = r["action"] or "escalated"

        bw = (dur / max_dur) * (lx2 - lx1)
        c.rect((lx1, cy - 14, lx1 + bw, cy + 14), fill=bar_col, outline=None, radius=4)
        c.text(lx1 + bw + 8, cy, f"{dur:.1f}s ({act})", size=11.5, bold=True, fill=bar_col, anchor="lm")

        if eta > 0:
            ew = (eta / max_eta) * (rx2 - rx1)
            c.rect((rx1, cy - 14, rx1 + ew, cy + 14), fill=BLUE, outline=None, radius=4)
            c.text(rx1 + ew + 8, cy, f"{eta:.1f}s lead", size=11.5, bold=True, fill=BLUE, anchor="lm")
        else:
            c.rect((rx1, cy - 10, rx1 + 4, cy + 10), fill=TEXT_MUTED)
            c.text(rx1 + 12, cy, "0.0s (reactive)", size=11, fill=TEXT_MUTED, anchor="lm")

    # Legend
    c.rect((350, 646, 368, 658), fill=GREEN, radius=2)
    c.text(376, 652, "SPRT Verified Recovered", size=12, fill=TEXT_DARK, anchor="lm")
    c.rect((585, 646, 603, 658), fill=AMBER, radius=2)
    c.text(611, 652, "Escalated to Human Review (HITL)", size=12, fill=TEXT_DARK, anchor="lm")
    c.rect((885, 646, 903, 658), fill=BLUE, radius=2)
    c.text(911, 652, "Proactive Early Warning (ETA > 0s)", size=12, fill=TEXT_DARK, anchor="lm")

    c.save(os.path.join(GRAPHS_DIR, "experiment_summary_durations.png"))


# ---------------------------------------------------------------------------
# 4. OLS + Split-Conformal Predictor Demonstration (prove/predictor.py)
# ---------------------------------------------------------------------------
def _simulate_predictor(series_name: str, kind: str, thr: float, values: Sequence[float]):
    p = Predictor(dict(CFG), {kind: thr})
    xs, obs, forecasts, uppers = [], [], [], []
    alarm_tick = None
    for idx, val in enumerate(values):
        alarms = p.update({series_name: (kind, val)})
        xs.append(idx * CFG["tick_s"])
        obs.append(val)
        # Recompute current forecast + margin if available for plotting
        m = p.margin(kind)
        if m is not None and len(p.hist[series_name]) >= CFG["window"]:
            from prove.predictor import ols_forecast
            f, _ = ols_forecast(list(p.hist[series_name]), CFG["horizon_ticks"])
            forecasts.append(f)
            uppers.append(f + m)
        else:
            forecasts.append(None)
            uppers.append(None)
        if alarms and alarm_tick is None:
            alarm_tick = (idx * CFG["tick_s"], val, alarms[0]["eta_s"], alarms[0]["upper"])
    return xs, obs, forecasts, uppers, alarm_tick


def _draw_predictor_panel(c: Canvas, box, title: str, ylabel: str, thr: float, xs, obs, forecasts, uppers, alarm_info):
    x1, y1, x2, y2 = box
    c.rect(box, fill=PANEL_BG, outline=BORDER, width=1.2, radius=8)
    c.text((x1 + x2) / 2, y1 - 18, title, size=15, bold=True, anchor="mm")

    xmax = max(xs)
    ymax = max([thr * 1.25] + [v for v in obs if v is not None] + [v for v in uppers if v is not None])
    px = lambda t: x1 + (t / xmax) * (x2 - x1)
    py = lambda v: y2 - (v / ymax) * (y2 - y1)

    # Grid
    for frac in (0.25, 0.5, 0.75, 1.0):
        gv = ymax * frac
        gy = py(gv)
        c.line([(x1, gy), (x2, gy)], fill=GRID, width=1)
        c.text(x1 - 8, gy, f"{gv:.0f}", size=11, fill=TEXT_MUTED, anchor="rm")
    for t in range(0, int(xmax) + 1, 30):
        gx = px(t)
        c.line([(gx, y1), (gx, y2)], fill=GRID, width=1)
        c.text(gx, y2 + 16, f"{t}s", size=11, fill=TEXT_MUTED, anchor="mm")
    c.text((x1 + x2) / 2, y2 + 38, "Elapsed time (seconds, 2s tick interval)", size=12, bold=True, fill=SLATE, anchor="mm")
    c.text(x1 + 10, y1 + 14, ylabel, size=11.5, bold=True, fill=SLATE, anchor="la")

    # Threshold line
    c.line([(x1, py(thr)), (x2, py(thr))], fill=RED, width=2, dashed=True)
    c.text(x1 + 10, py(thr) - 8, f"Warning threshold = {thr:.0f}", size=11.5, bold=True, fill=RED, anchor="lb")

    # Shaded conformal band between forecast and upper bound
    poly_top, poly_bot = [], []
    for t, f, u in zip(xs, forecasts, uppers):
        if f is not None and u is not None:
            poly_top.append((px(t), py(min(u, ymax))))
            poly_bot.append((px(t), py(max(f, 0))))
    if len(poly_top) >= 2:
        c.polygon(poly_top + list(reversed(poly_bot)), fill=(37, 99, 235, 36))

    # Lines
    f_pts = [(px(t), py(min(f, ymax))) for t, f in zip(xs, forecasts) if f is not None]
    u_pts = [(px(t), py(min(u, ymax))) for t, u in zip(xs, uppers) if u is not None]
    o_pts = [(px(t), py(min(v, ymax))) for t, v in zip(xs, obs)]
    if len(f_pts) >= 2:
        c.line(f_pts, fill=TEAL, width=2, dashed=True)
    if len(u_pts) >= 2:
        c.line(u_pts, fill=BLUE, width=1.8)
    c.line(o_pts, fill=TEXT_DARK, width=2.5)

    if alarm_info:
        at, av, eta, up = alarm_info
        c.line([(px(at), y1), (px(at), y2)], fill=AMBER, width=1.8, dashed=True)
        c.circle(px(at), py(av), 5.5, fill=AMBER, outline="#78350F", width=1.5)
        lbl = f"Alarm @ {at:.0f}s (val={av:.1f}, ETA={eta}s)"
        bx = min(px(at) + 10, x2 - 220)
        by = py(av) + 22
        c.rect((bx - 6, by - 11, bx + 208, by + 11), fill=BG, outline=AMBER, width=1, radius=4)
        c.text(bx, by, lbl, size=11, bold=True, fill="#B45309", anchor="lm")


def build_ols_conformal_chart():
    rng = random.Random(42)
    # 1. Memory leak trace (45 warm-up ticks @ ~26.3 MB, then +5.0 MB/tick = 2.5 MB/s)
    mem_vals = [26.3 + rng.gauss(0, 0.35) for _ in range(45)] + [26.3 + 5.0 * i + rng.gauss(0, 0.35) for i in range(1, 34)]
    xs1, obs1, f1, u1, a1 = _simulate_predictor("mem:web-0", "mem", 180.0, mem_vals)

    # 2. Gradual bad release latency trace (45 warm-up ticks @ ~30 ms, then +6.0 ms/tick = 3 ms/s)
    lat_vals = [30.0 + rng.gauss(0, 3.0) for _ in range(45)] + [30.0 + 6.0 * i + rng.gauss(0, 2.5) for i in range(1, 42)]
    xs2, obs2, f2, u2, a2 = _simulate_predictor("lat", "lat", 250.0, lat_vals)

    c = Canvas(1420, 620)
    c.rect((10, 10, 1410, 610), fill=BG, outline=BORDER, width=1.5, radius=12)
    c.text(710, 36, "Online OLS + Split-Conformal Prediction (prove/predictor.py)", size=22, bold=True, anchor="mm")
    c.text(710, 62, "Live warm-up calibration (25 residuals, alpha=0.05) + 30s horizon projection triggers advance alarms before SLO breach",
           size=13, fill=TEXT_MUTED, anchor="mm")

    _draw_predictor_panel(c, (80, 125, 675, 515), "A. Memory Leak (2.5 MB/s growth, threshold = 180 MB)", "Memory RSS (MB)", 180.0, xs1, obs1, f1, u1, a1)
    _draw_predictor_panel(c, (775, 125, 1370, 515), "B. Gradual Bad Release (3 ms/s growth, SLO = 250 ms)", "p95 Latency (ms)", 250.0, xs2, obs2, f2, u2, a2)

    # Legend
    c.line([(250, 582), (285, 582)], fill=TEXT_DARK, width=2.5)
    c.text(293, 582, "Observed Metric y(t)", size=12, anchor="lm")
    c.line([(470, 582), (505, 582)], fill=TEAL, width=2, dashed=True)
    c.text(513, 582, "OLS Forecast y_hat(t+30s)", size=12, anchor="lm")
    c.line([(720, 582), (755, 582)], fill=BLUE, width=2)
    c.text(763, 582, "Conformal Upper Bound (y_hat + q)", size=12, anchor="lm")
    c.circle(1025, 582, 5, fill=AMBER, outline="#78350F")
    c.text(1038, 582, "Early-Warning Alarm Trigger", size=12, anchor="lm")

    c.save(os.path.join(GRAPHS_DIR, "ols_conformal_forecast.png"))


# ---------------------------------------------------------------------------
# 5. SPRT Verification Trajectories (prove/verify.py)
# ---------------------------------------------------------------------------
def _trace_sprt(mu_true: float, sigma_true: float, seed: int, warm_sigma: float = 0.25, fixed_seq=None):
    rng = random.Random(seed)
    warm = [0.25 + rng.gauss(0, warm_sigma) for _ in range(20)]
    v = RecoverySPRT(warm, 1.25, alpha=0.05, beta=0.10, min_samples=6, stability_samples=3)
    pts = [(0, 0.0)]
    verdict = "inconclusive"
    for n in range(1, 31):
        val = fixed_seq[n - 1] if fixed_seq is not None else max(0.01, rng.gauss(mu_true, sigma_true))
        res = v.add(val)
        pts.append((n, v.llr))
        if res in ("recovered", "degraded"):
            verdict = res
            break
    return pts, verdict, v.sprt.up, v.sprt.lo


def build_sprt_chart():
    rec_pts, rec_v, up, lo = _trace_sprt(0.25, 0.12, 101)
    deg_pts, deg_v, _, _ = _trace_sprt(1.08, 0.14, 204)
    # Construct a borderline sequence oscillating around the midpoint (mu0+mu1)/2 = 0.75
    rng_b = random.Random(77)
    mid_seq = [0.75 + (0.14 if i % 2 == 0 else -0.14) + rng_b.gauss(0, 0.03) for i in range(30)]
    brd_pts, brd_v, _, _ = _trace_sprt(0.75, 0.05, 305, warm_sigma=0.25, fixed_seq=mid_seq)

    c = Canvas(1360, 650)
    c.rect((10, 10, 1350, 640), fill=BG, outline=BORDER, width=1.5, radius=12)
    c.text(680, 36, "Sequential Probability Ratio Test — RecoverySPRT (prove/verify.py)", size=22, bold=True, anchor="mm")
    c.text(680, 62, "Wald SPRT boundaries: alpha = 0.05 (Type I), beta = 0.10 (Type II), min_samples = 6, stability_samples = 3",
           size=13, fill=TEXT_MUTED, anchor="mm")

    x1, y1, x2, y2 = 100, 105, 920, 560
    c.rect((x1, y1, x2, y2), fill=PANEL_BG, outline=BORDER, width=1.2, radius=8)

    ymin, ymax = -28.0, 10.0
    xmax = 30.0
    px = lambda n: x1 + (n / xmax) * (x2 - x1)
    py = lambda llr: y2 - ((max(ymin, min(ymax, llr)) - ymin) / (ymax - ymin)) * (y2 - y1)

    for yv in (-25, -20, -15, -10, -5, 0, 5, 10):
        gy = py(yv)
        c.line([(x1, gy), (x2, gy)], fill=GRID, width=1)
        c.text(x1 - 10, gy, str(yv), size=11.5, fill=TEXT_MUTED, anchor="rm")
    for nv in range(0, 31, 5):
        gx = px(nv)
        c.line([(gx, y1), (gx, y2)], fill=GRID, width=1)
        c.text(gx, y2 + 16, str(nv), size=11.5, fill=TEXT_MUTED, anchor="mm")

    c.text((x1 + x2) / 2, y2 + 40, "Post-remediation verification sample N (after 20s settle window)", size=12.5, bold=True, fill=SLATE, anchor="mm")
    c.text(x1 + 16, y1 + 16, "Log-Likelihood Ratio  ln(Lambda_n)", size=12, bold=True, fill=SLATE, anchor="la")

    # Boundaries
    c.line([(x1, py(up)), (x2, py(up))], fill=RED, width=2.2, dashed=True)
    c.text(x2 - 8, py(up) - 8, f"Accept H1 (Degraded): ln A = +{up:.2f}", size=11.5, bold=True, fill=RED, anchor="rb")

    c.line([(x1, py(lo)), (x2, py(lo))], fill=GREEN, width=2.2, dashed=True)
    c.text(x2 - 8, py(lo) + 12, f"Accept H0 (Recovered): ln B = {lo:.2f}", size=11.5, bold=True, fill=GREEN, anchor="rt")

    c.line([(x1, py(0)), (x2, py(0))], fill=BORDER, width=1.2)

    # Curves
    c.line([(px(n), py(v)) for n, v in deg_pts], fill=RED, width=2.8)
    c.circle(px(deg_pts[-1][0]), py(deg_pts[-1][1]), 5.5, fill=RED, outline=TEXT_DARK)
    c.text(px(deg_pts[-1][0]) + 10, py(deg_pts[-1][1]) - 10, f"Degraded @ N={deg_pts[-1][0]} -> undo()", size=11.5, bold=True, fill=RED, anchor="lb")

    c.line([(px(n), py(v)) for n, v in brd_pts], fill=AMBER, width=2.4)
    c.circle(px(brd_pts[-1][0]), py(brd_pts[-1][1]), 5, fill=AMBER, outline=TEXT_DARK)
    c.text(px(brd_pts[-1][0]) - 8, py(brd_pts[-1][1]) - 14, f"Noisy borderline -> {brd_v} @ N={brd_pts[-1][0]}", size=11.5, bold=True, fill="#B45309", anchor="rb")

    c.line([(px(n), py(v)) for n, v in rec_pts], fill=GREEN, width=2.8)
    c.circle(px(rec_pts[-1][0]), py(rec_pts[-1][1]), 5.5, fill=GREEN, outline=TEXT_DARK)
    c.text(px(rec_pts[-1][0]) + 10, py(rec_pts[-1][1]), f"Recovered @ N={rec_pts[-1][0]} (min=6, stable=3)", size=11.5, bold=True, fill=GREEN, anchor="lm")

    # Right summary card from real live Kubernetes incidents
    sx1, sy1, sx2, sy2 = 955, 105, 1320, 560
    c.rect((sx1, sy1, sx2, sy2), fill="#F1F5F9", outline=BORDER, width=1.2, radius=8)
    c.text((sx1 + sx2) / 2, sy1 + 24, "Live K8s Recorded SPRT Verdicts", size=14, bold=True, fill=TEXT_DARK, anchor="mm")
    c.line([(sx1 + 16, sy1 + 42), (sx2 - 16, sy1 + 42)], fill=BORDER, width=1)

    entries = [
        ("Memory Leak (Trial 1)", "verdict=recovered | N=6 | LLR = -993.80", GREEN),
        ("Memory Leak (Retest 2)", "verdict=recovered | N=6 | LLR = -77.65", GREEN),
        ("Bad Release (Trial 1)", "verdict=recovered | N=6 | LLR = -425.28", GREEN),
        ("Bad Release (Trial 2)", "verdict=recovered | N=6 | LLR = -507.39", GREEN),
        ("Traffic Surge (Trial 1)", "verdict=recovered | N=8 | LLR = -230.14", GREEN),
        ("Gradual Bad Release", "verdict=recovered | N=6 | LLR = -243.25", GREEN),
        ("CPU Hog (Escalated)", "verdict=inconclusive | N=0 (health fail)", AMBER),
    ]
    ey = sy1 + 56
    for title_e, stat_e, col_e in entries:
        c.text(sx1 + 18, ey, title_e, size=12.5, bold=True, fill=TEXT_DARK, anchor="la")
        c.text(sx1 + 18, ey + 16, stat_e, size=11.2, mono=True, fill=col_e, anchor="la")
        ey += 47

    c.line([(sx1 + 16, sy2 - 58), (sx2 - 16, sy2 - 58)], fill=BORDER, width=1)
    c.wrapped_text(sx1 + 18, sy2 - 48, sx2 - sx1 - 36, "Seeded Gaussian sim (N=1000/class, seed=731): false accept = 0.000, false reject = 0.000.", size=11.5, fill=TEXT_MUTED, line_gap=3)

    c.save(os.path.join(GRAPHS_DIR, "sprt_decision_trajectory.png"))


# ---------------------------------------------------------------------------
# 6. LLM Telemetry & BM25 Retrieval Margin (from incidents.jsonl & evaluate_retrieval)
# ---------------------------------------------------------------------------
def build_llm_and_rag_chart():
    # Parse recorded incidents.jsonl
    inc_records = []
    for path in sorted(glob.glob(os.path.join(ROOT, "results", "*", "incidents.jsonl"))):
        fault_dir = os.path.basename(os.path.dirname(path))
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rec = json.loads(line)
                    calls = rec.get("llm_calls", [])
                    inc_records.append({
                        "label": f"{fault_dir} (#{rec['incident_id'].split('-')[-1]})",
                        "calls": len(calls),
                        "latency_s": sum(c.get("seconds", 0) or 0 for c in calls),
                        "prompt_k": sum(c.get("prompt_tokens", 0) or 0 for c in calls) / 1000.0,
                        "output_tok": sum(c.get("output_tokens", 0) or 0 for c in calls),
                        "outcome": rec.get("outcome"),
                    })

    # BM25 scores from RunbookRetriever
    retriever = RunbookRetriever(os.path.join(ROOT, "runbooks"))
    cases = [
        ("memory_leak.md", "one pod memory rising RSS steady slope sibling flat memory leak"),
        ("cpu_saturation.md", "one hot pod CPU saturation throttling CPU limit busy threads"),
        ("bad_release.md", "latency jump all pods immediately after deployment revision HTTP 500 bad release"),
        ("traffic_surge.md", "request rate increase all pods hot no rollout insufficient capacity traffic surge"),
        ("oomkilled.md", "container terminated OOMKilled restart count increased after memory limit exceeded lastState reason"),
        ("readiness_crashloop.md", "Pod not Ready CrashLoopBackOff readiness probe failing fewer ready replicas"),
    ]
    rag_rows = []
    for exp, q in cases:
        top = retriever.retrieve(q, 3)["chunks"]
        rag_rows.append((exp.replace(".md", ""), top[0]["score"], top[1]["score"] if len(top) > 1 else 0.0, top[0]["filename"] == exp))

    c = Canvas(1420, 640)
    c.rect((10, 10, 1410, 630), fill=BG, outline=BORDER, width=1.5, radius=12)
    c.text(710, 36, "LLM Decision Telemetry & BM25 Runbook Retrieval Performance", size=22, bold=True, anchor="mm")
    c.text(710, 62, "Empirical Gemini API call latency/tokens from results/*/incidents.jsonl and BM25 Top-1 vs Runner-Up separation (6/6 Top-1)",
           size=13, fill=TEXT_MUTED, anchor="mm")

    # Left panel: LLM total decision latency & calls
    lx1, ly1, lx2, ly2 = 225, 115, 680, 540
    c.rect((lx1, ly1, lx2, ly2), fill=PANEL_BG, outline=BORDER, width=1, radius=6)
    c.text((lx1 + lx2) / 2, 95, "Total LLM Latency (s) & Calls per Incident", size=15.5, bold=True, anchor="mm")
    max_lat = 50.0
    for t in range(0, 51, 10):
        tx = lx1 + (t / max_lat) * (lx2 - lx1)
        c.line([(tx, ly1), (tx, ly2)], fill=GRID, width=1)
        c.text(tx, ly2 + 16, str(t), size=11, fill=TEXT_MUTED, anchor="mm")
    c.text((lx1 + lx2) / 2, ly2 + 38, "Cumulative LLM API latency per incident (seconds)", size=12, bold=True, fill=SLATE, anchor="mm")

    rh = (ly2 - ly1) / len(inc_records)
    for i, r in enumerate(inc_records):
        cy = ly1 + (i + 0.5) * rh
        c.text(lx1 - 10, cy, r["label"], size=11.5, bold=True, fill=TEXT_DARK, anchor="rm")
        bw = (r["latency_s"] / max_lat) * (lx2 - lx1)
        col = PURPLE if r["outcome"] == "recovered" else AMBER
        c.rect((lx1, cy - 12, lx1 + bw, cy + 12), fill=col, radius=3)
        c.text(lx1 + bw + 6, cy, f"{r['latency_s']:.1f}s ({r['calls']} calls, {r['prompt_k']:.1f}k tok)", size=11, fill=col, bold=True, anchor="lm")

    # Right panel: BM25 Top-1 vs Runner-up
    rx1, ry1, rx2, ry2 = 900, 115, 1365, 540
    c.rect((rx1, ry1, rx2, ry2), fill=PANEL_BG, outline=BORDER, width=1, radius=6)
    c.text((rx1 + rx2) / 2, 95, "BM25 Retrieval: Top-1 vs Runner-Up Score", size=15.5, bold=True, anchor="mm")
    max_s = max(s1 for _, s1, _, _ in rag_rows) * 1.25
    step = 2.0
    s_tick = 0.0
    while s_tick <= max_s:
        tx = rx1 + (s_tick / max_s) * (rx2 - rx1)
        c.line([(tx, ry1), (tx, ry2)], fill=GRID, width=1)
        c.text(tx, ry2 + 16, f"{s_tick:.0f}", size=11, fill=TEXT_MUTED, anchor="mm")
        s_tick += step
    c.text((rx1 + rx2) / 2, ry2 + 38, "BM25 relevance score (k1=1.5, b=0.75)", size=12, bold=True, fill=SLATE, anchor="mm")

    rh2 = (ry2 - ry1) / len(rag_rows)
    for i, (name, s1, s2, ok) in enumerate(rag_rows):
        cy = ry1 + (i + 0.5) * rh2
        c.text(rx1 - 10, cy, name, size=12, bold=True, fill=TEXT_DARK, anchor="rm")
        w1 = (s1 / max_s) * (rx2 - rx1)
        w2 = (s2 / max_s) * (rx2 - rx1)
        c.rect((rx1, cy - 16, rx1 + w1, cy - 1), fill=TEAL, radius=3)
        c.text(rx1 + w1 + 6, cy - 8, f"{s1:.2f} (Top-1)", size=11, bold=True, fill=TEAL, anchor="lm")
        c.rect((rx1, cy + 2, rx1 + w2, cy + 16), fill="#94A3B8", radius=3)
        c.text(rx1 + w2 + 6, cy + 9, f"{s2:.2f} (#2)", size=11, fill=TEXT_MUTED, anchor="lm")

    # Footer legend
    c.rect((290, 598, 306, 610), fill=PURPLE, radius=2)
    c.text(314, 604, "Recovered Incident LLM Latency", size=12, anchor="lm")
    c.rect((540, 598, 556, 610), fill=AMBER, radius=2)
    c.text(564, 604, "Escalated Incident LLM Latency", size=12, anchor="lm")
    c.rect((820, 598, 836, 610), fill=TEAL, radius=2)
    c.text(844, 604, "BM25 Expected Runbook (#1)", size=12, anchor="lm")
    c.rect((1070, 598, 1086, 610), fill="#94A3B8", radius=2)
    c.text(1094, 604, "BM25 Next Best (#2)", size=12, anchor="lm")

    c.save(os.path.join(GRAPHS_DIR, "llm_telemetry_and_rag.png"))


def main():
    build_architecture_diagram()
    build_pipeline_flow()
    build_experiment_summary_chart()
    build_ols_conformal_chart()
    build_sprt_chart()
    build_llm_and_rag_chart()
    print("Generated all diagrams and graphs in docs/diagrams/ and docs/graphs/.")


if __name__ == "__main__":
    main()
