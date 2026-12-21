#!/usr/bin/env python3
"""Reduce same-host causal traces without adding concurrent worker durations.

Data publication is only localized to the producer Redis RPC interval. The
target BLPOP invocation is not the server-side request-arrival time: its client
may still be descheduled or sending the request. Unless data was certainly
published before that invocation, retain both compatible predecessor histories.
Category disagreements remain gray, with conservative category ranges.
Every accepted path covers exactly request_start..request_complete once.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
import statistics
import sys
from typing import Iterable

CATEGORIES = ("management", "file_io", "transfer", "decode", "other")
COLORS = {"management": "#E69F00", "file_io": "#2979B8", "transfer": "#56B4E9",
          "decode": "#8D65B1", "other": "#A0A5AB"}
LABELS = {"management": "任务管理", "file_io": "文件 I/O", "transfer": "数据传输",
          "decode": "解码", "other": "等待及归因未定"}


class TraceError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise TraceError(message)


@dataclass(frozen=True)
class Segment:
    start: int
    end: int
    category: str
    source: str
    possible_categories: frozenset[str] = frozenset()

    def __post_init__(self):
        if not self.possible_categories:
            object.__setattr__(self,"possible_categories",frozenset({self.category}))


class Timeline:
    def __init__(self, start: int, segments: Iterable[Segment] = ()):
        self.start = int(start)
        self.segments = []
        for segment in segments:
            self.append(segment.start, segment.end, segment.category, segment.source,segment.possible_categories)

    @property
    def end(self):
        return self.segments[-1].end if self.segments else self.start

    def append(self, start, end, category, source, possible_categories=None):
        start, end = int(start), int(end)
        require(end >= start, f"negative interval: {source}")
        require(category in CATEGORIES, f"unknown category: {category}")
        require(start >= self.end, f"overlapping causal path: {source}")
        if start > self.end:
            self.segments.append(Segment(self.end, start, "other", "unattributed_gap",frozenset(CATEGORIES)))
        if end > start:
            possible=frozenset(possible_categories if possible_categories is not None else
                               (CATEGORIES if source=="unattributed_gap" else (category,)))
            require(possible and possible<=set(CATEGORIES),"invalid possible category set")
            display=next(iter(possible)) if len(possible)==1 else "other"
            self.segments.append(Segment(start, end, display, source,possible))
        return self

    def extend_to(self, end):
        return self.append(self.end, int(end), "other", "unattributed_gap")

    def copy(self):
        return Timeline(self.start, self.segments)

    def sums(self):
        totals = dict.fromkeys(CATEGORIES, 0)
        for segment in self.segments:
            totals[segment.category] += segment.end - segment.start
        require(sum(totals.values()) == self.end - self.start, "timeline does not close")
        return totals

    def compatible_ranges(self):
        bounds={category:{"lower":0,"upper":0} for category in CATEGORIES}
        bounds["io"]={"lower":0,"upper":0}
        io=frozenset({"file_io","transfer"})
        for segment in self.segments:
            duration=segment.end-segment.start
            possible=segment.possible_categories
            for category in CATEGORIES:
                if possible=={category}:bounds[category]["lower"]+=duration
                if category in possible:bounds[category]["upper"]+=duration
            if possible<=io:bounds["io"]["lower"]+=duration
            if possible&io:bounds["io"]["upper"]+=duration
        return bounds


def event_span(event):
    require("start_ns" in event and "end_ns" in event,
            f"missing exact boundaries for {event.get('phase')}")
    start, end = int(event["start_ns"]), int(event["end_ns"])
    require(end >= start, f"negative phase duration: {event.get('phase')}")
    return start, end


def cover(start, end, intervals):
    """Cover one actor's prefix; never assign conflicting overlays optimistically."""
    require(end >= start, "prefix ends before request start")
    clipped = []
    points = {start, end}
    for a, b, category, source in intervals:
        a, b = max(start, int(a)), min(end, int(b))
        if b > a:
            clipped.append((a, b, category, source))
            points.update((a, b))
    points = sorted(points)
    path = Timeline(start)
    for a, b in zip(points, points[1:]):
        active = [(category, source) for c, d, category, source in clipped if c <= a and d >= b]
        categories = {category for category, _ in active}
        if len(categories) == 1:
            category = next(iter(categories))
            source = "+".join(sorted({source for _, source in active}))
            possible=categories
        elif len(categories) > 1:
            category, source = "other", "overlapping_category_ambiguity"
            possible=categories
        else:
            category, source = "other", "unattributed_gap"
            possible=set(CATEGORIES)
        path.append(a, b, category, source,possible)
    return path


