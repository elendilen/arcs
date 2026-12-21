"""Two publication figures for the fixed experiment 004 matrix."""
from collections import defaultdict
import importlib.util
from pathlib import Path
from statistics import median

COLORS = ("#51616D", "#D56B32", "#3478B0", "#128579", "#875199")
RULE_LABELS = {"serial": "原串行", "static": "静态均分", "b1": "每次 1 个",
               "b16": "每次 16 个", "b256": "每次 256 个", "guided": "逐步缩小批量",
               "adaptive": "按负载切换"}
INK = "#233844"


def configure():
    # The existing reporting setup selects the repository-local Matplotlib and CJK font.
    source = Path(__file__).resolve().parents[2] / "001_baseline/scripts/analyze.py"
    spec = importlib.util.spec_from_file_location("baseline_figure_settings", source)
    settings = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(settings)
    plt, chinese = settings.configure_plotting()
    if not chinese:
        raise RuntimeError("A Chinese font is required to draw the report")
    plt.rcParams.update({"axes.labelcolor": INK, "ytick.color": INK, "xtick.color": INK,
                         "text.color": INK, "axes.edgecolor": "#B3C0C9", "lines.linewidth": 1.4})
    return plt


def save(plt, fig, directory, name):
    names = []
    for suffix in ("png", "pdf"):
        path = directory / f"{name}.{suffix}"
        fig.savefig(path, dpi=190, facecolor="white")
        names.append(path.name)
    plt.close(fig)
    return names


def canvas(plt, title, subheading):
    fig = plt.figure(figsize=(11.4, 6.85))
    layout = fig.add_gridspec(2, 1, height_ratios=[2, 1], left=.09, right=.985,
                              top=.825, bottom=.14, hspace=.57)
    fig.text(.035, .938, title, fontsize=16)
    upper = fig.add_subplot(layout[0])
    lower = fig.add_subplot(layout[1])
    lower.set_title(subheading, fontsize=11.5, loc="left", pad=10)
    for axis in (upper, lower):
        axis.set_axisbelow(True)
        axis.grid(axis="y", color="#DCE3E8", linewidth=.8)
        axis.tick_params(axis="both", length=0, pad=6)
        axis.spines["left"].set_visible(False)
        axis.set_xlim(-.5, 3.5)
    return fig, upper, lower


def grouped_times(ax, xticks, ylabel, series):
    """Medians and observed extrema. Missing observations do not become zero bars."""
    from matplotlib.patches import Patch
    stride = .88 / len(series)
    maximum = max(value for _, cells in series for values in cells for value in values)
    handles = []
    for i, (legend, cells) in enumerate(series):
        offset = (i-(len(series)-1)/2)*stride
        handles.append(Patch(facecolor=COLORS[i], label=legend))
        for group, values in enumerate(cells):
            if not values:
                continue
            x = group+offset
            center, high = median(values), max(values)
            ax.bar(x, center, width=stride*.91, color=COLORS[i])
            ax.vlines(x, min(values), high, color=INK, linewidth=.8)
            ax.text(x, high + maximum*.018, f"{center:.2f}", fontsize=8.4, va="bottom", ha="center")
    ax.set_ylim(0, maximum*1.15)
    ax.set_ylabel(ylabel)
    ax.set_xticks(range(4), xticks)
    ax.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, 1.025), frameon=False,
              ncol=len(series), handlelength=1.4, columnspacing=1.55, fontsize=10.5)


def paired_dots(ax, xticks, data, threshold=False, identical=()):
    """Each gray point is a real pair. The colored crossbar is their median."""
    ax.axhline(0, color="#91A3AF", linewidth=1)
    if threshold:
        ax.axhline(10, color="#B26327", linestyle="--", linewidth=1)
    numbers = [0, 10 if threshold else 0] + [v for values in data for v in values]
    lo, hi = min(numbers), max(numbers)
    span = max(hi-lo, 2)
    ax.set_ylim(lo - .2*span, hi + .2*span)
    for group, values in enumerate(data):
        if not values:
            continue
        if group in identical:
            ax.text(group, 0, "同一规则 · 0%", ha="center", va="center", fontsize=10,
                    color=INK, bbox=dict(fc="white", ec="none", pad=1.6))
            continue
        x = group-.06
        center = median(values)
        positions = [x+.072*(i-(len(values)-1)/2) for i in range(len(values))]
        ax.scatter(positions, values, color="#9AABB6", s=26, edgecolors="white", linewidths=.4)
        ax.hlines(center, x-.19, x+.19, color="#156691", linewidth=2.7, zorder=3)
        label = f"{center:+.1f}%" if abs(center) >= .05 else "0.0%"
        ax.text(x+.215, center, label, ha="left", va="center", fontsize=10, color="#135476",
                bbox=dict(fc="white", ec="none", pad=0.8))
    ax.set_ylabel("节省时间（%）")
    ax.set_xticks(range(4), xticks)


