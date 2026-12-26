"""One report for inverters that work in parallel. Plain Python, no Home Assistant imports.

Each inverter logs only its own solar, battery and grid share, so a report on one of them is not the whole house.
Here the energy and power are added up for the house figures, and every health check runs on each inverter by itself.
This is how EG4 Web Monitor totals a parallel group too.
"""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from . import analyzer
from .analyzer import SEVERITY_ORDER, AnalyzerError, Check, Ctx, Log

# Three solar columns are available, so a fourth inverter and up share the last one
SOLAR_GROUPS = 3
SUM_POWER = ("pinv", "prec", "peps", "pToGrid", "pToUser", "pCharge", "pDisCharge")
SUM_TODAY = ("eInvDay", "eRecDay", "eChgDay", "eDisChgDay", "eToGridDay", "eToUserDay", "eEpsDay")
HIGHEST = ("tinner", "tradiator1", "tradiator2", "tradiator3", "MaxCellTemp", "MaxCellVoltage")
LOWEST = ("MinCellTemp", "MinCellVoltage", "SOH")
AVERAGE = ("SOC(%)", "vBat(V)")
LIMITS = ("maxChgCurr", "maxDischgCurr")
COUNTERS = (*SUM_TODAY, "ePv1Day", "ePv2Day", "ePv3Day")
PER_BANK = (*AVERAGE, *LIMITS)
MAX_TOLERANCE_S = 600
# An inverter whose log ends this long before the others on a day has energy missing
SHORT_DAY_MIN = 60
# Same wires, so one inverter's reading stands for all
SAME = ("vacr", "fac", "epsVoltL1N", "epsVoltL2N")
# These look at the whole house, so they run on the totals
HOUSE_CHECKS = {"battery_grid_carrying_load": analyzer.rule_battery_grid_carrying_load}


def labels_for(count: int) -> list[str]:
    return [f"Inverter {k + 1}" for k in range(count)]


def _group_names(labels: Sequence[str]) -> list[str]:
    if len(labels) <= SOLAR_GROUPS:
        return list(labels)
    return [*labels[: SOLAR_GROUPS - 1], f"Inverters {SOLAR_GROUPS}–{len(labels)}"]


def _nearest(times: Sequence[datetime], t: datetime, tolerance_s: float) -> int | None:
    """The sample closest to a time, on the same day (the day counters restart at midnight)."""
    j = bisect_left(times, t)
    near = [i for i in (j - 1, j) if 0 <= i < len(times) and times[i].date() == t.date()
            and abs((times[i] - t).total_seconds()) <= tolerance_s]
    return min(near, key=lambda i: abs((times[i] - t).total_seconds()), default=None)


def _clock(logs: Sequence[Log], tolerance_s: float) -> list[datetime]:
    """The times of the longest log, plus those of the others wherever it has nothing."""
    times = list(max(logs, key=len).t)
    for log in logs:
        times = sorted([*times, *(t for t in log.t if _nearest(times, t, tolerance_s) is None)])
    return times


def _before_reset(log: Log) -> dict[str, set[int]]:
    """Per day counter, the samples after midnight that still hold yesterday's count."""
    days: dict[date, list[int]] = {}
    for i, t in enumerate(log.t):
        days.setdefault(t.date(), []).append(i)
    out: dict[str, set[int]] = {}
    for col in COUNTERS:
        vals, old = log.f(col), set()
        for idx in days.values():
            old.update(idx[:analyzer.late_reset([vals[i] for i in idx], [log.t[i] for i in idx]) or 0])
        out[col] = old
    return out


