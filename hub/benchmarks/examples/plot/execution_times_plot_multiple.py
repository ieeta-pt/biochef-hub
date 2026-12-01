
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, LogLocator
from matplotlib.lines import Line2D
import argparse

parser = argparse.ArgumentParser(
    description="Plot relative execution times from benchmark CSV files."
)
parser.add_argument("seqtk", help="CSV file containing seqtk benchmark results")
parser.add_argument("fastp", help="CSV file containing fastp benchmark results")
args = parser.parse_args()

FILES = {
    "seqtk": args.seqtk,
    "fastp": args.fastp,
}

SUBSTRATE_ORDER = [
    "native",
    "browser_firefox",
    "browser_chrome",
]

# Select which execution environments to display.
# Remove entries from this list to hide them from the plots and legend.
ACTIVE_SUBSTRATES = [
    "native",
    "browser_firefox",
    "browser_chrome",
]

SUBSTRATE_LABELS = {
    "native": "Native",
    "browser_firefox": "Firefox",
    "browser_chrome": "Chrome",
}

# Explicit colours for each execution environment.
COLORS = {
    "native": "tab:green",
    "browser_firefox": "tab:orange",
    "browser_chrome": "tab:red",
}

# Line styles distinguish stdout handling modes for seqtk.
LINESTYLES = {
    "file": "-",
    "capture": "--",
}


def load_data(tool, filename):
    df = pd.read_csv(filename)
    df["elapsed_ms"] = pd.to_numeric(df["elapsed_ms"])

    # Extract input size, accepting both MB and GB.
    size = df["scenario"].str.extract(
        r"(\d+(?:\.\d+)?)(MB|GB)", expand=True
    )

    df["size_mb"] = pd.to_numeric(size[0]) * size[1].map(
        {"MB": 1, "GB": 1000}
    )

    # Read stdout mode from the column, or infer it from the scenario.
    if "stdout_mode" in df.columns:
        df["stdout_mode"] = df["stdout_mode"].fillna("default")
    else:
        mode = df["scenario"].str.extract(
            r"-(file|capture|discard)$", expand=False
        )
        df["stdout_mode"] = mode.fillna("default")

    # Keep the modes discussed in the evaluation.
    df = df[df["stdout_mode"].isin(["file", "capture", "default"])]

    # Calculate median execution time for each configuration.
    medians = (
        df.groupby(["size_mb", "substrate", "stdout_mode"])["elapsed_ms"]
        .median()
        .reset_index()
    )

    # Normalize each result to native execution for the same
    # tool, input size, and stdout mode.
    native = (
        medians[medians["substrate"] == "native"]
        [["size_mb", "stdout_mode", "elapsed_ms"]]
        .rename(columns={"elapsed_ms": "native_ms"})
    )

    medians = medians.merge(
        native,
        on=["size_mb", "stdout_mode"],
        how="inner"
    )

    medians["ratio"] = medians["elapsed_ms"] / medians["native_ms"]
    medians["tool"] = tool

    return medians


# Load and combine both datasets.
data = pd.concat(
    [
        load_data(tool, filename)
        for tool, filename in FILES.items()
    ],
    ignore_index=True
)

# Keep only the selected execution environments.
data = data[data["substrate"].isin(ACTIVE_SUBSTRATES)]

# Preserve the configured order in the plots and legend.
active_order = [
    s for s in SUBSTRATE_ORDER if s in ACTIVE_SUBSTRATES
]

fig, axes = plt.subplots(
    1, 2,
    figsize=(11, 4.5),
)

for ax, tool in zip(axes, ["seqtk", "fastp"]):
    subset_tool = data[data["tool"] == tool]

    for substrate in active_order:
        subset = subset_tool[
            subset_tool["substrate"] == substrate
        ]

        if subset.empty:
            continue

        # seqtk distinguishes file and capture modes.
        # fastp uses a single line style because its main output
        # is written directly to files.
        modes = (
            ["file", "capture"]
            if tool == "seqtk"
            else sorted(subset["stdout_mode"].unique())
        )

        for mode in modes:
            series = subset[
                subset["stdout_mode"] == mode
            ].sort_values("size_mb")

            if series.empty:
                continue

            linestyle = (
                LINESTYLES.get(mode, "-")
                if tool == "seqtk"
                else "-"
            )

            ax.plot(
                series["size_mb"],
                series["ratio"],
                color=COLORS[substrate],
                linestyle=linestyle,
                marker="o",
                markersize=5,
            )

    ax.set_xscale("log")
    ax.set_yscale("log")
    
    if tool == "seqtk":
        # Fewer labelled ticks: 1, 5, 10, 50, ...
        ax.yaxis.set_major_locator(
            LogLocator(base=10, subs=(1.0, 5.0))
        )
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda y, _: f"{y:g}")
        )
        ax.yaxis.set_minor_formatter(plt.NullFormatter())

    else:
        # Preserve the original fastp tick configuration.
        ax.yaxis.set_major_locator(LogLocator(base=10))
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda y, _: f"{y:g}")
        )
        ax.yaxis.set_minor_formatter(
            FuncFormatter(lambda y, _: f"{y:g}")
        )
    
    ax.set_xlabel("Input size (MB)")
    ax.set_title("")
    ax.grid(True, which="both", linestyle="--", alpha=0.4)

    # Panel label.
    ax.text(
        0.03, 0.97, tool,
        transform=ax.transAxes,
        ha="left",
        va="top",
        fontweight="bold"
    )

axes[0].set_ylabel("Execution time relative to native")

# Reference line: ratio = 1 (native performance).
for ax in axes:
    ax.axhline(
        1,
        color="black",
        linewidth=0.8,
        alpha=0.6
    )

# Legend entries for active execution environments (colours).
environment_handles = [
    Line2D(
        [0], [0],
        color=COLORS[s],
        marker="o",
        linestyle="-",
        label=SUBSTRATE_LABELS[s]
    )
    for s in active_order
]

# Legend entries for output handling (line styles).
mode_handles = [
    Line2D(
        [0], [0],
        color="black",
        linestyle="-",
        label="File: stdout redirected to a file"
    ),
    Line2D(
        [0], [0],
        color="black",
        linestyle="--",
        label="Capture: stdout captured by the runtime"
    ),
]

# Execution environment legend.
legend_env = fig.legend(
    handles=environment_handles,
    title="Execution environment",
    loc="center",
    bbox_to_anchor=(0.32, 1),
    ncol=len(active_order),
    frameon=False,
    fontsize=8
)

# Output handling legend.
legend_mode = fig.legend(
    handles=mode_handles,
    title="Output handling",
    loc="center",
    bbox_to_anchor=(0.76, 1),
    ncol=1,
    frameon=False,
    fontsize=8
)

fig.tight_layout(rect=[0, 0, 1, 0.88])

fig.text(
    0.27, 0,
    "Chrome execution failed in all five runs at 3.2 GB for seqtk.",
    ha="center",
    fontsize=8
)

fig.savefig(
    "relative_execution_time.pdf",
    format="pdf",
    bbox_inches="tight"
)

plt.show()
