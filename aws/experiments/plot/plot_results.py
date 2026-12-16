"""把 E1–E4 的結果畫成報告用的圖（PNG，matplotlib）。圖上文字一律英文（期末報告與簡報是英文）。

    python plot/plot_results.py                    讀 results/ 底下各實驗最新的結果檔
    python plot/plot_results.py --demo             不需要任何結果檔，用合成資料畫一次（圖上標 [DEMO DATA]）
    python plot/plot_results.py --e3 results/e3/e3-xxx.json --out results/figures
    python plot/plot_results.py --e4-proposed results/e4/e4-proposed.json --e4-learnerlab results/e4/e4-learnerlab.json

E4 另外畫一張 e4_platform.png：提案架構（RDS Multi-AZ、2 個 NAT）vs Learner Lab 實際部署（Single-AZ、2 個 NAT）
的平台固定成本分項，呈現「高可用要多付多少錢」。沒指定檔案時，從 results/e4/ 依 assumptions 自動挑兩種情境各自最新的一份。

設計原則（依 dataviz 指引）：
- 一張圖只有一個 y 軸；兩種尺度的量（例如 p95 與台數）拆成上下兩個共用 x 軸的子圖
- 類別色依固定順序取（藍、橘、青），同一個實體在每張圖都是同一個顏色；色盤已用 validate_palette.js 檢查
  （青色對背景對比 < 3:1，所以 E4 每根長條都有數值標籤）
- 文字一律用文字色，不用系列色；格線淡、線寬 2px、標記 >= 8px
- 乾跑（dryRun）或示意資料的結果，標題前面會加註，避免誤把假資料放進報告
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import random
import re
import sys
from typing import Any, Dict, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter, StrMethodFormatter  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "results")

# 參考色盤（dataviz references/palette.md，淺色模式）
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]
MODEL_COLOR = {"cloudflare": SERIES[0], "ec2-asg": SERIES[1], "lambda": SERIES[2]}
MODEL_LABEL = {"cloudflare": "Cloudflare (prototype)", "ec2-asg": "EC2 ASG", "lambda": "Lambda"}
DEPLOY_COLOR = {"proposed": SERIES[0], "learnerlab": SERIES[1]}
SURFACE = "#fcfcfb"
TEXT = "#0b0b0b"
TEXT2 = "#52514e"
GRID = "#e4e3df"
DOWN = "#e34948"  # 中斷區段（搭配文字標籤，不只靠顏色）
MUTED = "#a9a8a2"

COMBOS = 360  # 一輪掃描的組合數


def setup_style() -> None:
    plt.rcParams.update(
        {
            "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
            "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "axes.edgecolor": GRID,
            "axes.labelcolor": TEXT2,
            "axes.titlecolor": TEXT,
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
            "axes.grid": True,
            "grid.color": GRID,
            "grid.linewidth": 0.8,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "xtick.color": TEXT2,
            "ytick.color": TEXT2,
            "lines.linewidth": 2,
            "lines.markersize": 8,
            "legend.frameon": False,
            "legend.labelcolor": TEXT,
        }
    )


def latest(experiment: str, include_dry: bool, predicate=None) -> Optional[Dict[str, Any]]:
    files = sorted(glob.glob(os.path.join(RESULTS, experiment, "*.json")), key=os.path.getmtime, reverse=True)
    for f in files:
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("dryRun") and not include_dry:
            continue
        if predicate and not predicate(d):
            continue
        d["_file"] = f
        return d
    return None


def load(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path:
        return None
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    d["_file"] = path
    return d


def tag(d: Dict[str, Any]) -> str:
    if d.get("_demo"):
        return "[DEMO DATA] "
    if d.get("dryRun"):
        return "[DRY RUN] "
    return ""


def prices_as_of(d: Dict[str, Any]) -> str:
    """prices.json 的 asOf 是中文（例如「已校正（2026-12-14 撰寫）」），圖上只取日期。"""
    raw = str(d.get("pricesAsOf", ""))
    if d.get("_demo"):
        return "demo"
    m = re.search(r"\d{4}-\d{2}(-\d{2})?", raw)
    if not m:
        return "unknown"
    return m.group(0) if "未校正" not in raw else f"{m.group(0)} (not yet verified)"


def save(fig, out_dir: str, name: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, name)
    fig.savefig(path, dpi=160, bbox_inches="tight")
    plt.close(fig)
    print(f"已輸出 {path}")
    return path


def usd(v: float) -> str:
    return f"${v:,.0f}" if v >= 10 else f"${v:.2f}"


# ───────────── E1 ─────────────


def plot_e1_api(d: Dict[str, Any], out: str) -> str:
    steps = [s for s in d["steps"] if s.get("p95Ms") is not None]
    users = [s["users"] for s in steps]
    xs = list(range(len(users)))
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8, 6), sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    ax1.plot(xs, [s["p95Ms"] for s in steps], marker="o", color=SERIES[0])
    for x, s in zip(xs, steps):
        if s is steps[-1] or s is max(steps, key=lambda r: r["p95Ms"]):
            ax1.annotate(f"{s['p95Ms']:.0f} ms", (x, s["p95Ms"]), textcoords="offset points", xytext=(0, 8), ha="center", color=TEXT, fontsize=9)
    ax1.set_ylabel("p95 response time (ms)")
    ax1.set_ylim(bottom=0)
    ax1.set_title(f"{tag(d)}E1 Public API: concurrent users vs p95 latency")
    inst = [s.get("apiInService") or 0 for s in steps]
    ax2.bar(xs, inst, width=0.6, color=SERIES[0], edgecolor=SURFACE, linewidth=2)
    for x, v in zip(xs, inst):
        ax2.annotate(f"{v:.0f}", (x, v), textcoords="offset points", xytext=(0, 3), ha="center", color=TEXT, fontsize=9)
    ax2.set_ylabel("API instances in service")
    ax2.set_xticks(xs, [str(u) for u in users])
    ax2.set_xlabel("Concurrent users")
    ax2.set_ylim(0, max(inst + [1]) * 1.25)
    ax2.grid(axis="x", visible=False)
    return save(fig, out, "e1_api.png")


def plot_e1_queue(d: Dict[str, Any], out: str) -> str:
    rows = d["timeline"]
    t0 = d.get("startedAt") or rows[0]["t"]
    mins = [(r["t"] - t0) / 60 for r in rows]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8, 6), sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    vis = [r["visible"] for r in rows]
    fl = [r["inFlight"] for r in rows]
    ax1.plot(mins, vis, color=SERIES[0], label="Queued (visible)")
    ax1.plot(mins, fl, color=SERIES[1], label="Processing (in flight)")
    ax1.annotate("Queued", (mins[0], vis[0]), textcoords="offset points", xytext=(6, -2), color=TEXT, fontsize=9)
    peak = max(range(len(fl)), key=lambda i: fl[i])
    ax1.annotate("Processing", (mins[peak], fl[peak]), textcoords="offset points", xytext=(6, 4), color=TEXT, fontsize=9)
    ax1.set_ylabel("Messages")
    ax1.set_ylim(bottom=0)
    ax1.legend(loc="upper right")
    drain = d.get("queueDrainSeconds")
    sub = f" (drained in {drain / 60:.1f} min)" if drain else ""
    ax1.set_title(f"{tag(d)}E1 Queue: burst of {d.get('count', 3600):,} scan tasks{sub}")
    ax2.step(mins, [r.get("inService", 0) for r in rows], where="post", color=SERIES[0])
    ax2.set_ylabel("Worker instances in service")
    ax2.set_xlabel("Minutes since burst")
    ax2.set_ylim(bottom=0)
    return save(fig, out, "e1_queue.png")


# ───────────── E2 ─────────────


def plot_e2(d: Dict[str, Any], out: str) -> str:
    t0 = d.get("faultAt") or min(t for t, _ in d["apiProbe"])
    fig, ax = plt.subplots(figsize=(9, 3.4))
    rows = [("API (ALB→ASG; no CloudFront on Learner Lab)", d.get("apiProbe", []), d.get("apiOutage", {})), ("Database (RDS)", d.get("dbProbe", []), d.get("dbOutage", {}))]
    # Learner Lab 跑 --no-rds 時沒有資料庫探針，只畫 API 那一列
    rows = [r for r in rows if r[1] or r[2].get("windows")]
    for i, (label, samples, outage) in enumerate(rows):
        y = len(rows) - 1 - i
        if samples:
            ts = [(t - t0) for t, _ in samples]
            ax.broken_barh([(ts[0], ts[-1] - ts[0])], (y - 0.3, 0.6), color=SERIES[0], alpha=0.35)
        for w in outage.get("windows", []):
            ax.broken_barh([(w["start"] - t0, w["seconds"])], (y - 0.3, 0.6), color=DOWN)
            ax.annotate(f"down {w['seconds']:.0f}s", (w["start"] - t0 + w["seconds"], y + 0.32), color=TEXT, fontsize=9)
    ax.axvline(0, color=TEXT2, linestyle="--", linewidth=1)
    ax.annotate("AZ instances terminated", (0, len(rows) - 0.45), xytext=(4, 0), textcoords="offset points", color=TEXT2, fontsize=9)
    if d.get("rdsFailoverAt"):
        x = d["rdsFailoverAt"] - t0
        ax.axvline(x, color=TEXT2, linestyle=":", linewidth=1)
        ax.annotate("RDS forced failover", (x, -0.55), xytext=(4, 0), textcoords="offset points", color=TEXT2, fontsize=9)
    ax.set_yticks(range(len(rows)), [r[0] for r in reversed(rows)])
    ax.set_ylim(-0.7, len(rows) - 0.3)
    ax.set_xlabel("Seconds relative to fault injection (light blue = probe OK, red = probe failed)")
    ax.grid(axis="y", visible=False)
    s = d.get("scanTaskLog", {})
    rds = d.get("rds", {}) or {}
    fo = rds.get("failoverSecondsFromEvents")
    ax.set_title(
        f"{tag(d)}E2 High availability: {s.get('missingCombos', '?')} combos missed, {s.get('redelivered', '?')} redelivered, "
        f"max pipeline gap {d.get('pipelineMaxGapSeconds', 0):.0f}s" + (f", RDS failover {fo:.0f}s" if fo else "")
    )
    return save(fig, out, "e2_ha.png")


# ───────────── E3 ─────────────


def plot_e3(d: Dict[str, Any], out: str) -> str:
    table = d["speedup"]
    ns = [r["workers"] for r in table]
    xs = list(range(len(ns)))
    tasks = COMBOS * int((d.get("config") or {}).get("repeat") or 1)
    fig, axes = plt.subplots(1, 3, figsize=(13, 4))
    ax = axes[0]
    secs = [r["durationMs"] / 1000 for r in table]
    ax.bar(xs, secs, width=0.6, color=SERIES[0], edgecolor=SURFACE, linewidth=2)
    for x, v in zip(xs, secs):
        ax.annotate(f"{v:.0f}s", (x, v), textcoords="offset points", xytext=(0, 3), ha="center", color=TEXT, fontsize=9)
    ax.set_xticks(xs, [str(n) for n in ns])
    ax.set_xlabel("Workers")
    ax.set_ylabel(f"Time to finish {tasks:,} scans (s)")
    ax.set_title(f"{tag(d)}E3 Round duration")
    ax.grid(axis="x", visible=False)

    ax = axes[1]
    # 台數是 1–6 連續整數（Learner Lab 上限），用線性軸；理想線是對角線
    ax.plot(ns, [r["idealSpeedup"] for r in table], color=MUTED, linestyle="--", label="Ideal (linear)")
    ax.plot(ns, [r["speedup"] for r in table], color=SERIES[0], marker="o", label="Measured")
    last = table[-1]
    ax.text(0.97, 0.05, f"{ns[-1]} workers: {last['speedup']:.2f}× ({last['efficiency']:.0%} efficiency)", transform=ax.transAxes, ha="right", color=TEXT, fontsize=9)
    ax.set_xticks(ns, [str(n) for n in ns])
    ax.set_xlim(min(ns) - 0.3, max(ns) + 0.3)
    ax.set_ylim(0, max(r["idealSpeedup"] for r in table) * 1.1)
    ax.set_xlabel("Workers")
    ax.set_ylabel("Speedup (vs. 1 worker)")
    ax.set_title("E3 Speedup")
    ax.legend(loc="upper left")

    ax = axes[2]
    det = [(r["workers"], r.get("detection") or {}) for r in d.get("rounds", [])]
    det = [(n, x) for n, x in det if x.get("p50Ms") is not None]
    if det:
        dx = list(range(len(det)))
        w = 0.36
        p50 = [x["p50Ms"] / 1000 for _, x in det]
        p95 = [x["p95Ms"] / 1000 for _, x in det]
        ax.bar([i - w / 2 for i in dx], p50, width=w, color=SERIES[0], edgecolor=SURFACE, linewidth=2, label="p50")
        ax.bar([i + w / 2 for i in dx], p95, width=w, color=SERIES[1], edgecolor=SURFACE, linewidth=2, label="p95")
        for i, (a50, a95) in enumerate(zip(p50, p95)):
            ax.annotate(f"{a50:.0f}", (i - w / 2, a50), textcoords="offset points", xytext=(0, 2), ha="center", color=TEXT, fontsize=8)
            ax.annotate(f"{a95:.0f}", (i + w / 2, a95), textcoords="offset points", xytext=(0, 2), ha="center", color=TEXT, fontsize=8)
        ax.set_xticks(dx, [str(n) for n, _ in det])
        ax.legend(loc="upper right")
        top = max(p95) * 1.25
    else:
        ax.text(0.5, 0.5, "No detection-latency data\n(--tick-ms 0 or --no-warmup)", ha="center", va="center", transform=ax.transAxes, color=TEXT2)
        top = 60
    # 原型約 600 秒，畫在同一軸上會把實測長條壓扁，改用文字對照
    ax.text(0.97, 0.80, "Prototype: ~600 s", transform=ax.transAxes, ha="right", color=TEXT2, fontsize=9)
    ax.set_ylim(0, top)
    ax.set_xlabel("Workers")
    ax.set_ylabel("Release → detection latency (s)")
    ax.set_title("E3 Detection latency")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    return save(fig, out, "e3_performance.png")


# ───────────── E4 ─────────────


def plot_e4(d: Dict[str, Any], out: str) -> str:
    """線性刻度的分組長條圖。長條長度 = 金額，所以不用對數軸；$0 不畫長條，只在零線上標「$0」。"""
    rows = d["rows"]
    scen = sorted({r["scansPerMinute"] for r in rows})
    models = ["cloudflare", "ec2-asg", "lambda"]
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.2))
    w = 0.26
    for ax, key, ylabel, title, fmt, tick in (
        (axes[0], "per1000Scans", "Cost per 1,000 scans (USD)", "Marginal scanning cost per 1,000 scans",
         lambda v: f"${v:.4f}" if v < 0.001 else f"${v:.3f}", "${x:.3f}"),
        (axes[1], "platformMonthly", "Monthly cost (USD)", "Monthly cost incl. fixed platform",
         lambda v: f"${v:,.0f}", "${x:,.0f}"),
    ):
        top = max(r[key] for r in rows)
        for j, m in enumerate(models):
            vals = [next(x for x in rows if x["model"] == m and x["scansPerMinute"] == s)[key] for s in scen]
            xs = [i + (j - 1) * w for i in range(len(scen))]
            ax.bar(xs, vals, width=w, color=MODEL_COLOR[m], edgecolor=SURFACE, linewidth=2, label=MODEL_LABEL[m])
            for x, v in zip(xs, vals):
                txt = "$0" if v == 0 else fmt(v)
                ax.annotate(txt, (x, v), textcoords="offset points", xytext=(0, 3), ha="center", color=TEXT, fontsize=8)
        ax.set_ylim(0, top * 1.15)
        ax.yaxis.set_major_formatter(StrMethodFormatter(tick))
        ax.set_xticks(range(len(scen)), [f"{s:.0f} scans/min" for s in scen])
        ax.set_ylabel(ylabel)
        ax.set_title(f"{tag(d)}E4 {title}")
        ax.grid(axis="x", visible=False)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=3, bbox_to_anchor=(0.5, 1.07))
    a = d.get("assumptions", {})
    fig.text(
        0.01, -0.02,
        f"Prices as of {prices_as_of(d)} (us-east-1, on-demand); scan wall time {a.get('scanWallMs', '?')} ms; "
        f"platform: {deployment_label(a)}. Cloudflare at 14 scans/min fits the free plan ($0, no bar).",
        color=TEXT2, fontsize=9,
    )
    fig.tight_layout()
    return save(fig, out, "e4_cost.png")


# 平台固定成本的分項，依金額大小排（NAT 與 RDS 是兩種部署差異的來源）
PLATFORM_PARTS = [
    ("natHours", "NAT Gateway (hours)"),
    ("rds", "RDS db.t3.micro + gp3"),
    ("alb", "Application Load Balancer"),
    ("apiAsg", "API ASG (2 × t3.micro)"),
    ("publicIpv4", "Public IPv4 addresses"),
    ("other", "Secrets Manager + CloudFront"),
]


def is_multi_az(a: Dict[str, Any]) -> bool:
    return a.get("rdsMultiAz", True)  # 舊版結果檔沒有這個鍵，當時固定是 Multi-AZ


def deployment_label(a: Dict[str, Any]) -> str:
    nat = a.get("natGateways", 2)
    return f"RDS {'Multi-AZ' if is_multi_az(a) else 'Single-AZ'}, {nat} NAT Gateway{'s' if nat != 1 else ''}"


def platform_parts(d: Dict[str, Any]) -> Dict[str, float]:
    r = next(x for x in d["rows"] if "platformFixed" in x)
    f = dict(r["platformFixed"])
    f["rds"] = f.pop("rds", None) or f.pop("rdsMultiAz", 0.0)  # 舊版結果檔叫 rdsMultiAz
    f["other"] = f.pop("secretsManager", 0.0) + f.pop("cloudfront", 0.0)
    return f


def plot_e4_platform(proposed: Dict[str, Any], lab: Dict[str, Any], out: str) -> str:
    """提案架構 vs Learner Lab 實際部署：平台固定成本分項（水平分組長條，兩個系列直接標金額）。"""
    deps = [
        ("proposed", f"Proposed design (HA): {deployment_label(proposed.get('assumptions', {}))}", platform_parts(proposed)),
        ("learnerlab", f"As deployed on Learner Lab: {deployment_label(lab.get('assumptions', {}))}", platform_parts(lab)),
    ]
    totals = {k: sum(p.values()) for k, _, p in deps}
    # CloudFront 預設 0，Learner Lab 也無法建立 CloudFront；沒有金額時標籤不要寫 CloudFront，免得像是有部署
    has_cf = any(r.get("platformFixed", {}).get("cloudfront", 0) > 0 for d in (proposed, lab) for r in d["rows"])
    names = [("Secrets Manager + CloudFront" if has_cf else "Secrets Manager") if k == "other" else n for k, n in PLATFORM_PARTS]
    fig, ax = plt.subplots(figsize=(9, 4.6))
    h = 0.38
    ys = list(range(len(PLATFORM_PARTS)))[::-1]  # 第一項在最上面
    vmax = max(max(p.values()) for _, _, p in deps)
    for j, (key, label, parts) in enumerate(deps):
        off = h / 2 if j == 0 else -h / 2
        vals = [parts.get(k, 0.0) for k, _ in PLATFORM_PARTS]
        ax.barh([y + off for y in ys], vals, height=h, color=DEPLOY_COLOR[key], edgecolor=SURFACE, linewidth=2, label=label)
        for y, v in zip(ys, vals):
            ax.annotate(usd(v), (v, y + off), textcoords="offset points", xytext=(4, 0), va="center", color=TEXT, fontsize=8)
    ax.set_yticks(ys, names)
    ax.set_xlim(0, vmax * 1.18)
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"${v:g}"))
    ax.set_xlabel("Monthly fixed cost (USD)")
    ax.grid(axis="y", visible=False)
    diff = totals["proposed"] - totals["learnerlab"]
    # 差額只列真的有差的分項：Lab 開 2 個 NAT 時差額全來自 RDS，不能寫「of which NAT $0.00」
    pp, pl = platform_parts(proposed), platform_parts(lab)
    short = {"natHours": "NAT", "rds": "RDS Multi-AZ", "publicIpv4": "IPv4"}
    parts = sorted(((pp.get(k, 0) - pl.get(k, 0), short.get(k, k)) for k in pp), reverse=True)
    why = ", ".join(f"{name} {usd(d)}" for d, name in parts if d >= 0.5)
    tg = tag(proposed) or tag(lab)
    title = (
        f"{tg}E4 Cost of high availability: {usd(totals['proposed'])} vs {usd(totals['learnerlab'])} per month "
        f"(+{usd(diff)}" + (f": {why})" if why else ")")
    )
    ax.set_title(title.replace("$", r"\$"), loc="left")  # 兩個以上的 $ 會被 matplotlib 當成數學式
    ax.legend(loc="lower right")
    note = f"Fixed platform cost only (excludes per-scan cost). Prices as of {prices_as_of(proposed)}, us-east-1, on-demand."
    if not has_cf:
        note += " CloudFront not included (unavailable on Learner Lab)."
    fig.text(0.01, -0.02, note, color=TEXT2, fontsize=9)
    fig.tight_layout()
    return save(fig, out, "e4_platform.png")


def latest_e4_pair(include_dry: bool):
    """挑「提案架構」與「Learner Lab」的 E4 結果。

    優先用 README 指令產生的 e4-proposed.json／e4-learnerlab.json；沒有時才依 assumptions 挑最新的一份。
    （敏感度分析 e4-sens-* 也是 Multi-AZ、2 個 NAT，只靠 assumptions 挑會挑到它們）
    """
    named = [os.path.join(RESULTS, "e4", f"{n}.json") for n in ("e4-proposed", "e4-learnerlab")]
    if all(os.path.exists(f) for f in named):
        return load(named[0]), load(named[1])

    def proposed(x):
        a = x.get("assumptions", {})
        return "rows" in x and is_multi_az(a) and a.get("natGateways", 2) == 2

    def lab(x):
        return "rows" in x and not is_multi_az(x.get("assumptions", {}))

    return latest("e4", include_dry, proposed), latest("e4", include_dry, lab)


# ───────────── 示意資料 ─────────────


def demo_data() -> Dict[str, Dict[str, Any]]:
    rnd = random.Random(7)
    users = [50, 100, 250, 500, 1000, 1500, 2000]
    inst = [2, 2, 2, 3, 3, 3, 3]  # Learner Lab：api_max_size = 3
    e1 = {"_demo": True, "steps": [{"users": u, "p95Ms": 80 + 0.05 * u + rnd.uniform(-10, 10) + (120 if u == 1000 else 0), "apiInService": i} for u, i in zip(users, inst)]}
    t0 = 1_800_000_000.0
    tl, vis = [], 3600
    for k in range(40):
        w = min(2 + k // 3, 4)  # Learner Lab：worker_max_size = 4
        done = w * 5 * 15 / 0.8 * 0.6
        vis = max(0, vis - done)
        tl.append({"t": t0 + k * 15, "visible": int(vis), "inFlight": 0 if vis == 0 else w * 5, "inService": w})
    e1q = {"_demo": True, "startedAt": t0, "count": 3600, "timeline": tl, "queueDrainSeconds": next(r["t"] for r in tl if r["visible"] == 0) - t0}
    api = [(t0 - 60 + i, not (10 <= i - 60 <= 24)) for i in range(300)]
    db = [(t0 - 60 + i, not (32 <= i - 60 <= 61)) for i in range(300)]

    def win(samples):
        from common.analysis import outage_from_probe

        return outage_from_probe(samples, 1.0)

    e2 = {
        "_demo": True, "faultAt": t0, "rdsFailoverAt": t0 + 30, "apiProbe": api, "dbProbe": db,
        "apiOutage": win(api), "dbOutage": win(db), "pipelineMaxGapSeconds": 74,
        "scanTaskLog": {"missingCombos": 0, "redelivered": 41}, "rds": {"failoverSecondsFromEvents": 27},
    }
    base = 380.0
    eff = {1: 1.0, 2: 0.97, 3: 0.94, 4: 0.9, 5: 0.86, 6: 0.82}
    durs = {n: base / (n * e) for n, e in eff.items()}
    from common.analysis import speedup_table

    e3 = {
        "_demo": True, "config": {"repeat": 1}, "speedup": speedup_table({n: v * 1000 for n, v in durs.items()}),
        "rounds": [{"workers": n, "detection": {"p50Ms": v * 500, "p95Ms": v * 950}} for n, v in durs.items()],
    }
    sys.path.insert(0, ROOT)
    from e4_cost.cost_model import DEFAULTS, load_prices, run

    P = load_prices(os.path.join(ROOT, "e4_cost", "prices.json"))
    lab_a = dict(DEFAULTS, rdsMultiAz=False)  # Learner Lab 實際部署也是 2 個 NAT
    e4 = {"_demo": True, "rows": run(P, dict(DEFAULTS), [14, 36, 360]), "pricesAsOf": P.get("asOf"), "assumptions": DEFAULTS}
    e4lab = {"_demo": True, "rows": run(P, lab_a, [14, 36, 360]), "pricesAsOf": P.get("asOf"), "assumptions": lab_a}
    return {"e1": e1, "e1q": e1q, "e2": e2, "e3": e3, "e4": e4, "e4lab": e4lab}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--e1", help="analyze_locust.py 的結果檔")
    p.add_argument("--e1-queue", help="enqueue_burst.py --watch 的結果檔")
    p.add_argument("--e2")
    p.add_argument("--e3")
    p.add_argument("--e4", help="e4_cost.png 用的結果檔（預設：最新的提案架構結果）")
    p.add_argument("--e4-proposed", help="e4_platform.png 的提案架構結果檔（Multi-AZ、2 個 NAT）")
    p.add_argument("--e4-learnerlab", help="e4_platform.png 的 Learner Lab 結果檔（--platform learner-lab）")
    p.add_argument("--out", default=os.path.join(RESULTS, "figures"))
    p.add_argument("--include-dry-run", action="store_true", help="自動挑檔時也接受 dryRun 的結果")
    p.add_argument("--demo", action="store_true", help="用合成資料畫圖（驗證出圖流程用）")
    a = p.parse_args(argv)
    sys.path.insert(0, ROOT)
    setup_style()

    if a.demo:
        d = demo_data()
        out = os.path.join(a.out, "demo") if a.out == os.path.join(RESULTS, "figures") else a.out
        plot_e1_api(d["e1"], out)
        plot_e1_queue(d["e1q"], out)
        plot_e2(d["e2"], out)
        plot_e3(d["e3"], out)
        plot_e4(d["e4"], out)
        plot_e4_platform(d["e4"], d["e4lab"], out)
        return 0

    inc = a.include_dry_run
    auto_prop, auto_lab = latest_e4_pair(inc)
    e4_prop = load(a.e4_proposed) or auto_prop
    e4_lab = load(a.e4_learnerlab) or auto_lab
    jobs = [
        ("E1 API", load(a.e1) or latest("e1", inc, lambda x: "steps" in x), plot_e1_api),
        ("E1 佇列", load(a.e1_queue) or latest("e1", inc, lambda x: "timeline" in x and "steps" not in x), plot_e1_queue),
        ("E2", load(a.e2) or latest("e2", inc, lambda x: "apiProbe" in x), plot_e2),
        ("E3", load(a.e3) or latest("e3", inc, lambda x: x.get("speedup")), plot_e3),
        ("E4", load(a.e4) or e4_prop or latest("e4", inc, lambda x: "rows" in x), plot_e4),
    ]
    made = 0
    for label, data, fn in jobs:
        if data is None:
            print(f"略過 {label}：results/ 裡沒有可用的結果檔")
            continue
        fn(data, a.out)
        made += 1
    if e4_prop and e4_lab:
        plot_e4_platform(e4_prop, e4_lab, a.out)
        made += 1
    else:
        print("略過 E4 平台比較：需要提案架構與 Learner Lab（--rds-single-az）兩份結果")
    return 0 if made else 1


if __name__ == "__main__":
    sys.exit(main())