def combine_rows(
    logs: Sequence[Log], shared_battery: bool, off_grid: bool = False, live_volts: float = 100.0
) -> list[dict[str, Any]]:
    """House totals on one clock, for every time at least one inverter has a sample.

    Power is left out where an inverter has no sample, because a sum without it would look like a real drop.
    Daily energy keeps that inverter's last count for the day instead.
    """
    # One and a half sample intervals, but a sparse log must not lend its old samples to the others
    tolerance = min(90 * max(log.interval for log in logs), MAX_TOLERANCE_S)
    counts: list[dict[str, float]] = [{} for _ in logs]
    lifetime: list[float | None] = [None for _ in logs]
    stale = [_before_reset(log) for log in logs]
    day: date | None = None
    out: list[dict[str, Any]] = []
    for t in _clock(logs, tolerance):
        if t.date() != day:
            day, counts = t.date(), [{} for _ in logs]
        at = [_nearest(log.t, t, tolerance) for log in logs]
        present = [(log, i) for log, i in zip(logs, at) if i is not None]
        row: dict[str, Any] = {"_t": t, "Time": t.strftime("%Y-%m-%d %H:%M:%S")}

        def values(col: str) -> list[float]:
            return [v for log, i in present if (v := log.f(col)[i]) is not None]

        for k, (log, i) in enumerate(zip(logs, at)):
            if i is None:
                continue
            for col in COUNTERS:
                if (v := log.f(col)[i]) is not None and i not in stale[k][col]:
                    counts[k][col] = max(v, counts[k].get(col, 0.0))
            if (v := log.f("eChgAll")[i]) is not None:
                lifetime[k] = v
        for col in SUM_TODAY:
            if have := [c[col] for c in counts if col in c]:
                row[col] = sum(have)
        if None not in lifetime:
            row["eChgAll"] = sum(lifetime)
        for k, c in enumerate(counts):
            if (solar := [c[p] for p in ("ePv1Day", "ePv2Day", "ePv3Day") if p in c]):
                col = f"ePv{min(k, SOLAR_GROUPS - 1) + 1}Day"
                row[col] = row.get(col, 0.0) + sum(solar)

        if len(present) == len(logs):
            for col in SUM_POWER:
                if len(have := values(col)) == len(logs):
                    row[col] = sum(have)
            for k, (log, i) in enumerate(present):
                if solar := [v for p in ("ppv1", "ppv2", "ppv3") if (v := log.f(p)[i]) is not None]:
                    col = f"ppv{min(k, SOLAR_GROUPS - 1) + 1}"
                    row[col] = row.get(col, 0.0) + sum(solar)
            if off_grid:
                # Already the balance of each inverter
                if len(have := values("pLoad")) == len(logs):
                    row["pLoad"] = sum(have)
            elif {"pinv", "pToUser", "pToGrid"} <= row.keys():
                # From the power balance: what each inverter calls its load isn't reliable in parallel
                through = row["pinv"] - row.get("prec", 0.0)
                if "prec" not in row and {"pCharge", "pDisCharge"} <= row.keys():
                    # Without it, charging from the grid would look like house load
                    solar = sum(row.get(p, 0.0) for p in ("ppv1", "ppv2", "ppv3"))
                    through = solar + row["pDisCharge"] - row["pCharge"]
                row["pLoad"] = max(through + row["pToUser"] - row["pToGrid"], 0.0)

        for cols, pick in ((HIGHEST, max), (LOWEST, min), (AVERAGE, lambda v: round(sum(v) / len(v), 2)),
                           (SAME, lambda v: v[0]), (LIMITS, max if shared_battery else sum)):
            for col in cols:
                have = values(col)
                # With separate banks, one bank's figure is not the system's
                if have and (shared_battery or col not in PER_BANK or len(have) == len(logs)):
                    row[col] = pick(have)
        # With grid on every inverter, the highest reading counts. Otherwise the first one decides, as before
        volts = values("vacr")
        if volts and min(volts) > live_volts:
            row["vacr"] = max(volts)
        states = [str(log.rows[i].get("Status", "")) for log, i in present]
        row["Status"] = next((s for s in states if "off" in s.lower() and "grid" in s.lower()), states[0])
        for col in ("warningCode", "faultCode"):
            if any(col in log.rows[i] for log, i in present):
                bits = 0
                for log, i in present:
                    bits |= analyzer._code(log.rows[i].get(col, ""))
                row[col] = f"0x{bits:X}"
        out.append(row)
    return out


def _merge(rid: str, found: Sequence[tuple[str, Check]], shared_battery: bool) -> Check:
    """One line per check: the worst inverter decides, and each one that stands out is named."""
    worst = max((x for _label, x in found), key=lambda x: SEVERITY_ORDER[x.severity])
    if worst.severity == "no_data":
        return worst
    # The same grid and the same bank need no names, unless the inverters don't agree
    agree = len({x.severity for _label, x in found if x.severity != "no_data"}) == 1
    if agree and (rid.startswith("grid_") or (rid.startswith("battery_") and shared_battery)):
        return worst
    if len({(x.severity, x.result) for _label, x in found}) == 1 and worst.severity == "ok":
        return worst
    named = [(label, x) for label, x in found if SEVERITY_ORDER[x.severity] >= SEVERITY_ORDER["info"]]
    actions: list[str] = []
    for label, x in named:
        actions += [f"{label}: {a}" for a in x.actions or ([x.action] if x.action else [])
                    if a and not a.startswith("None")]
    if len(named) > 1 and len({x.title for _label, x in named}) == 1:
        title = f"{worst.title} ({', '.join(label for label, _x in named)})"
    else:
        title = " · ".join(f"{label}: {x.title}" for label, x in named) or worst.title
    return replace(
        worst,
        result=" · ".join(f"{label}: {x.result}" for label, x in found),
        title=title,
        detail=" ".join(f"{label}: {x.detail}" for label, x in named),
        action=actions[0] if actions else worst.action,
        actions=actions,
        facts=[(f"{label} · {name}", text) for label, x in found for name, text in x.facts],
    )


