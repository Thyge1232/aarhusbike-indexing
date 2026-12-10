from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MaxNLocator, ScalarFormatter
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESULTS_JSON = PROJECT_ROOT / "results" / "benchmark_results.json"
FIGURES_DIR = PROJECT_ROOT / "report" / "figures"

NAVY = "#1B365D"
TEAL = "#007A87"
ORANGE = "#D95F02"
GRAY = "#6C757D"
GREEN = "#2E7D32"
LIGHT_BG = "#F8FAFC"


# Bytter punktum og komma i tal til dansk skrivemåde
def da(text: str) -> str:
    return re.sub(
        r"(?<=\d)[.,](?=\d)", lambda m: "," if m.group(0) == "." else ".", text
    )


def configure_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.titlesize": 11.5,
            "axes.titleweight": "bold",
            "axes.labelsize": 10,
            "axes.edgecolor": "#CBD5E1",
            "axes.facecolor": "#FFFFFF",
            "figure.facecolor": "#FFFFFF",
            "axes.grid": True,
            "grid.color": "#E2E8F0",
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "axes.axisbelow": True,
            "legend.frameon": True,
            "legend.facecolor": "#FFFFFF",
            "legend.edgecolor": "#CBD5E1",
            "legend.fontsize": 9,
        }
    )


# Gemmer figuren som PDF (til rapporten) og PNG
def save_fig(fig: plt.Figure, stem: str) -> None:
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            if isinstance(axis.get_major_formatter(), ScalarFormatter):
                axis.set_major_formatter(FuncFormatter(lambda v, _pos: da(f"{v:,g}")))
    fig.savefig(FIGURES_DIR / f"{stem }.pdf", bbox_inches="tight")
    fig.savefig(FIGURES_DIR / f"{stem }.png", dpi=200, bbox_inches="tight")
    plt.close(fig)


# Vælger den plantype, søjlen farves efter
def primary_scan_label(node_types: list[str]) -> str:
    if "Seq Scan" in node_types:
        return "Seq Scan"
    if "Bitmap Heap Scan" in node_types:
        return "Bitmap Heap Scan"
    if "Index Only Scan" in node_types:
        return "Index Only Scan"
    if "Index Scan" in node_types:
        return "Index Scan"
    return node_types[0] if node_types else "Ukendt"