def conservative_merge(left, right):
    """Keep labels on which both possible equal-length causal prefixes agree."""
    require(left.start == right.start and left.end == right.end,
            "ambiguous prefixes must have equal boundaries")
    points = sorted({left.start, left.end, *[p for s in left.segments for p in (s.start, s.end)],
                     *[p for s in right.segments for p in (s.start, s.end)]})
    result = Timeline(left.start)
    for a, b in zip(points, points[1:]):
        l = next(s for s in left.segments if s.start <= a and s.end >= b)
        r = next(s for s in right.segments if s.start <= a and s.end >= b)
        possible=l.possible_categories|r.possible_categories
        if len(possible)==1:
            result.append(a,b,next(iter(possible)),"compatible_parents_agree",possible)
        else:
            result.append(a,b,"other","possible_parent_ambiguity",possible)
    return result


def one(events, description):
    events = list(events)
    require(len(events) == 1, f"expected one {description}; found {len(events)}")
    return events[0]


def phase(events, name, *, node=None, role=None, block=None):
    matches = []
    for event in events:
        if event.get("event") != "phase" or event.get("phase") != name:
            continue
        if node is not None and event.get("node_id") != node:
            continue
        if role is not None and event.get("role") != role:
            continue
        if block is not None and event.get("block_index") != block:
            continue
        matches.append(event)
    return one(matches, f"{name} node={node} role={role} block={block}")


def append_event(path, event, category, source=None, *, cutoff=None):
    start, end = event_span(event)
    if cutoff is not None:
        end = min(end, cutoff)
    if end <= path.end:
        return path
    require(start >= path.end, f"unexpected same-actor overlap: {event.get('phase')}")
    return path.append(start, end, category, source or event.get("phase", "phase"))


