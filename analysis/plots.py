from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.ticker

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from .config import PRIMARY_LIMIT, PROFILES, Params  # noqa: E402
from .panel import PROFILE_LABELS  # noqa: E402

ARCH_STYLE: dict[str, dict[str, Any]] = {
    "edge": {"color": "#0072B2", "marker": "o", "linestyle": "-", "hatch": ""},
    "fog": {"color": "#E69F00", "marker": "s", "linestyle": "--", "hatch": "///"},
    "cloud": {"color": "#009E73", "marker": "^", "linestyle": ":", "hatch": "..."},
    "load_generator": {"color": "#BBBBBB", "marker": "x", "linestyle": "-.", "hatch": "---"},
}
FALLBACK_STYLES = (
    {"color": "#D55E00", "marker": "D", "linestyle": "-", "hatch": "xxx"},
    {"color": "#56B4E9", "marker": "v", "linestyle": "--", "hatch": "\\\\\\"},
    {"color": "#CC79A7", "marker": "P", "linestyle": ":", "hatch": "+++"},
    {"color": "#000000", "marker": "X", "linestyle": "-.", "hatch": "---"},
)
FACET_CHARTS = {"rq1_scaling_p95", "rq1_scaling_loss"}
ESTIMATED = {"en": "estimated", "tr": "tahmini"}


def setup() -> None:
    plt.rcdefaults()
    plt.rcParams.update({
        "figure.dpi": 100, "font.size": 8.5, "axes.titlesize": 9, "axes.labelsize": 8.5, "legend.fontsize": 7.5,
        "xtick.labelsize": 7.5, "ytick.labelsize": 7.5, "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.alpha": 0.3, "grid.linewidth": 0.5, "lines.linewidth": 1.4, "lines.markersize": 4.5,
        "hatch.linewidth": 0.6, "savefig.bbox": "tight", "svg.hashsalt": "agri-iot-analysis", "svg.fonttype": "path",
        "path.simplify": False, "font.family": "DejaVu Sans",
    })


def _style(identifier: str, index: int) -> dict[str, Any]:
    base = identifier.split(".")[0]
    style = dict(ARCH_STYLE.get(base, FALLBACK_STYLES[index % len(FALLBACK_STYLES)]))
    if identifier.endswith(".sf_off"):
        style["linestyle"] = (0, (5, 2, 1, 2))
        style["hatch"] = "xxx"
    return style


def _axis_label(axis: dict[str, Any], lang: str) -> str:
    unit = axis.get("unit")
    return f"{axis['label'][lang]} ({unit})" if unit else axis["label"][lang]


def _errors(points: list[dict[str, Any]], values: np.ndarray) -> np.ndarray:
    low = np.array([p.get("low", np.nan) for p in points], dtype=float)
    high = np.array([p.get("high", np.nan) for p in points], dtype=float)
    below = np.where(np.isfinite(low), np.maximum(values - low, 0), 0)
    above = np.where(np.isfinite(high), np.maximum(high - values, 0), 0)
    return np.nan_to_num(np.vstack([below, above]))


def _values(points: list[dict[str, Any]]) -> np.ndarray:
    return np.array([np.nan if p["y"] is None else p["y"] for p in points], dtype=float)


def _draw_bar(ax, chart: dict[str, Any], lang: str) -> None:
    categories: list[Any] = []
    for item in chart["series"]:
        for current in item["points"]:
            if current["x"] not in categories:
                categories.append(current["x"])
    positions = {name: index for index, name in enumerate(categories)}
    width = 0.8 / max(1, len(chart["series"]))
    for index, item in enumerate(chart["series"]):
        style = _style(item["id"], index)
        points = item["points"]
        values = _values(points)
        offsets = np.array([positions[p["x"]] for p in points], dtype=float) + (index - (len(chart["series"]) - 1) / 2) * width
        ax.bar(offsets, np.nan_to_num(values), width, yerr=_errors(points, np.nan_to_num(values)), capsize=2,
               facecolor=style["color"], edgecolor="black", hatch=style["hatch"], linewidth=0.6, label=item["label"][lang],
               error_kw={"linewidth": 0.8})
    ax.set_xticks(range(len(categories)), [str(name) for name in categories])


