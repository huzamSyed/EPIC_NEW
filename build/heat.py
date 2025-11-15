#!/usr/bin/env python3
import subprocess
import re
import csv
import math
from pathlib import Path
from typing import List, Optional, Dict, Tuple

# =========================
# CONFIG (edit as needed)
# =========================
EPIC = "./epic_driver"   # path to epic_driver binary

# Fixed flags from your example:
COMMON_ARGS = [
    "-b", "tpcc",
    "-d", "epic",
    "-a", "0.0",
    "-r", "true",
    "-c", "32",
    "-e", "1",
    "-f", "true",
    "-m", "false",
    "-n", "10000000",
    "-x", "gpu",
]

# Sweep ranges
WAREHOUSES: List[int] = [4, 8, 32, 64]                # Y-axis
BATCH_SIZES: List[int] = list(range(10_000, 100_001, 10_000))  # X-axis (-s)

# Output locations
OUT_DIR = Path("results_epic") / "heatmap"
OUT_CSV = OUT_DIR / "EPIC_heatmap_times_and_throughput.csv"
OUT_PNG = OUT_DIR / "EPIC_heatmap_throughput.png"

# =========================
# Robust parsing regexes
# =========================
ansi_re = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")

# We accept any epoch N; we’ll take the last occurrence we find (usually epoch 1 with -e 1)
def _r(label: str) -> re.Pattern:
    # Example: "[I] ... Epoch 1 submission time: 261 us"
    return re.compile(rf"Epoch\s+\d+\s+{label}\s*:\s*([0-9]+)\s*us", re.IGNORECASE)

RE_SUBMIT = _r("submission time")
RE_INIT   = _r("initialization time")
RE_IDXTR  = _r("index_transfer time")
RE_AUX1   = _r("gpu aux index time")
RE_AUX2   = _r("gpu aux index part2 time")
RE_EXEC   = _r("execution time")

def _find_last_us(pat: re.Pattern, text: str) -> Optional[int]:
    vals = [int(m.group(1)) for m in pat.finditer(text)]
    return vals[-1] if vals else None

def parse_times_us(text: str) -> Dict[str, Optional[int]]:
    cleaned = ansi_re.sub("", text)
    return {
        "submission_us":     _find_last_us(RE_SUBMIT, cleaned),
        "initialization_us": _find_last_us(RE_INIT,   cleaned),
        "index_transfer_us": _find_last_us(RE_IDXTR,  cleaned),
        "aux_idx1_us":       _find_last_us(RE_AUX1,   cleaned),
        "aux_idx2_us":       _find_last_us(RE_AUX2,   cleaned),
        "execution_us":      _find_last_us(RE_EXEC,   cleaned),
    }

def compute_throughput(batch_size: int, times: Dict[str, Optional[int]]) -> Optional[float]:
    # Only the fields the user asked for (submission, initialization, index_transfer, aux1, aux2, execution)
    needed = [
        "submission_us",
        "initialization_us",
        "index_transfer_us",
        "aux_idx1_us",
        "aux_idx2_us",
        "execution_us",
    ]
    # If any are missing, we still sum what we have and warn by returning None if the sum is zero
    total_us = 0
    missing  = []
    for k in needed:
        v = times.get(k)
        if v is None:
            missing.append(k)
        else:
            total_us += v

    if total_us <= 0:
        return None

    total_s = total_us / 1_000_000.0
    thr = batch_size / total_s
    return thr