# Figur 1: svartid og blokke ved stigende andel matchende rækker
def make_fig1_selectivity(data: dict[str, Any]) -> None:
    sweep = data["exp1"]["selectivity_sweep"]
    base_range = data["exp1"]["range_1d_baseline"]

    x_labels = [da(f"{s ['actual_selectivity_pct']:.3g}%") for s in sweep]
    x = np.arange(len(sweep))
    times = [s["execution_time_ms"] for s in sweep]
    blocks = [s["total_blocks"] for s in sweep]
    scans = [primary_scan_label(s["node_types"]) for s in sweep]

    color_map = {
        "Index Scan": GREEN,
        "Bitmap Heap Scan": TEAL,
        "Seq Scan": ORANGE,
    }
    colors = [color_map.get(sc, NAVY) for sc in scans]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.4), constrained_layout=True)

    bars1 = ax1.bar(
        x, times, color=colors, width=0.62, edgecolor="#1E293B", linewidth=0.5
    )
    ax1.axhline(
        base_range["execution_time_ms"],
        color=GRAY,
        linestyle="--",
        linewidth=1.3,
        label=da(
            f"Fuld scanning, 1-dags opslag ({base_range ['execution_time_ms']:.1f} ms)"
        ),
    )
    ax1.set_yscale("log")
    ax1.set_ylim(0.005, max(max(times), base_range["execution_time_ms"]) * 25.0)
    ax1.set_xticks(x)
    ax1.set_xticklabels(x_labels, rotation=25, ha="right")
    ax1.set_xlabel("Andel matchende rækker (% af 500.000 ture)")
    ax1.set_ylabel("Eksekveringstid (ms, log-skala)")
    ax1.set_title("Svartid efter andel matchende rækker")
    for b, val in zip(bars1, times):
        ax1.text(
            b.get_x() + b.get_width() / 2,
            val * 1.18,
            da(f"{val :.2f}") if val < 10 else da(f"{val :.1f}"),
            ha="center",
            va="bottom",
            fontsize=8,
        )

    bars2 = ax2.bar(
        x, blocks, color=colors, width=0.62, edgecolor="#1E293B", linewidth=0.5
    )
    ax2.axhline(
        base_range["total_blocks"],
        color=GRAY,
        linestyle="--",
        linewidth=1.3,
        label=da(f"Hele tabellen ({base_range ['total_blocks']:,} blokke)"),
    )
    ax2.set_ylim(0, max(max(blocks), base_range["total_blocks"]) * 1.22)
    ax2.set_xticks(x)
    ax2.set_xticklabels(x_labels, rotation=25, ha="right")
    ax2.set_xlabel("Andel matchende rækker (% af 500.000 ture)")
    ax2.set_ylabel("Berørte blokke (8 KB)")
    ax2.set_title("Berørte blokke efter andel matchende rækker")
    for b, val in zip(bars2, blocks):
        ax2.text(
            b.get_x() + b.get_width() / 2,
            val + 350,
            da(f"{val :,}"),
            ha="center",
            va="bottom",
            fontsize=7.8,
            rotation=35,
        )

    seen: list[str] = []
    patch_handles: list[Patch] = []
    for sc in scans:
        if sc not in seen:
            seen.append(sc)
            patch_handles.append(
                Patch(
                    facecolor=color_map.get(sc, NAVY),
                    edgecolor="#1E293B",
                    label=f"Plan: {sc }",
                )
            )
    line1 = Line2D(
        [0],
        [0],
        color=GRAY,
        linestyle="--",
        linewidth=1.3,
        label=da(
            f"Fuld scanning, 1-dags opslag ({base_range ['execution_time_ms']:.1f} ms)"
        ),
    )
    line2 = Line2D(
        [0],
        [0],
        color=GRAY,
        linestyle="--",
        linewidth=1.3,
        label=da(f"Hele tabellen ({base_range ['total_blocks']:,} blokke)"),
    )
    ax1.legend(handles=[line1] + patch_handles, loc="upper left")
    ax2.legend(handles=[line2] + patch_handles, loc="upper left")

    fig.suptitle(
        "Eksperiment 1: Planvalg og blokforbrug, når opslaget rammer flere rækker (usorteret trips-tabel)",
        fontsize=12.5,
        fontweight="bold",
        color=NAVY,
    )
    save_fig(fig, "fig1_selectivity_sweep")


