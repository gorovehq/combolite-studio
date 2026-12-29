"""Effect recipes: what followed each command, measured from the stored metrics.

A recipe is a JSON object that says where the commands, sessions and metrics are,
how to compare before with after, and how to draw the result. It is data only:
compute() does the measuring, so the same recipe on the same data always gives
the same scores. No GTK here.

For each command and each metric series of the same target (device, port):

  baseline   the periods before the command, back to the previous change there
  response   the periods after it, up to the next change there
  change     the largest sustained move away from the baseline's median
  strength   change / the baseline's normal variation, less what series without
             a command did at the same moment
  intensity  strength on a log scale, 0 (within normal variation) to 1 (FULL or more)

A strength says what followed a command. It does not prove the command caused it.
"""
from __future__ import annotations

import copy
import math
import statistics
from bisect import bisect_left
from dataclasses import dataclass, field

from .backend import BackendError

NORMAL = 3.0          # strengths up to this are normal variation
FULL = 12.0           # strengths from this on are drawn at full intensity
SUSTAIN = 5           # periods a move must last to count as sustained
MIN_PERIODS = 5       # fewer than this on either side is too little to compare
MAX_CONTROLS = 24     # series compared with, per command and metric
SHAPE_BEFORE, SHAPE_AFTER = 8, 24     # length of an effect's vector: 32
RECIPE_POOL = "studio_recipes"
KIND = "effect_recipe"

DEFAULTS = {
    "kind": KIND,
    "version": 1,
    "title": "Effects",
    "commands": {"store": "", "time": "ts", "text": "command", "match": [], "session": "",
                 "undo_prefix": "no ", "harmless": ["show "]},
    "sessions": {"store": "", "id": "id", "label": ""},
    "metrics": {"store": "", "time": "ts", "name": "", "value": "value"},
    "effect": {"before_s": 1800, "after_s": 1800, "period_s": 60, "aggregate": "mean"},
    "swarm": {"color_by": "strength", "fade": 0.25, "pin": 3, "show_commands": True},
    "timeline": {"before_s": 1800, "after_s": 3600, "period_s": 60, "aggregate": "mean"},
}
AGGREGATES = {"mean": statistics.fmean, "sum": sum, "max": max, "min": min, "count": len}
COLOR_BY = ("strength", "direction")


class RecipeError(BackendError):
    """The recipe cannot be used; the message says which part and why."""


# ---------------------------------------------------------------- recipe
def make_recipe(recipe: dict) -> dict:
    """The recipe with defaults filled in. Raises RecipeError for unknown keys
    (a misspelled one must not be ignored) and values of the wrong kind."""
    if not isinstance(recipe, dict):
        raise RecipeError("A recipe must be a JSON object")
    out = copy.deepcopy(DEFAULTS)
    for key, val in recipe.items():
        if key.startswith("_"):
            continue            # _id and _rev of a stored document
        if key not in out:
            raise RecipeError(f"Unknown recipe part '{key}'. Known: {', '.join(DEFAULTS)}")
        if not isinstance(DEFAULTS[key], dict):
            out[key] = val
            continue
        if not isinstance(val, dict):
            raise RecipeError(f"'{key}' must be an object")
        for k, v in val.items():
            if k not in out[key]:
                raise RecipeError(f"Unknown setting '{key}.{k}'. Known: {', '.join(DEFAULTS[key])}")
            out[key][k] = v
    if out["kind"] != KIND or out["version"] != 1:
        raise RecipeError("This is not a version 1 effect recipe")
    for part in ("commands", "metrics"):
        if not out[part]["store"]:
            raise RecipeError(f"'{part}.store' must name a table")
    for k in ("match", "harmless"):
        v = out["commands"][k]
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise RecipeError(f"'commands.{k}' must be a list of texts")
    for part in ("effect", "timeline"):
        p = out[part]
        for k in ("before_s", "after_s", "period_s"):
            if isinstance(p[k], bool) or not isinstance(p[k], (int, float)) or not 0 < p[k] < 1e9:
                raise RecipeError(f"'{part}.{k}' must be a number of seconds above 0")
        if min(p["before_s"], p["after_s"]) < MIN_PERIODS * p["period_s"]:
            raise RecipeError(f"'{part}': before and after must each hold at least {MIN_PERIODS} periods")
        if (p["before_s"] + p["after_s"]) / p["period_s"] > 5000:
            raise RecipeError(f"'{part}': more than 5000 periods; make period_s longer")
        if p["aggregate"] not in AGGREGATES:
            raise RecipeError(f"'{part}.aggregate' must be one of {', '.join(AGGREGATES)}")
    s = out["swarm"]
    if s["color_by"] not in COLOR_BY:
        raise RecipeError(f"'swarm.color_by' must be one of {', '.join(COLOR_BY)}")
    if isinstance(s["fade"], bool) or not isinstance(s["fade"], (int, float)) or not 0 <= s["fade"] <= 1:
        raise RecipeError("'swarm.fade' must be between 0 and 1")
    if isinstance(s["pin"], bool) or not isinstance(s["pin"], int) or not 0 <= s["pin"] <= 50:
        raise RecipeError("'swarm.pin' must be a whole number from 0 to 50")
    return out