def _member_settings(settings: Mapping[str, Any], k: int, count: int, shared_battery: bool) -> dict[str, Any]:
    """The first inverter keeps the plain warning history; the others have their own."""
    history = settings.get("code_history") or {}
    prefix = f"{k + 1}:"
    own = ({c: d for c, d in history.items() if ":" not in c} if k == 0
           else {c[len(prefix):]: d for c, d in history.items() if c.startswith(prefix)})
    out = {**settings, "code_history": own}
    inputs = settings.get("pv_inputs") or []
    if k < len(inputs):
        out.update({key: inputs[k][key] for key in ("array_names", "strings_per_input", "mppt_limits_a") if key in inputs[k]})
    if not shared_battery:
        packs = [i.get("pack_count") or 0 for i in inputs] if len(inputs) == count else []
        total = int(settings.get("pack_count") or 0)
        if packs and all(packs):
            share = packs[k] / sum(packs)
        else:
            # An uneven total can't be shared out; without a count, the log's own highest limit is the yardstick
            packs, share = [0 if total % count else total // count] * count, 1 / count
        out["pack_count"] = packs[k]
        out["battery_kwh"] = (settings.get("battery_kwh") or 0) * share or None
    return out


def _alarm_rows(house: Ctx, ctxs: Sequence[Ctx], labels: Sequence[str], checks: Sequence[Check],
                by_member: Sequence[Sequence[Check]], occ: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The alarm table. One row for the house where the inverters agree, else one for each inverter that has something."""
    rows = analyzer.alarms(house, checks, occ)
    own = [analyzer.alarms(c, m, occ) for c, m in zip(ctxs, by_member)]
    # The inverters log the same event a few minutes apart
    slack = 2 * max(c.log.interval for c in (house, *ctxs))
    # Codes and BMS alarms (the first three) are already added up
    out = rows[:3]
    for whole in rows[3:]:
        kind = whole["alarm"].split(" (")[0]
        # An inverter without a known pack count has no pack row
        member = [(label, r) for label, table in zip(labels, own) for r in table if r["alarm"].split(" (")[0] == kind]
        found = [(label, r) for label, r in member if r["count"] or r["verdict"] != "ok"]
        if not found or all(_same_alarm(whole, r, slack) for _label, r in member):
            out.append(whole)
        else:
            out += [{**r, "alarm": f"{label}: {r['alarm']}"} for label, r in found]
    return out


def _same_alarm(a: dict[str, Any], b: dict[str, Any], slack_min: float) -> bool:
    if (a["verdict"], a["count"]) != (b["verdict"], b["count"]):
        return False
    for key in ("first", "last"):
        if (a[key] is None) != (b[key] is None):
            return False
        if a[key] and abs((datetime.fromisoformat(a[key]) - datetime.fromisoformat(b[key])).total_seconds()) > slack_min * 60:
            return False
    return True


def _short_days(ctxs: Sequence[Ctx], labels: Sequence[str], days: Sequence[date]) -> list[Check]:
    out = []
    for c, label in zip(ctxs, labels):
        missing = [d for d in days if d not in c.day_idx]
        if missing:
            shown = ", ".join(analyzer._day(d) for d in missing)
            out.append(Check("note_inverter_missing", "watch", "", title=f"{label} has no data for {shown}",
                             detail=f"The totals for {shown} leave out {label}, so they are too low."))
        for d in days:
            if d in missing:
                continue
            ends = c.log.t[c.day_idx[d][-1]]
            latest = max(x.log.t[x.day_idx[d][-1]] for x in ctxs if d in x.day_idx)
            if (latest - ends).total_seconds() / 60 > SHORT_DAY_MIN:
                out.append(Check("note_inverter_missing", "watch", "",
                                 title=f"{label} has no data after {analyzer._hm(ends)} on {analyzer._day(d)}",
                                 detail=f"The totals for {analyzer._day(d)} leave out {label} after that, "
                                        "so they are too low."))
    return out


def build_report(
    members: Mapping[str, list[dict[str, Any]]], settings: dict[str, Any], start: date, end: date
) -> dict[str, Any]:
    """One report from ``{serial: rows}``, in the order the inverters were chosen. One inverter works as before."""
    if len(members) == 1:
        return analyzer.build_report_from_rows(next(iter(members.values())), settings, start, end)
    shared = settings.get("shared_battery") is not False
    labels = labels_for(len(members))
    logs = [Log(rows) for rows in members.values()]
    for label, log in zip(labels, logs):
        if len(log) < 10:
            raise AnalyzerError(f"There is no data for {label} in this range, so the totals would be wrong")
    off_grid = analyzer.is_off_grid(settings)
    logs = [analyzer.with_backup_output(log, settings) for log in logs]

    ctxs = [analyzer._build_ctx(log, _member_settings(settings, k, len(logs), shared), start, end)
            for k, log in enumerate(logs)]
    ceiling = settings.get("output_ceiling_kw")
    combined = Log(combine_rows(logs, shared, off_grid, analyzer.live_grid_volts(settings)))
    combined.no_grid = all(log.no_grid for log in logs)
    house = analyzer._build_ctx(
        combined,
        {**settings, "array_names": _group_names(labels), "mppt_limits_a": [], "strings_per_input": [],
         "solar_by_inverter": True,
         "output_ceiling_kw": ceiling * len(logs) if ceiling else None},
        start, end,
    )
    house.members = ctxs

    by_member = [[rule(c) for rule in analyzer.RULES] for c in ctxs]
    checks = []
    for n, first in enumerate(by_member[0]):
        rule = HOUSE_CHECKS.get(first.id)
        checks.append(rule(house) if rule else _merge(first.id, [(l, m[n]) for l, m in zip(labels, by_member)], shared))

    # Before the alarm table, which takes its colours from these
    known = analyzer.known_issue_ids(settings)
    for found in (checks, *by_member):
        analyzer.apply_known_issues(found, known)

    occ: dict[str, list[dict[str, Any]]] = {"fault": [], "warning": [], "bms": []}
    for k, (label, c) in enumerate(zip(labels, ctxs)):
        for kind in ("fault", "warning"):
            for o in analyzer.code_occurrences(c, kind):
                occ[kind].append({**o, "inverter": label, "name": f"{label}: {o['name']}", "why": f"{label}: {o['why']}",
                                  "history_key": o["code"] if k == 0 else f"{k + 1}:{o['code']}"})
        bms = analyzer.bms_occurrences(c)
        if not shared:
            occ["bms"] += [{**o, "name": f"{label}: {o['name']}"} for o in bms]
        elif not occ["bms"]:
            occ["bms"] = bms

    temps = []
    cells_shown = False
    for label, c in zip(labels, ctxs):
        rows = analyzer.temperatures(c)
        has_cells = any(r["column"] in ("MinCellTemp", "MaxCellTemp") for r in rows)
        for r in rows:
            if r["column"] in ("MinCellTemp", "MaxCellTemp") and shared:
                if not cells_shown:
                    temps.append(r)
            else:
                temps.append({**r, "sensor": f"{label} · {r['sensor']}"})
        cells_shown = cells_shown or has_cells
    total = sum(d["pv"] for d in house.daily) or 1
    mppt = [{**r, "label": f"{label} · {r['label']}", "share_pct": round(r["kwh"] / total * 100, 1)}
            for label, c in zip(labels, ctxs) for r in analyzer.mppt_rows(c)]

    notes = [x for x in analyzer._notes(house) if x.id != "note_share_drift"]
    ends = ", ".join(f"{label} is the one ending in {serial[-4:]}" for label, serial in zip(labels, members))
    notes.append(Check("note_parallel", "info", "", title=f"{len(logs)} inverters added together",
                       detail=f"Energy and power are the total of all your inverters, and each one is checked by "
                              f"itself. {ends}. "
                              + ("They are treated as sharing one battery bank." if shared
                                 else "Each is treated as having its own battery bank.")))
    report = analyzer.assemble(house, checks, occ, _short_days(ctxs, labels, house.days) + notes,
                               temps=temps, mppt=mppt, alarm_rows=_alarm_rows(house, ctxs, labels, checks, by_member, occ))
    report["inverters"] = len(logs)
    report["summary"] = f"{len(logs)} inverters together. {report['summary']}"
    return report