def attribute_trace(events, request_id, target_node, lost_index):
    events = [e for e in events if e.get("request_id") in {request_id, "policy"} or
              e.get("event") == "request_start"]
    start_event = one((e for e in events if e.get("event") == "request_start" and
                       e.get("request_id", request_id) == request_id), "request_start")
    stop_event = one((e for e in events if e.get("event") == "request_complete" and
                      e.get("request_id") == request_id), "request_complete")
    start, stop = int(start_event["start_ns"]), int(stop_event["end_ns"])
    require(stop > start, "nonpositive request duration")
    control = []
    for event in events:
        if event.get("node_id") == "coordinator" and event.get("event") == "phase" and \
                event.get("phase") in {"preflight", "planning", "decision", "command_dispatch"}:
            a, b = event_span(event)
            control.append((a, b, "management", "coordinator:" + event["phase"]))

    def command_prefix(node, role, block, cutoff):
        dispatch = one((e for e in events if e.get("event") == "phase" and
            e.get("phase") == "command_dispatch" and e.get("destination_node") == node and
            e.get("command_role") == role and e.get("block_index") == block),
            f"command dispatch {role}/{node}/{block}")
        management = phase(events, "command_management", node=node, role=role, block=block)
        received, admitted = event_span(management)
        sent_start, sent_end = event_span(dispatch)
        require(sent_start <= received, "worker received a command before dispatch started")
        # A BLPOP receiver may return before the sender gets its EVAL reply.
        # Clip the control prefix at the actual receive event, not sender return.
        intervals = [(a, min(b, received, sent_end), cat, source)
                     for a, b, cat, source in control if a < min(received, sent_end)]
        intervals.append((received, admitted, "management", f"{role}:command_management"))
        queue = phase(events, "task_queue", node=node, role=role, block=block)
        qa, qb = event_span(queue)
        require(qa >= admitted, "task queue begins before admission")
        intervals.append((qa, qb, "other", f"{role}:task_queue"))
        if role == "read":
            read = phase(events, "read", node=node, role=role, block=block)
            a, b = event_span(read)
            intervals.append((a, b, "file_io", "helper:read"))
            for name in ("data_pack", "data_connect"):
                item = phase(events, name, node=node, role=role, block=block)
                a, b = event_span(item)
                intervals.append((a, b, "transfer", "helper:" + name))
        require(cutoff >= qb, "prefix cutoff precedes task execution")
        return cover(start, cutoff, intervals)

    waits = sorted((e for e in events if e.get("event") == "phase" and
                    e.get("phase") == "helper_wait" and e.get("node_id") == target_node),
                   key=lambda e: event_span(e)[0])
    require(waits, "no helper wait events")
    blocks = [int(e["block_index"]) for e in waits]
    require(len(set(blocks)) == len(blocks) and lost_index not in blocks,
            "duplicate helper or failed block in target input trace")
    first_connect = phase(events, "helper_connect", node=target_node, role="repair", block=blocks[0])
    path = command_prefix(target_node, "repair", lost_index, event_span(first_connect)[0])
    decisions = []
    for wait in waits:
        block = int(wait["block_index"])
        helper = wait["helper_node"]
        connect = phase(events, "helper_connect", node=target_node, role="repair", block=block)
        unpack = phase(events, "helper_unpack", node=target_node, role="repair", block=block)
        publish = phase(events, "data_publish", node=helper, role="read", block=block)
        append_event(path, connect, "transfer", "target:helper_connect")
        wa, wb = event_span(wait)
        pa, pb = event_span(publish)
        require(pa <= wb, "target received data before its publisher began")
        path.extend_to(wa)
        if pb <= wa:
            path.append(wa, wb, "transfer", "ready_data_receive")
            decision = "already_published"
        else:
            # A client-side wait start does not prove that BLPOP is registered
            # at Redis. Even pa>=wa permits a delayed consumer request. Both
            # producer and consumer histories are therefore compatible here.
            join=max(pa,wa)
            path.append(wa,join,"transfer","consumer_request_progress")
            producer = command_prefix(helper, "read", block, pa)
            producer.append(pa,join,"transfer","producer_publish_progress")
            path = conservative_merge(path, producer)
            path.append(join, wb, "transfer", "compatible_parent_to_receive")
            decision = "producer_consumer_compatible"
        append_event(path, unpack, "transfer", "target:helper_unpack")
        decisions.append({"block_index": block, "helper_node": helper,
                          "decision": decision, "publish_start_ns": pa,
                          "publish_end_ns": pb, "wait_start_ns": wa,
                          "receive_end_ns": wb})

    for name, category in (("decode", "decode"), ("hash", "other"),
                           ("write", "file_io"), ("sync", "file_io")):
        item = phase(events, name, node=target_node, role="repair", block=lost_index)
        append_event(path, item, category, "target:" + name)
    result = phase(events, "result", node=target_node, role="repair", block=lost_index)
    received = one((e for e in events if e.get("event") == "result_received" and
                    e.get("role") == "repair" and e.get("result_node", e.get("source_node", e.get("node"))) == target_node),
                   "destination result_received")
    receive_time = int(received["received_ns"])
    require(receive_time <= stop, "completion predates result receipt")
    ra, rb = event_span(result)
    require(ra <= receive_time, "coordinator received result before result send began")
    path.append(ra, min(rb, receive_time), "management", "target:result_send")
    path.extend_to(receive_time)
    path.append(receive_time, stop, "management", "coordinator:result_processing")
    totals = path.sums()
    ranges=path.compatible_ranges()
    require(sum(totals.values()) == stop - start, "time categories fail exact closure")
    return {"start_ns": start, "end_ns": stop, "total_ns": stop-start,
            "categories_ns": totals, "closure_error_ns": 0,
            "category_ranges_ns":ranges,
            "ambiguous_forks": sum(d["decision"] == "producer_consumer_compatible" for d in decisions),
            "ambiguous_duration_ns": sum(s.end-s.start for s in path.segments if len(s.possible_categories)>1),
            "causal_choices": decisions,
            "segments": [{"start_ns": s.start, "end_ns": s.end,
                           "category": s.category, "source": s.source,
                           "possible_categories":sorted(s.possible_categories)} for s in path.segments]}


def load_events(directory):
    events = []
    for file in sorted((directory/"metrics").glob("*.jsonl")):
        for index, line in enumerate(file.read_text().splitlines(), 1):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise TraceError(f"invalid event {file}:{index}: {error}") from error
    require(events, "no metrics events")
    return events