def load_recipes(backend) -> list[tuple[str, dict]]:
    """[(document id, recipe)] of every recipe stored in the open database."""
    if not any(s.name == RECIPE_POOL for s in _pools(backend)):
        return []
    out = []
    for hit in backend.doc_list(RECIPE_POOL, 200):
        doc = backend.doc_get(RECIPE_POOL, hit.id)
        if doc.get("kind") == KIND:
            out.append((hit.id, {k: v for k, v in doc.items() if not k.startswith("_")}))
    return out


def save_recipe(backend, recipe: dict, doc_id: str | None = None) -> str:
    """Stores the recipe, as a new revision when doc_id is given."""
    recipe = make_recipe(recipe)
    if doc_id:
        backend.doc_put(RECIPE_POOL, doc_id, recipe)
        return doc_id
    if not any(s.name == RECIPE_POOL for s in _pools(backend)):
        backend.create_pool(RECIPE_POOL)
    return backend.doc_create(RECIPE_POOL, recipe)


def _pools(backend):
    return [s for s in backend.list_stores() if s.model.value == "document"]


# ---------------------------------------------------------------- results
@dataclass
class Command:
    id: int               # the row's entry ID
    ts: float
    text: str
    target: tuple         # values of commands.match; None matches anything
    session: object = None
    undoes: "Command | None" = None
    undone_by: "Command | None" = None

    @property
    def where(self):
        return "/".join(str(x) for x in self.target if x is not None)


@dataclass
class Effect:
    command: Command
    metric: str
    target: tuple
    baseline: float
    change: float               # largest sustained move from the baseline
    noise: float                # the baseline's normal variation
    background: float           # strength of the same moment elsewhere
    strength: float             # signed: below 0 is a drop
    lasted_s: float             # time spent outside normal variation
    settled_s: float | None     # until it stayed near its final level; None: it did not
    remaining: float | None     # share of the change left after an undo; None: not undone
    cut_short: bool             # another change there ended a window early
    shape: list = field(default_factory=list)
    after: list = field(default_factory=list)       # (seconds from the command, value) per period
    intensity: float = 0.0

    @property
    def where(self):
        return "/".join(str(x) for x in self.target)

    def score(self, value, noise=None, baseline=None):
        """Intensity of one period after the command, -1 (fell) to 1 (rose)."""
        noise, baseline = noise or self.noise, self.baseline if baseline is None else baseline
        s = _net((value - baseline) / noise, self.background)
        return math.copysign(intensity(s), s)

    @property
    def label(self):
        return f"{self.command.text} · {self.metric} {self.where}"


@dataclass
class Collation:
    recipe: dict
    sessions: dict              # session key -> (row's entry ID or None, label)
    commands: list
    effects: list               # strongest first
    series: dict                # (metric, target) -> (times, values)
    skipped: int                # command and series pairs with too little data


# ---------------------------------------------------------------- measuring
def _table(backend, store, wanted, part):
    """[(entry ID, {field: value})]; checks the fields exist, because a missing
    one would otherwise read as empty."""
    have = [r[0] for r in backend.table_schema(store).rows]
    for f in wanted:
        if f not in have:
            raise RecipeError(f"'{part}': table {store} has no column '{f}'. It has: {', '.join(have)}")
    res = backend.table_rows(store, 0, 1 << 60)
    at = [(f, res.columns.index(f)) for f in wanted]
    return [(rid, {f: r[i] for f, i in at}) for rid, r in zip(res.row_ids or [None] * len(res.rows), res.rows)]