# =========================
# Runner
# =========================
def run_one(w: int, batch_size: int) -> Tuple[Dict[str, Optional[int]], Optional[float]]:
    cmd = [
        EPIC,
        *COMMON_ARGS,
        "-w", str(w),
        "-s", str(batch_size),
    ]
    print("$ " + " ".join(cmd))
    try:
        cp = subprocess.run(cmd, check=False, text=True, capture_output=True)
    except FileNotFoundError:
        raise SystemExit(f"Error: epic_driver not found at {EPIC}")

    out = (cp.stdout or "") + "\n" + (cp.stderr or "")
    times = parse_times_us(out)
    thr = compute_throughput(batch_size, times)

    # Debug printout
    def _fmt(v): return "None" if v is None else f"{v}us"
    print(
        f"[w={w} s={batch_size}] "
        f"submit={_fmt(times['submission_us'])}, "
        f"init={_fmt(times['initialization_us'])}, "
        f"idx_xfer={_fmt(times['index_transfer_us'])}, "
        f"aux1={_fmt(times['aux_idx1_us'])}, "
        f"aux2={_fmt(times['aux_idx2_us'])}, "
        f"exec={_fmt(times['execution_us'])} "
        f"-> throughput={thr if thr is not None else 'None'}"
    )

    return times, thr

# =========================
# CSV I/O
# =========================
def write_csv(rows: List[Dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "w", "batch_size",
        "submission_us", "initialization_us", "index_transfer_us",
        "aux_idx1_us", "aux_idx2_us", "execution_us",
        "total_us", "throughput"
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"✅ wrote CSV: {path.resolve()}")

# =========================
# Heatmap plotting
# =========================
def plot_heatmap_throughput(rows: List[Dict], warehouses: List[int], batch_sizes: List[int], out_png: Path) -> None:
    import numpy as np
    import matplotlib.pyplot as plt

    # Build matrix [len(warehouses) x len(batch_sizes)]
    idx_w = {w:i for i, w in enumerate(warehouses)}
    idx_s = {s:j for j, s in enumerate(batch_sizes)}
    mat = np.full((len(warehouses), len(batch_sizes)), np.nan, dtype=float)

    for r in rows:
        w = r["w"]
        s = r["batch_size"]
        thr = r["throughput"]
        if (w in idx_w) and (s in idx_s) and (thr is not None):
            mat[idx_w[w], idx_s[s]] = float(thr)

    fig, ax = plt.subplots(figsize=(max(6, len(batch_sizes)*0.6), max(4, len(warehouses)*0.5)))
    im = ax.imshow(mat, aspect="auto", interpolation="nearest")

    ax.set_xticks(range(len(batch_sizes)))
    ax.set_xticklabels([str(x) for x in batch_sizes], rotation=45, ha="right")
    ax.set_yticks(range(len(warehouses)))
    ax.set_yticklabels([str(w) for w in warehouses])

    ax.set_xlabel("batch size (-s)")
    ax.set_ylabel("warehouses (-w)")
    ax.set_title("EPIC Throughput Heatmap\nthroughput = batch_size / (submit + init + index_transfer + aux1 + aux2 + exec)")

    cbar = fig.colorbar(im, ax=ax)
    cbar.set_label("throughput")

    out_png.parent.mkdir(parents=True, exist_ok=True)
    plt.tight_layout()
    plt.savefig(out_png, bbox_inches="tight")
    plt.close()
    print(f"📊 saved PNG: {out_png.resolve()}")

# =========================
# Main
# =========================
def main():
    all_rows: List[Dict] = []

    for w in WAREHOUSES:
        for s in BATCH_SIZES:
            times, thr = run_one(w, s)
            total_us = sum(v for v in [
                times["submission_us"],
                times["initialization_us"],
                times["index_transfer_us"],
                times["aux_idx1_us"],
                times["aux_idx2_us"],
                times["execution_us"],
            ] if v is not None)

            all_rows.append({
                "w": w,
                "batch_size": s,
                "submission_us": times["submission_us"],
                "initialization_us": times["initialization_us"],
                "index_transfer_us": times["index_transfer_us"],
                "aux_idx1_us": times["aux_idx1_us"],
                "aux_idx2_us": times["aux_idx2_us"],
                "execution_us": times["execution_us"],
                "total_us": (None if total_us == 0 else total_us),
                "throughput": thr,
            })

    write_csv(all_rows, OUT_CSV)
    plot_heatmap_throughput(all_rows, WAREHOUSES, BATCH_SIZES, OUT_PNG)
    print("Done.")

if __name__ == "__main__":
    main()