def draw(index, selection, pairs, directory):
    directory.mkdir(parents=True, exist_ok=True)
    plt = configure()
    figures = []
    processes = (1, 4, 8, 16)
    scenes = ((0, "idle"), (0, "busy"), (39, "idle"), (39, "busy"))
    online = defaultdict(list)
    deltas = defaultdict(list)
    for g, runs in index.items():
        if not g.replay and g.k == 36:
            online[g.stage, g.lost, g.load, g.p, g.policy] = [r[g.time_key] for r in runs.values()]
    for row in pairs:
        if row["kind"] == "replay" and row["stage"] == "screen" and row["base_policy"] == "b1":
            if row["lost"] == 0 and row["load"] == "idle":
                deltas["replay", row["p"]].append(row["saved_pct"])
        elif row["kind"] == "policy_choice" and row["stage"] == "network":
            deltas["choice", row["lost"], row["load"]].append(row["saved_pct"])

    series = [(RULE_LABELS[rule], [online["screen", 0, "idle", p, rule] for p in processes])
              for rule in ("static", "b1", "b16", "b256", "guided")]
    if any(values for _, cells in series for values in cells):
        replay = [deltas["replay", p] for p in processes]
        full = all(len(v) == 3 for _, cells in series for v in cells) and all(len(v) == 3 for v in replay)
        fig, upper, lower = canvas(plt, "36+4  /  并行解码耗时与在线分配代价",
                                   "每次只领一个平面时，按原分工直接回放能节省多少时间？")
        ticks = [f"{p} 个进程" for p in processes]
        grouped_times(upper, ticks, "解码时间（秒）", series)
        paired_dots(lower, ticks, replay)
        status = "每组 3 轮" if full else "未完成，按已有样本绘制"
        fig.text(.04, .049, f"数据块 0 缺失，32 MiB，无额外干扰，{status}。柱高为中位数，细线为最小至最大值。", fontsize=9.7)
        fig.text(.04, .021, "灰点为每轮配对节省比例，蓝线为中位数。正值表示回放更快，负值表示在线分配更快。", fontsize=9.7)
        figures += save(plt, fig, directory, "decode_scaling")

    if selection and any(g.stage == "network" for g in index):
        common = selection["common"]
        chosen = [selection["selected"][f"{lost}_{load}"] for lost, load in scenes]
        series = []
        for label, rules in [("原串行", ["serial"]*4), ("每次 1 个", ["b1"]*4),
                             (f"通用规则（{RULE_LABELS[common]}）", [common]*4),
                             ("分场景优选", chosen)]:
            series.append((label, [online["network", lost, load, 1 if rule == "serial" else 8, rule]
                                   for (lost, load), rule in zip(scenes, rules)]))
        gains = [deltas["choice", lost, load] for lost, load in scenes]
        full = all(len(v) == 5 for _, cells in series for v in cells) and all(len(v) == 5 for v in gains)
        fig, upper, lower = canvas(plt, "36+4  /  实际修复时间与按场景选择规则的收益",
                                   "分场景优选相对通用规则能节省多少修复时间？")
        ticks = ["数据块 0 · 正常", "数据块 0 · 干扰", "校验块 39 · 正常", "校验块 39 · 干扰"]
        grouped_times(upper, ticks, "修复总时间（秒）", series)
        paired_dots(lower, [f"优选 {RULE_LABELS[c]}" for c in chosen], gains, threshold=True,
                    identical={i for i,c in enumerate(chosen) if c == common})
        status = "每组 5 轮" if full else "未完成，按已有样本绘制"
        fig.text(.04, .049, f"每块 32 MiB，同机 TCP，除原串行外均为 8 个进程。{status}，相同策略复用同一试次。", fontsize=9.7)
        fig.text(.04, .021, "柱高为中位数，细线为最小至最大值。下图灰点为每轮配对值，蓝线为中位数，虚线为 10% 参考线。", fontsize=9.7)
        figures += save(plt, fig, directory, "repair_time")
    return figures