def _number(v):
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v else float(v)


def buckets(series, t0, start, end, period, aggregate):
    """[(seconds from t0 to the middle of the period, value)] of the periods in
    [start, end) that hold data. Periods are counted from t0, so none spans it."""
    times, values = series
    i, n = bisect_left(times, start), bisect_left(times, end)
    out, agg = [], AGGREGATES[aggregate]
    while i < n:
        k = math.floor((times[i] - t0) / period)
        j = i
        while j < n and math.floor((times[j] - t0) / period) == k:
            j += 1
        out.append(((k + 0.5) * period, float(agg(values[i:j]))))
        i = j
    return out


def _spread(vals):
    return statistics.pstdev(vals) if len(vals) > 1 else 0.0


def _usual_spread(pts, n):
    """The median spread of n periods in a row, so that a short baseline that
    happens to be calm does not make ordinary values look like an effect."""
    vals = [v for _, v in pts]
    parts = [_spread(vals[i:i + n]) for i in range(0, len(vals), n) if len(vals) - i >= MIN_PERIODS or i == 0]
    return statistics.median(parts) if parts else 0.0


def _rolling(vals, k):
    k = min(k, len(vals))
    return [statistics.median(vals[i:i + k]) for i in range(len(vals) - k + 1)]


def _measure(before, after, floor):
    """(baseline, noise, change) of one series, or None with too little data."""
    if len(before) < MIN_PERIODS or len(after) < MIN_PERIODS:
        return None
    b = [v for _, v in before]
    base = statistics.median(b)
    noise = max(_spread(b), 0.05 * abs(base), floor)
    change = max((v - base for v in _rolling([v for _, v in after], SUSTAIN)), key=abs)
    return base, noise, change