def _draw_line(ax, chart: dict[str, Any], series_list: list[dict[str, Any]], lang: str) -> None:
    for index, item in enumerate(series_list):
        style = _style(item["id"], index)
        points = item["points"]
        if not points:
            continue
        values = _values(points)
        ax.errorbar([p["x"] for p in points], values, yerr=_errors(points, values), color=style["color"],
                    marker=style["marker"], linestyle=style["linestyle"], capsize=2, label=item["label"][lang])
    if chart["x_axis"].get("scale") == "log":
        ticks = sorted({p["x"] for item in series_list for p in item["points"]})
        ax.set_xscale("log")
        ax.xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
        ax.xaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
        if ticks:
            ax.set_xticks(ticks, [f"{tick:g}" for tick in ticks])
    if chart["y_axis"].get("scale") == "log":
        ax.set_yscale("log")


def _draw_markers(ax, chart: dict[str, Any], identifiers: set[str] | None, lang: str) -> None:
    ids = [item["id"] for item in chart.get("series", [])]
    for marker in chart.get("markers", []):
        owner = marker.get("series")
        if owner is not None and identifiers is not None and owner not in identifiers:
            continue
        index = ids.index(owner) if owner in ids else 0
        style = _style(owner, index) if owner else {"color": "grey", "linestyle": "-."}
        draw = ax.axvline if marker["axis"] == "x" else ax.axhline
        secondary = marker.get("limit", PRIMARY_LIMIT) != PRIMARY_LIMIT
        primary_line = "-" if marker["axis"] == "x" and "limit" in marker else style["linestyle"]
        draw(marker["value"], color=style["color"], linestyle=(0, (1, 3)) if secondary else primary_line, linewidth=0.8, alpha=0.6 if secondary else 0.8)
        if marker["axis"] == "y":
            ax.annotate(marker["label"][lang], xy=(0.01, marker["value"]), xycoords=ax.get_yaxis_transform(), fontsize=5.5, va="bottom", color="dimgrey")


def _title(chart: dict[str, Any], lang: str) -> str:
    title = chart["title"][lang]
    return f"{title} ({ESTIMATED[lang]})" if chart.get("estimated") and ESTIMATED[lang] not in title.lower() else title


def _figure(chart: dict[str, Any], lang: str):
    if chart["id"] in FACET_CHARTS:
        present = {item["id"].split(".", 1)[1] for item in chart["series"]}
        profiles = [name for name in PROFILES if name in present]
        fig, axes = plt.subplots(1, max(1, len(profiles)), figsize=(6.6, 2.7), sharey=True, squeeze=False)
        for ax, profile in zip(axes[0], profiles):
            subset = [item for item in chart["series"] if item["id"].endswith("." + profile)]
            _draw_line(ax, chart, subset, lang)
            _draw_markers(ax, chart, {item["id"] for item in subset}, lang)
            ax.set_title(PROFILE_LABELS[profile][0 if lang == "en" else 1])
            ax.set_xlabel(_axis_label(chart["x_axis"], lang))
        axes[0][0].set_ylabel(_axis_label(chart["y_axis"], lang))
        axes[0][0].legend(frameon=False)
        fig.suptitle(_title(chart, lang), y=1.02, fontsize=9)
        return fig
    fig, ax = plt.subplots(figsize=(5.2, 2.9))
    if chart["kind"] == "bar":
        _draw_bar(ax, chart, lang)
    else:
        _draw_line(ax, chart, chart["series"], lang)
    _draw_markers(ax, chart, None, lang)
    ax.set_xlabel(_axis_label(chart["x_axis"], lang))
    ax.set_ylabel(_axis_label(chart["y_axis"], lang))
    ax.set_title(_title(chart, lang))
    if chart["series"]:
        ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=min(3, len(chart["series"])))
    return fig


def has_values(chart: dict[str, Any]) -> bool:
    return any(p["y"] is not None for item in chart.get("series", []) for p in item["points"])


def render(chart: dict[str, Any], folder: Path, params: Params) -> list[Path]:
    paths = []
    folder.mkdir(parents=True, exist_ok=True)
    for lang in params.langs:
        fig = _figure(chart, lang)
        for fmt in params.formats:
            path = folder / f"{chart['id']}_{lang}.{fmt}"
            if fmt == "png":
                fig.savefig(path, format="png", dpi=params.dpi, metadata={"Software": None})
            else:
                fig.savefig(path, format=fmt, metadata={"Date": None})
            paths.append(path)
        plt.close(fig)
    return paths