def analyze_trial(directory, *, max_k=36, block_bytes=32*2**20):
    verification = json.loads((directory/"verification.json").read_text())
    require(verification.get("status") == "passed", "verification did not pass")
    result = json.loads((directory/"result.json").read_text())
    request = one(result["requests"], "request in this trial")
    require(request["status"] == "success", "repair result was not successful")
    input_requests = json.loads((directory/"requests.json").read_text())
    if isinstance(input_requests, dict):
        input_requests = input_requests["requests"]
    original_request = one(input_requests, "input request")
    events = load_events(directory)
    trace = attribute_trace(events, request["request_id"], request["target_node"], int(request["lost_index"]))
    manifest = json.loads((directory/"manifest.json").read_text())
    stripe = one((s for s in manifest["stripes"] if s["id"] == request["stripe_id"]), "requested stripe")
    k, m, block = int(stripe["k"]), int(stripe["m"]), int(stripe["block_bytes"])
    require(m == 4 and k in range(8, max_k+1, 4), "unexpected coding parameters")
    require(block == block_bytes or directory.name.startswith("smoke"),
            f"formal block size differs from expected {block_bytes} bytes")
    lost = int(request["lost_index"])
    require(lost in {0,k+m-1}, "unexpected fault position")
    reads = [e for e in events if e.get("event") == "phase" and e.get("phase") == "read" and
             e.get("request_id") == request["request_id"] and e.get("role") == "read"]
    require(len(reads) == k+m-1, "not every healthy block has a read trace")
    logical_bytes = sum(int(e["logical_bytes"]) for e in reads)
    require(logical_bytes == (k+m-1)*block//m, "helper trace bytes differ from partial repair requirement")
    checks = verification.get("checks", [])
    require(all(c.get("source_missing") and c.get("bytes_equal") and
                c.get("expected_sha256") == c.get("actual_sha256") for c in checks),
            "independent byte/SHA checks did not pass")
    require(len(checks) == 1, "one independent verification per trial is required")
    physical = [e.get("storage_read_bytes") for e in reads]
    known_physical = all(value is not None for value in physical)
    category_seconds = {category+"_s": value/1e9 for category, value in trace["categories_ns"].items()}
    worker_cpu_s = 0.0
    coordinator_cpu_s = 0.0
    for node in {e.get("node_id") for e in events}:
        samples = [e for e in events if e.get("node_id") == node and
                   "process_user_cpu_us" in e and "process_system_cpu_us" in e]
        if not samples:
            continue
        values = [int(e["process_user_cpu_us"])+int(e["process_system_cpu_us"]) for e in samples]
        delta = (max(values)-min(values))/1e6
        if node == "coordinator":
            coordinator_cpu_s += delta
        else:
            worker_cpu_s += delta
    repeat_match=re.search(r"_r(\d+)(?:__attempt\d+)?$",directory.name)
    row = {"trial": str(directory), "repeat":int(repeat_match.group(1)) if repeat_match else 1,
           "run_id": result["run_id"], "request_id": request["request_id"],
           "k": k, "m": m, "alpha": 4**((k+m)//4), "block_bytes": block,
           "lost_index": lost, "position": "first_data" if lost == 0 else "last_parity",
           "total_s": trace["total_ns"]/1e9, **category_seconds,
           "resolved_io_s": category_seconds["file_io_s"]+category_seconds["transfer_s"],
           "helper_count": k+m-1, "logical_helper_bytes": logical_bytes,
           "read_operations": sum(int(e["read_operations"]) for e in reads),
           "storage_read_bytes": sum(int(value) for value in physical) if known_physical else None,
           "storage_read_samples": sum(value is not None for value in physical),
           "sum_helper_read_s": sum((int(e["end_ns"])-int(e["start_ns"]))/1e9 for e in reads),
           "worker_cpu_s": worker_cpu_s, "coordinator_cpu_s": coordinator_cpu_s,
           "max_worker_peak_rss_kib": max((int(e.get("process_peak_rss_kib",0)) for e in events if e.get("node_id") != "coordinator"),default=0),
           "closure_error_ns": trace["closure_error_ns"], "ambiguous_forks": trace["ambiguous_forks"],
           "ambiguous_s": trace["ambiguous_duration_ns"]/1e9,
           "expected_sha256": checks[0]["expected_sha256"], "actual_sha256": checks[0]["actual_sha256"]}
    for category in (*CATEGORIES,"resolved_io"):
        row[category+"_pct"] = 100*row[category+"_s"]/row["total_s"]
    for category,bounds in trace["category_ranges_ns"].items():
        for side,value in bounds.items():
            row[category+"_"+side+"_s"]=value/1e9
            row[category+"_"+side+"_pct"]=100*value/trace["total_ns"]
    # Keep request timeout provenance; timeout is not a replacement for total wall time.
    row["request_timeout_ms"] = original_request["timeout_ms"]
    trace["trial"] = str(directory)
    return row, trace


def aggregate(rows):
    groups = []
    for k, position in sorted({(r["k"],r["position"]) for r in rows}):
        selected = [r for r in rows if r["k"] == k and r["position"] == position]
        fields = ["total_s", *[c+"_s" for c in CATEGORIES], "resolved_io_s", "worker_cpu_s", "coordinator_cpu_s",
                  "read_operations", "logical_helper_bytes", "ambiguous_s"]
        fields += [category+"_"+side+"_s" for category in (*CATEGORIES,"io") for side in ("lower","upper")]
        require(len({r["block_bytes"] for r in selected})==1,
                "one condition contains different block sizes")
        group = {"k": k, "m": 4, "alpha": selected[0]["alpha"],
                 "block_bytes":selected[0]["block_bytes"], "position": position,
                 "lost_index": selected[0]["lost_index"], "repeats": len(selected)}
        for field in fields:
            group[field] = statistics.mean(r[field] for r in selected)
        group["total_min_s"] = min(r["total_s"] for r in selected)
        group["total_max_s"] = max(r["total_s"] for r in selected)
        group["total_stdev_s"] = statistics.stdev(r["total_s"] for r in selected) if len(selected)>1 else 0
        group["storage_read_bytes"] = (statistics.mean(r["storage_read_bytes"] for r in selected)
            if all(r["storage_read_bytes"] is not None for r in selected) else None)
        for category in (*CATEGORIES,"resolved_io"):
            group[category+"_pct"] = 100*group[category+"_s"]/group["total_s"]
        for category in (*CATEGORIES,"io"):
            for side in ("lower","upper"):
                group[category+"_"+side+"_pct"]=100*group[category+"_"+side+"_s"]/group["total_s"]
            group[category+"_range_min_pct"]=min(r[category+"_lower_pct"] for r in selected)
            group[category+"_range_max_pct"]=max(r[category+"_upper_pct"] for r in selected)
        require(abs(sum(group[c+"_s"] for c in CATEGORIES)-group["total_s"])<1e-8,
                "averaged categories do not close")
        groups.append(group)
    return groups


def save_csv(path, rows):
    if not rows:
        return
    with path.open("w",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)


def configure_plotting():
    # A project-local plotting install is supported without modifying system packages.
    project = Path(__file__).resolve().parents[3]
    local = project/".deps/plotting"
    if local.is_dir():
        sys.path.insert(0,str(local))
    cache = project/".deps/matplotlib-cache"
    cache.mkdir(parents=True,exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR",str(cache))
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager
    import matplotlib.pyplot as plt
    font_candidates = ["Noto Sans CJK SC", "WenQuanYi Micro Hei", "Droid Sans Fallback"]
    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in font_candidates if f in installed),None)
    if font:
        plt.rcParams["font.family"] = [font,"DejaVu Sans"]
    plt.rcParams.update({"axes.unicode_minus":False,"pdf.fonttype":42,"ps.fonttype":42,
                         "font.size":10,"axes.spines.top":False,"axes.spines.right":False})
    return plt, bool(font)


def make_figures(groups, output):
    plt, chinese = configure_plotting()
    output.mkdir(parents=True,exist_ok=True)
    labels = LABELS if chinese else {"management":"Task management","file_io":"File I/O",
        "transfer":"Data transfer","decode":"Clay decode","other":"Wait / unresolved"}
    ks = sorted({g["k"] for g in groups})
    ymax = max(g["total_max_s"] for g in groups)*1.18
    def draw(ax,k,individual=False):
        data = [next((g for g in groups if g["k"]==k and g["position"]==p),None)
                for p in ("first_data","last_parity")]
        xs = list(range(len(data)))
        scale = max(g["total_max_s"] for g in data if g)*1.18 if individual else ymax
        bottoms = [0.0]*len(data)
        for category in CATEGORIES:
            vals=[g[category+"_s"] if g else 0 for g in data]
            ax.bar(xs,vals,bottom=bottoms,width=.56,color=COLORS[category],label=labels[category],edgecolor="white",linewidth=.35)
            for index,(g,value,bottom) in enumerate(zip(data,vals,bottoms)):
                if g and value/scale >= .10:
                    text=f"{value:.2f}s\n{g[category+'_pct']:.1f}%" if individual else f"{g[category+'_pct']:.0f}%"
                    ax.text(index,bottom+value/2,text,ha="center",va="center",fontsize=9 if individual else 8,
                            color="white" if category in {"file_io","decode"} else "#162534")
            bottoms=[b+v for b,v in zip(bottoms,vals)]
        for index,g in enumerate(data):
            if not g:
                continue
            ax.errorbar(index,g["total_s"],yerr=[[g["total_s"]-g["total_min_s"]],
                [g["total_max_s"]-g["total_s"]]],fmt="none",ecolor="#263746",capsize=4,linewidth=1.2)
            ax.text(index,g["total_max_s"]+.022*scale,f"{g['total_s']:.3f}s",ha="center",fontsize=10 if individual else 8)
        ax.set_xticks(xs,["数据块 0","末校验块"] if chinese else ["Data block 0","Last parity"])
        block_mib=next(g["block_bytes"] for g in data if g)/2**20
        ax.set_title(f"{k}+4   α={4**((k+4)//4):,}   B={block_mib:g} MiB")
        ax.set_ylim(0,scale)
        ax.set_ylabel("修复时间（秒）" if chinese else "Repair time (s)")
        ax.grid(axis="y",alpha=.16);ax.set_axisbelow(True)
    paths=[]
    for k in ks:
        fig,ax=plt.subplots(figsize=(6.4,6.7));draw(ax,k,True)
        data = [next((g for g in groups if g["k"]==k and g["position"]==p),None)
                for p in ("first_data","last_parity")]
        table_rows=[]
        for category in CATEGORIES:
            table_rows.append([labels[category],*[f"{g[category+'_s']:.4f}s ({g[category+'_pct']:.2f}%)" if g else "—" for g in data]])
        table=ax.table(cellText=table_rows,
            colLabels=["阶段","数据块 0","末校验块"] if chinese else ["Phase","Data block 0","Last parity"],
            cellLoc="center",colWidths=[.30,.35,.35],bbox=[-.12,-.66,1.12,.49])
        table.auto_set_font_size(False);table.set_fontsize(8.3)
        for (row,column),cell in table.get_celld().items():
            cell.set_linewidth(.35);cell.set_edgecolor("#D9E0E5")
            if row==0:cell.set_facecolor("#EAF0F4")
            elif column==0:cell.set_facecolor(COLORS[CATEGORIES[row-1]])
        handles,legend_labels=ax.get_legend_handles_labels()
        fig.legend(handles,legend_labels,loc="lower center",bbox_to_anchor=(.5,.045),ncol=3,frameon=False,fontsize=8)
        fig.text(.5,.018,"灰段可能属于 I/O，文件／传输无法确定时也归灰。" if chinese else
                 "Gray can include I/O whose file/transfer attribution is unresolved.",ha="center",fontsize=7)
        fig.subplots_adjust(bottom=.43,top=.91,left=.14,right=.98)
        for suffix in ("png","pdf"):
            path=output/f"breakdown_{k}_4.{suffix}";fig.savefig(path,dpi=180);paths.append(str(path))
        plt.close(fig)
    fig,axes=plt.subplots(2,4,figsize=(15.5,8),sharey=True)
    for ax,k in zip(axes.flat,ks):draw(ax,k)
    for ax in list(axes.flat)[len(ks):]:ax.axis("off")
    handles,legend_labels=axes.flat[0].get_legend_handles_labels()
    fig.legend(handles,legend_labels,loc="lower center",ncol=5,frameon=False)
    fig.suptitle("修复时间保守分解（灰色保留归因不确定性）" if chinese else "Conservative repair breakdown (gray retains attribution uncertainty)",fontsize=15)
    fig.tight_layout(rect=(0,.07,1,.95))
    for suffix in ("png","pdf"):
        path=output/f"breakdown_overview.{suffix}";fig.savefig(path,dpi=180);paths.append(str(path))
    plt.close(fig)
    fig,axes=plt.subplots(1,2,figsize=(11.8,4.5),sharey=True)
    for ax,position,title in zip(axes,("first_data","last_parity"),
                                ("首个数据块","最后一个校验块") if chinese else ("First data block","Last parity block")):
        items=sorted((g for g in groups if g["position"]==position),key=lambda g:g["k"])
        for category,color,label in (("io","#2979B8","I/O 占比范围" if chinese else "I/O compatible range"),
                                    ("management","#E69F00","调度占比范围" if chinese else "Management compatible range")):
            xs=[g["k"] for g in items]
            low=[g[category+"_lower_pct"] for g in items]
            high=[g[category+"_upper_pct"] for g in items]
            ax.fill_between(xs,low,high,color=color,alpha=.22,label=label)
            ax.plot(xs,low,color=color,marker="_",linestyle="--",linewidth=1.3)
            ax.plot(xs,high,color=color,marker="_",linestyle="--",linewidth=1.3)
        ax.set_title(title);ax.set_xticks(ks,[f"{k}+4" for k in ks],rotation=35)
        ax.set_ylim(0,100);ax.grid(alpha=.18);ax.set_xlabel("编码参数" if chinese else "Code parameters")
    axes[0].set_ylabel("占修复总时间（%）" if chinese else "Share of total repair time (%)")
    axes[0].legend(frameon=False,loc="best",fontsize=9)
    fig.suptitle("I/O 与调度占比（范围表示归因不确定性）" if chinese else "Compatible attribution ranges: I/O and task management")
    fig.text(.5,.014,"上下边界表示日志仍无法区分的部分，不是试次波动；其余时间为解码和其他。" if chinese else
             "Ranges represent client-event attribution uncertainty, not statistical confidence intervals; shares need not sum to 100%.",
             ha="center",fontsize=8)
    fig.tight_layout(rect=(0,.06,1,.93))
    for suffix in ("png","pdf"):
        path=output/f"io_vs_management.{suffix}";fig.savefig(path,dpi=180);paths.append(str(path))
    plt.close(fig)
    return {"paths":paths,"chinese_font":chinese}


def discover_trials(runs_dir, selection=None):
    if selection:
        document=json.loads(selection.read_text())
        # Runner supplies explicit successful selections; never silently pick
        # the fastest attempt when an earlier attempt failed.
        entries=document.get("trials",document.get("cases",[]))
        require(entries,"selection document has no trials/cases")
        paths=[]
        for entry in entries:
            chosen=entry.get("selected_run")
            if chosen:
                path=Path(chosen)
                if not path.is_absolute():path=selection.parent/path
                paths.append(path.resolve())
        require(len(paths)==len(set(paths)),"selection reuses the same run directory more than once")
        return paths
    return sorted({p.parent.resolve() for p in runs_dir.rglob("verification.json")})


def main():
    project=Path(__file__).resolve().parents[3]
    default_results=project/"experiments/001_baseline/results/block32_mib"
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir",type=Path,default=default_results/"runs")
    parser.add_argument("--output-dir",type=Path,
                        default=project/"experiments/002_profile/results/block32_mib/analysis")
    parser.add_argument("--selection",type=Path,
                        help="successful-attempt checkpoint; defaults to the 32 MiB baseline when using its runs directory")
    parser.add_argument("--max-k",type=int,choices=range(8,37,4),default=36)
    parser.add_argument("--block-mib",type=int,default=32)
    parser.add_argument("--expected-repeats",type=int,default=3)
    parser.add_argument("--no-plots",action="store_true")
    args=parser.parse_args()
    if args.block_mib<1 or args.expected_repeats<1:
        parser.error("block size and expected repeats must be positive")
    if args.selection is None and args.runs_dir.resolve()==(default_results/"runs").resolve():
        args.selection=default_results/"summary.json"
    args.output_dir.mkdir(parents=True,exist_ok=True)
    rows,traces,failures=[],[],[]
    for directory in discover_trials(args.runs_dir,args.selection):
        try:
            row,trace=analyze_trial(directory,max_k=args.max_k,block_bytes=args.block_mib*2**20)
            rows.append(row);traces.append(trace)
        except Exception as error:
            failures.append({"trial":str(directory),"error":str(error)})
    (args.output_dir/"failed_trials.json").write_text(json.dumps(failures,indent=2)+"\n")
    require(rows,"no complete verified trials with valid causal traces")
    require(len({r["run_id"] for r in rows})==len(rows),"selected trials reuse a run_id")
    groups=aggregate(rows)
    save_csv(args.output_dir/"trials.csv",rows)
    save_csv(args.output_dir/"summary.csv",groups)
    expected_conditions={(k,p) for k in range(8,args.max_k+1,4) for p in ("first_data","last_parity")} if args.expected_repeats==3 else {(g["k"],g["position"]) for g in groups}
    coverage_matches={(g["k"],g["position"]) for g in groups}==expected_conditions
    replicate_ids_match=all({r["repeat"] for r in rows if r["k"]==g["k"] and r["position"]==g["position"]}
        ==set(range(1,args.expected_repeats+1)) for g in groups)
    selection_info=None
    if args.selection:
        selected_document=json.loads(args.selection.read_text())
        selected_entries=selected_document.get("trials",selected_document.get("cases",[]))
        all_attempts=[a for entry in selected_entries for a in entry.get("attempts",[])]
        selection_info={"path":str(args.selection.resolve()),
            "sha256":hashlib.sha256(args.selection.read_bytes()).hexdigest(),
            "status":selected_document.get("status"),"planned_trials":len(selected_entries),
            "selected_trials":sum(bool(e.get("selected_run")) for e in selected_entries),
            "total_attempts":len(all_attempts),
            "failed_or_interrupted_attempts":[{"run_dir":a.get("run_dir"),"status":a.get("status"),
                "returncode":a.get("returncode"),"verification":a.get("verification")}
                for a in all_attempts if a.get("status") not in {"passed","running"}]}
    report={"schema_version":2,"method":"same-host client-event compatible attribution ranges",
            "time_unit":"seconds; exact accounting performed in integer nanoseconds",
            "categories":list(CATEGORIES),
            "io_definition":"possible category subset/intersection with {file_io, transfer}; gray may still be certainly I/O",
            "range_definition":"conservative outer ranges compatible with recorded client events, not sharp attainable bounds or statistical confidence intervals",
            "gray_definition":"known other work plus intervals with multiple possible categories; displayed stack is not a uniquely identified critical path",
            "valid_trials":len(rows),"invalid_trials":len(failures),
            "repeat_count_matches":all(g["repeats"]==args.expected_repeats for g in groups),
            "condition_coverage_matches":coverage_matches,
            "replicate_ids_match":replicate_ids_match,
            "expected_condition_count":len(expected_conditions),
            "expected_max_k":args.max_k,"expected_block_bytes":args.block_mib*2**20,
            "expected_repeats":args.expected_repeats,"groups":groups,"traces":traces,
            "max_closure_error_ns":max(t["closure_error_ns"] for t in traces)}
    if selection_info is not None:report["selection"]=selection_info
    selection_complete=(selection_info is None or
        (selection_info["status"]=="passed" and
         selection_info["selected_trials"]==selection_info["planned_trials"] and
         selection_info["planned_trials"]==len(expected_conditions)*args.expected_repeats))
    complete=(not failures and report["repeat_count_matches"] and coverage_matches and replicate_ids_match and selection_complete)
    report["status"]="complete" if complete else "partial"
    if not args.no_plots:
        report["figures"]=make_figures(groups,args.output_dir/"figures")
    report["analyzer_sha256"]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (args.output_dir/"attribution.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps({"valid_trials":len(rows),"invalid_trials":len(failures),
        "groups":len(groups),"repeat_count_matches":report["repeat_count_matches"],
        "condition_coverage_matches":coverage_matches,"status":report["status"],
        "max_closure_error_ns":report["max_closure_error_ns"]},indent=2))
    return 0 if complete else 1


if __name__=="__main__":
    raise SystemExit(main())