# Figur 2: CLUSTER (2A) og indlæsning (2B)
def make_fig2_clustering_bulk(data: dict[str, Any]) -> None:
    e2 = data["exp2"]
    bulk = e2["exp2b_bulk"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.5), constrained_layout=True)

    cats = ["started_at (1%)\n(sorteringsnøgle)", "price_dkk (~1%)\n(sekundært indeks)"]
    before_blk = [
        e2["started_1pct_before_cluster"]["total_blocks"],
        e2["price_1pct_before_cluster"]["total_blocks"],
    ]
    after_blk = [
        e2["started_1pct_after_cluster"]["total_blocks"],
        e2["price_1pct_after_cluster"]["total_blocks"],
    ]
    before_ms = [
        e2["started_1pct_before_cluster"]["execution_time_ms"],
        e2["price_1pct_before_cluster"]["execution_time_ms"],
    ]
    after_ms = [
        e2["started_1pct_after_cluster"]["execution_time_ms"],
        e2["price_1pct_after_cluster"]["execution_time_ms"],
    ]

    x = np.arange(len(cats))
    w = 0.34
    b1 = ax1.bar(x - w / 2, before_blk, width=w, color=ORANGE, label="Før CLUSTER")
    b2 = ax1.bar(x + w / 2, after_blk, width=w, color=TEAL, label="Efter CLUSTER")
    ax1.set_xticks(x)
    ax1.set_xticklabels(cats)
    ax1.set_ylabel("Berørte blokke (8 KB)")
    ax1.set_ylim(0, max(before_blk + after_blk) * 1.25)
    ax1.set_title(
        f"2A: Fysisk CLUSTER (korr. started_at: "
        + da(
            f"{e2 ['correlation_before']['started_at']:.3f} → {e2 ['correlation_after']['started_at']:.1f})"
        )
    )
    for bar, blk, ms in zip(b1, before_blk, before_ms):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            blk + 110,
            da(f"{blk :,} blokke\n({ms :.2f} ms)"),
            ha="center",
            va="bottom",
            fontsize=8.3,
        )
    for bar, blk, ms in zip(b2, after_blk, after_ms):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            blk + 110,
            da(f"{blk :,} blokke\n({ms :.2f} ms)"),
            ha="center",
            va="bottom",
            fontsize=8.3,
        )
    ax1.legend(loc="upper left")

    m_keys = [
        "method1_row_by_row_indexed",
        "method2_copy_preindexed",
        "method3_copy_then_build",
    ]
    m_labels = [
        "1: Rækkevis INSERT\n(indekser findes)",
        "2: COPY\n(indekser findes)",
        "3: COPY → CREATE INDEX\n(indeks bygges bagefter)",
    ]
    m_times = [bulk[k]["total_time_s"] for k in m_keys]
    m_dens_track = [bulk[k]["track_stats"]["avg_leaf_density_pct"] for k in m_keys]

    x2 = np.arange(len(m_keys))
    bars_t = ax2.bar(
        x2 - 0.17, m_times, width=0.33, color=NAVY, label="Samlet indlæsningstid (s)"
    )
    ax2.set_xticks(x2)
    ax2.set_xticklabels(m_labels, fontsize=8.8)
    ax2.set_ylabel("Tid (sekunder)", color=NAVY)
    ax2.set_ylim(0, max(m_times) * 1.32)
    ax2.set_title("2B: Indlæsning (100.000 rækker, primærnøgle + 2 B+-træer)")

    ax2_r = ax2.twinx()
    ax2_r.grid(False)
    bars_d = ax2_r.bar(
        x2 + 0.17,
        m_dens_track,
        width=0.33,
        color=GREEN,
        alpha=0.88,
        label="Bladfyldning, tracking_code (%)",
    )
    ax2_r.set_ylabel("Gns. bladfyldning (%)", color=GREEN)
    ax2_r.set_ylim(0, 112)

    for b, val in zip(bars_t, m_times):
        ax2.text(
            b.get_x() + b.get_width() / 2,
            val + 0.025,
            da(f"{val :.3f} s"),
            ha="center",
            va="bottom",
            fontsize=8.3,
            color=NAVY,
        )
    for b, val in zip(bars_d, m_dens_track):
        ax2_r.text(
            b.get_x() + b.get_width() / 2,
            val + 2.0,
            da(f"{val :.1f}%"),
            ha="center",
            va="bottom",
            fontsize=8.3,
            color=GREEN,
        )

    lines1, labels1 = ax2.get_legend_handles_labels()
    lines2, labels2 = ax2_r.get_legend_handles_labels()
    ax2.legend(lines1 + lines2, labels1 + labels2, loc="upper right", fontsize=8.2)

    fig.suptitle(
        "Eksperiment 2: Fysisk sortering med CLUSTER og indlæsning med indeksbygning",
        fontsize=12.5,
        fontweight="bold",
        color=NAVY,
    )
    save_fig(fig, "fig2_clustering_bulk")