def _settled(after, noise):
    vals = [v for _, v in after]
    end = vals[-max(3, len(vals) // 3):]
    final = statistics.median(end)
    noise = max(noise, _spread(end))        # the new level may vary more than the old
    for i in range(len(vals) - 2):
        rest = vals[i:]
        if sum(abs(v - final) > NORMAL * noise for v in rest) <= 0.1 * len(rest) and abs(rest[0] - final) <= NORMAL * noise:
            return max(0.0, after[i][0] - (after[0][0] if i == 0 else 0))
    return None


def _shape(before, after, base, noise, before_s, after_s):
    """The course of the metric as a vector, so that like effects are near."""
    def sample(pts, start, span, n):
        out, last = [], 0.0
        for k in range(n):
            a, b = start + span * k / n, start + span * (k + 1) / n
            vals = [v for o, v in pts if a <= o < b]
            last = math.asinh((statistics.fmean(vals) - base) / noise) if vals else last
            out.append(last)
        return out
    return sample(before, -before_s, before_s, SHAPE_BEFORE) + sample(after, 0, after_s, SHAPE_AFTER)


def intensity(strength):
    s = abs(strength)
    return min(1.0, math.log(s / NORMAL) / math.log(FULL / NORMAL)) if s > NORMAL else 0.0


def _net(own, background):
    """What is left of a strength beyond what happened everywhere."""
    return own - background if (own - background) * own > 0 else 0.0


def _covers(target, other):
    return all(a is None or a == b for a, b in zip(target, other))


def _pair_undos(commands, prefix):
    if not prefix:
        return
    open_ = {}
    for c in commands:                      # in time order
        text = " ".join(c.text.lower().split())
        if text.startswith(prefix.lower()):
            done = open_.pop((c.target, text[len(prefix):].strip()), None)
            if done:
                c.undoes, done.undone_by = done, c
        else:
            open_[(c.target, text)] = c


def compute(backend, recipe: dict) -> Collation:
    """Measures every command of the recipe. Only reads."""
    rec = make_recipe(recipe)
    rc, rm, rs, ef = rec["commands"], rec["metrics"], rec["sessions"], rec["effect"]
    match = rc["match"]

    want = [rc["time"], rc["text"], *match] + ([rc["session"]] if rc["session"] else [])
    commands = []
    for rid, r in _table(backend, rc["store"], want, "commands"):
        ts = _number(r[rc["time"]])
        if ts is not None and r[rc["text"]]:
            commands.append(Command(rid, ts, str(r[rc["text"]]), tuple(r[f] for f in match),
                                    r[rc["session"]] if rc["session"] else None))
    commands.sort(key=lambda c: (c.ts, c.id or 0))
    _pair_undos(commands, rc["undo_prefix"])

    sessions = {}
    if rs["store"]:
        fields = [rs["id"]] + ([rs["label"]] if rs["label"] else [])
        for rid, r in _table(backend, rs["store"], fields, "sessions"):
            sessions[r[rs["id"]]] = (rid, str(r[rs["label"]] if rs["label"] else r[rs["id"]]))

    raw = {}
    want = [rm["time"], rm["value"], *match] + ([rm["name"]] if rm["name"] else [])
    for _, r in _table(backend, rm["store"], want, "metrics"):
        ts, v = _number(r[rm["time"]]), _number(r[rm["value"]])
        if ts is not None and v is not None:
            key = (str(r[rm["name"]]) if rm["name"] else rm["value"], tuple(r[f] for f in match))
            raw.setdefault(key, []).append((ts, v))
    series = {}
    for key, pts in raw.items():
        pts.sort()
        series[key] = ([p[0] for p in pts], [p[1] for p in pts])

    period, agg = ef["period_s"], ef["aggregate"]
    # What each series varies by at the least
    by_metric = {}
    for key in series:
        by_metric.setdefault(key[0], []).append(key)
    floors, per_window = {}, max(MIN_PERIODS, round(ef["before_s"] / period))
    for keys in by_metric.values():
        usual = {k: _usual_spread(buckets(series[k], series[k][0][0], series[k][0][0], math.inf, period, agg), per_window)
                 for k in keys}
        span = max(max(series[k][1]) for k in keys) - min(min(series[k][1]) for k in keys)
        least = max(0.25 * statistics.median(usual.values()), 0.002 * span) or 1.0
        floors.update({k: max(u, least) for k, u in usual.items()})

    harmless = tuple(h.lower() for h in rc["harmless"])
    changing = [c for c in commands if not (harmless and c.text.lower().startswith(harmless))]

    def windows(key, ts, me):
        """The periods around ts, not reaching past other changes to the series."""
        lo, hi, cut = ts - ef["before_s"], ts + ef["after_s"], False
        for c in changing:
            if c is me or not _covers(c.target, key[1]):
                continue
            if lo < c.ts <= ts:
                lo, cut = c.ts, True
            elif ts < c.ts < hi:
                hi, cut = c.ts, True
        s = series[key]
        return buckets(s, ts, lo, ts, period, agg), buckets(s, ts, ts, hi, period, agg), cut

    effects, skipped, found = [], 0, {}
    for c in commands:
        for m, keys in by_metric.items():
            mine = [k for k in keys if _covers(c.target, k[1])]
            # Series nobody touched around this time show what happened anyway
            busy = [o.target for o in changing if abs(o.ts - c.ts) < ef["before_s"] + ef["after_s"]]
            calm = [k for k in keys if k not in mine and not any(_covers(t, k[1]) for t in busy)]
            step = max(1, len(calm) // MAX_CONTROLS)
            other = [r for r in (_measure(*windows(k, c.ts, c)[:2], floors[k]) for k in calm[::step]) if r]
            background = statistics.median(ch / n for _, n, ch in other) if len(other) >= 3 else 0.0
            for k in mine:
                before, after, cut = windows(k, c.ts, c)
                r = _measure(before, after, floors[k])
                if r is None:
                    skipped += 1
                    continue
                base, noise, change = r
                e = Effect(c, m, k[1], base, change, noise, background, _net(change / noise, background),
                           sum(abs(v - base) > NORMAL * noise for _, v in after) * period,
                           _settled(after, noise), None, cut,
                           _shape(before, after, base, noise, ef["before_s"], ef["after_s"]), after)
                found[(id(c), k)] = e
                effects.append(e)

    # What is left of a change once the command is undone
    for e in effects:
        undo = e.command.undone_by
        later = found.get((id(undo), (e.metric, e.target))) if undo else None
        if later and abs(e.strength) > NORMAL:
            vals = [v for _, v in later.after]
            left = statistics.median(vals[-max(3, len(vals) // 3):]) - e.baseline
            e.remaining = 0.0 if abs(left) <= NORMAL * e.noise else left / e.change

    for e in effects:
        e.intensity = intensity(e.strength)
    effects.sort(key=lambda e: (-abs(e.strength), e.command.ts, e.metric, e.where))
    return Collation(rec, sessions, commands, effects, series, skipped)


# ---------------------------------------------------------------- timeline
@dataclass
class Timeline:
    points: list                # (seconds from the command, value)
    baseline: float             # the median before the command
    noise: float
    marks: list                 # (seconds from the command, text) of other commands there
    period_s: float
    aggregate: str


def timeline(col: Collation, e: Effect, settings: dict | None = None) -> Timeline:
    """The metric per period around the effect's command, for drawing."""
    rec = make_recipe({**col.recipe, "timeline": {**col.recipe["timeline"], **(settings or {})}})
    t, ef, ts = rec["timeline"], rec["effect"], e.command.ts
    lo, hi = ts - t["before_s"], ts + t["after_s"]
    pts = buckets(col.series[(e.metric, e.target)], ts, lo, hi, t["period_s"], t["aggregate"])
    marks = [(c.ts - ts, c.text) for c in col.commands
             if c is not e.command and lo <= c.ts < hi and _covers(c.target, e.target)]
    # Values of other period lengths or aggregates are not on the baseline's scale
    same = (t["period_s"], t["aggregate"]) == (ef["period_s"], ef["aggregate"])
    before = [v for o, v in pts if o < 0]
    base = e.baseline if same or not before else statistics.median(before)
    return Timeline(pts, base, e.noise if same else _spread(before), marks, t["period_s"], t["aggregate"])


# ---------------------------------------------------------------- storing
def save_collection(backend, col: Collation, name: str) -> dict:
    """Writes the result as stores: NAME_effects (table), NAME_shapes (vectors, one
    per effect) and the links NAME_issued (session -> command) and NAME_affected
    (command -> effect, weight = intensity). -> {store: entries}"""
    if not name.isidentifier() or not name.isascii():
        raise BackendError("A collection name holds only letters, digits and _, and starts with a letter")
    table, vecs = f"{name}_effects", f"{name}_shapes"
    issued, affected = f"{name}_issued", f"{name}_affected"
    taken = {s.name for s in backend.list_stores()} & {table, vecs, issued, affected}
    if taken:
        raise BackendError(f"{', '.join(sorted(taken))} exists already. Choose another name")
    if not col.effects:
        raise BackendError("There are no effects to save")
    rc, rs = col.recipe["commands"], col.recipe["sessions"]
    made = []
    try:
        backend.create_table(table, [
            ("id", "INTEGER", True, True), ("title", "TEXT", True, False), ("command_ts", "REAL", True, False),
            ("command", "TEXT", True, False), ("metric", "TEXT", True, False), ("target", "TEXT", True, False),
            ("baseline", "REAL", True, False), ("change", "REAL", True, False), ("strength", "REAL", True, False),
            ("background", "REAL", True, False), ("intensity", "REAL", True, False),
            ("lasted_s", "REAL", True, False), ("settled_s", "REAL", False, False),
            ("remaining", "REAL", False, False), ("cut_short", "BOOL", True, False)])
        made.append(table)
        ids = backend.table_insert_many(table, [
            dict(id=i, title=e.label, command_ts=e.command.ts, command=e.command.text, metric=e.metric,
                 target=e.where, baseline=e.baseline, change=e.change, strength=e.strength,
                 background=e.background, intensity=e.intensity, lasted_s=e.lasted_s, settled_s=e.settled_s,
                 remaining=e.remaining, cut_short=e.cut_short)
            for i, e in enumerate(col.effects, 1)])
        backend.create_collection(vecs, SHAPE_BEFORE + SHAPE_AFTER)
        made.append(vecs)
        backend.vector_insert_many(vecs, [e.shape for e in col.effects], table, ids)
        backend.link_add_many(affected, [(rc["store"], e.command.id, table, i, e.intensity)
                                         for e, i in zip(col.effects, ids)])
        pairs = [(rs["store"], col.sessions[c.session][0], rc["store"], c.id, 1.0)
                 for c in col.commands if c.session in col.sessions]
        if pairs:
            backend.link_add_many(issued, pairs)
    except Exception:
        for store in reversed(made):        # only the stores this call created
            backend.drop_store(store)
        raise
    return {table: len(ids), vecs: len(ids), affected: len(ids), issued: len(pairs)}