# Figur 3: indekser på flere kolonner og dækkende indeks
def make_fig3_composite_covering(data: dict[str, Any]) -> None:
    e3 = data["exp3"]

    fig, (ax1, ax2) = plt.subplots(
        1,
        2,
        figsize=(11.8, 4.6),
        constrained_layout=True,
        gridspec_kw={"width_ratios": [1.25, 1]},
    )

    labels_l = [
        "3A: Uden\nindeks\n(Seq Scan)",
        "3A: Enkelt-\nindekser\n(BitmapAnd)",
        "3A: Sammensat\n(status,\nbike_type)",
        "3B: Godt prefix\n(user_id = X,\ntid fra Y)",
        "3B: Dårligt\nprefix\n(user_id < X)",
        "3B: Samme\nopslag (indeks\npå started_at)",
    ]
    vals_l = [
        e3["exp3a_baseline"]["execution_time_ms"],
        e3["exp3a_bitmap_and"]["execution_time_ms"],
        e3["exp3a_composite"]["execution_time_ms"],
        e3["exp3b_composite_good_prefix"]["execution_time_ms"],
        e3["exp3b_composite_bad_prefix"]["execution_time_ms"],
        e3["exp3b_separate_bad_prefix"]["execution_time_ms"],
    ]
    blks_l = [
        e3["exp3a_baseline"]["total_blocks"],
        e3["exp3a_bitmap_and"]["total_blocks"],
        e3["exp3a_composite"]["total_blocks"],
        e3["exp3b_composite_good_prefix"]["total_blocks"],
        e3["exp3b_composite_bad_prefix"]["total_blocks"],
        e3["exp3b_separate_bad_prefix"]["total_blocks"],
    ]
    cols_l = [GRAY, TEAL, GREEN, GREEN, ORANGE, TEAL]
    x1 = np.arange(len(labels_l))
    bars1 = ax1.bar(
        x1, vals_l, width=0.58, color=cols_l, edgecolor="#1E293B", linewidth=0.5
    )
    ax1.set_yscale("log")
    ax1.set_ylim(0.008, max(vals_l) * 60.0)
    ax1.set_xticks(x1)
    ax1.set_xticklabels(labels_l, fontsize=7.4)
    ax1.set_ylabel("Eksekveringstid (ms, log-skala)")
    ax1.set_title("3A/3B: Enkeltindekser, sammensat indeks og prefix-reglen")
    ax1.legend(
        handles=[
            Patch(facecolor=GRAY, edgecolor="#1E293B", label="Uden indeks"),
            Patch(facecolor=TEAL, edgecolor="#1E293B", label="Enkeltindekser"),
            Patch(
                facecolor=GREEN,
                edgecolor="#1E293B",
                label="Sammensat indeks, passer til opslaget",
            ),
            Patch(
                facecolor=ORANGE,
                edgecolor="#1E293B",
                label="Sammensat indeks, passer ikke",
            ),
        ],
        loc="upper right",
        ncol=2,
        fontsize=7.8,
    )

    for b, v, blk in zip(bars1, vals_l, blks_l):
        ax1.text(
            b.get_x() + b.get_width() / 2,
            v * 1.2,
            (
                da(f"{v :.3f} ms\n({blk :,} blokke)")
                if v < 0.1
                else da(f"{v :.2f} ms\n({blk :,} blokke)")
            ),
            ha="center",
            va="bottom",
            fontsize=7.6,
        )

    cats_r = [
        "3C: Projektion\n(user_id, started_at, price)",
        "3C: Aggregering\n(SUM(price_dkk), COUNT(*))",
    ]
    non_cov_blk = [
        e3["exp3c_noncovering_proj"]["total_blocks"],
        e3["exp3c_noncovering_agg"]["total_blocks"],
    ]
    cov_blk = [
        e3["exp3c_covering_proj"]["total_blocks"],
        e3["exp3c_covering_agg"]["total_blocks"],
    ]
    non_cov_ms = [
        e3["exp3c_noncovering_proj"]["execution_time_ms"],
        e3["exp3c_noncovering_agg"]["execution_time_ms"],
    ]
    cov_ms = [
        e3["exp3c_covering_proj"]["execution_time_ms"],
        e3["exp3c_covering_agg"]["execution_time_ms"],
    ]
    hf_proj = e3["exp3c_covering_proj"]["heap_fetches"]
    hf_agg = e3["exp3c_covering_agg"]["heap_fetches"]

    x2 = np.arange(len(cats_r))
    w = 0.34
    b_nc = ax2.bar(
        x2 - w / 2,
        non_cov_blk,
        width=w,
        color=NAVY,
        label=da(
            f"Almindeligt (user_id, started_at) [{e3 ['exp3b_composite_size_mb']:.1f} MB]"
        ),
    )
    b_c = ax2.bar(
        x2 + w / 2,
        cov_blk,
        width=w,
        color=GREEN,
        label=da(
            f"Dækkende, INCLUDE (price_dkk) [{e3 ['exp3c_covering_size_mb']:.1f} MB]"
        ),
    )
    ax2.set_xticks(x2)
    ax2.set_xticklabels(cats_r, fontsize=9)
    ax2.set_ylabel("Berørte blokke (8 KB)")
    ax2.set_ylim(0, max(non_cov_blk) * 1.45)
    ax2.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax2.set_title("3C: Dækkende indeks (Index Only Scan)")

    for b, blk, ms in zip(b_nc, non_cov_blk, non_cov_ms):
        ax2.text(
            b.get_x() + b.get_width() / 2,
            blk + 0.35,
            da(f"{blk } blokke\n({ms :.3f} ms)\nBitmap Scan"),
            ha="center",
            va="bottom",
            fontsize=8.0,
        )
    for b, blk, ms, hf in zip(b_c, cov_blk, cov_ms, [hf_proj, hf_agg]):
        ax2.text(
            b.get_x() + b.get_width() / 2,
            blk + 0.35,
            da(f"{blk } blokke\n({ms :.3f} ms)\n{hf } tabelopslag"),
            ha="center",
            va="bottom",
            fontsize=7.4,
            color=GREEN,
            fontweight="bold",
        )
    ax2.legend(loc="upper left", fontsize=8.3)

    fig.suptitle(
        "Eksperiment 3: Indekser på flere kolonner, prefix-reglen og dækkende indeks",
        fontsize=12.5,
        fontweight="bold",
        color=NAVY,
    )
    save_fig(fig, "fig3_composite_covering")


# Figur 4: skrivetid, indeksplads og WAL
def make_fig4_write_overhead(data: dict[str, Any]) -> None:
    e4 = data["exp4"]
    keys = ["0_indexes", "2_indexes", "7_indexes"]
    labels = ["0 sekundære\nindekser", "2 sekundære\nindekser", "7 sekundære\nindekser"]

    ins = np.array([e4[k]["insert_20k_s"] for k in keys])
    upd = np.array([e4[k]["update_10k_s"] for k in keys])
    dele = np.array([e4[k]["delete_10k_s"] for k in keys])
    vac = np.array([e4[k]["vacuum_cleanup_s"] for k in keys])
    totals = ins + upd + dele + vac

    idx_mb = [e4[k]["indexes_mb"] for k in keys]
    wal_mb = [e4[k]["wal_incl_vacuum_mb"] for k in keys]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.5), constrained_layout=True)

    x = np.arange(len(keys))
    w = 0.52
    ax1.bar(x, ins, width=w, color=NAVY, label="20.000 INSERT")
    ax1.bar(x, upd, width=w, bottom=ins, color=ORANGE, label="10.000 UPDATE")
    ax1.bar(x, dele, width=w, bottom=ins + upd, color=TEAL, label="10.000 DELETE")
    ax1.bar(
        x, vac, width=w, bottom=ins + upd + dele, color=GRAY, label="VACUUM (oprydning)"
    )
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels)
    ax1.set_ylabel("Samlet tid (sekunder)")
    ax1.set_ylim(0, max(totals) * 1.24)
    ax1.set_title("Skrivetid og oprydning (200.000 rækker, median af 3)")
    for xi, tot in zip(x, totals):
        ax1.text(
            xi,
            tot + max(totals) * 0.025,
            da(f"{tot :.3f} s"),
            ha="center",
            va="bottom",
            fontweight="bold",
            fontsize=9,
        )
    ax1.legend(loc="upper left", fontsize=8.4)

    w2 = 0.34
    b1 = ax2.bar(
        x - w2 / 2, idx_mb, width=w2, color=NAVY, label="Indeksstørrelse på disk (MB)"
    )
    b2 = ax2.bar(
        x + w2 / 2, wal_mb, width=w2, color=ORANGE, label="WAL inkl. VACUUM (MB)"
    )
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels)
    ax2.set_ylabel("MB")
    ax2.set_ylim(0, max(idx_mb + wal_mb) * 1.24)
    ax2.set_title("Indeksplads og WAL-mængde")
    for b, v in zip(b1, idx_mb):
        ax2.text(
            b.get_x() + b.get_width() / 2,
            v + 1.2,
            da(f"{v :.1f} MB"),
            ha="center",
            va="bottom",
            fontsize=8.3,
        )
    for b, v in zip(b2, wal_mb):
        ax2.text(
            b.get_x() + b.get_width() / 2,
            v + 1.2,
            da(f"{v :.1f} MB"),
            ha="center",
            va="bottom",
            fontsize=8.3,
        )
    ax2.legend(loc="upper left", fontsize=8.4)

    fig.suptitle(
        "Eksperiment 4: Skrivetid, pladsforbrug og WAL ved ekstra indekser",
        fontsize=12.5,
        fontweight="bold",
        color=NAVY,
    )
    save_fig(fig, "fig4_write_overhead")


def main() -> None:
    configure_style()
    data = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))

    make_fig1_selectivity(data)
    make_fig2_clustering_bulk(data)
    make_fig3_composite_covering(data)
    make_fig4_write_overhead(data)

    generated = sorted(p.name for p in FIGURES_DIR.iterdir())
    print(f"Generated {len (generated )} chart files in {FIGURES_DIR }:")
    for name in generated:
        print(f"  - {name }")


if __name__ == "__main__":
    main()
