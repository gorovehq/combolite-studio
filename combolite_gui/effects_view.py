"""Command Effects page: draws an effect recipe as a swarm of effects and a
before-and-after timeline. The measuring is in effects.py."""
from __future__ import annotations

import copy
import json
import math

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

from . import effects
from .backend import BackendError, Result
from .dialogs import form
from .graphs import GraphPanel, score_rgb
from .views import ResultGrid, V, icon_button, spacer, tabbed, toolbar

MAX_DOTS = 1500
SPANS = [("5 min", 300), ("15 min", 900), ("30 min", 1800), ("1 h", 3600), ("2 h", 7200), ("6 h", 21600), ("1 day", 86400)]
PERIODS = [("10 s", 10), ("30 s", 30), ("1 min", 60), ("5 min", 300), ("15 min", 900), ("1 h", 3600)]


def span_text(s):
    """Seconds as a short text: 90 -> 1.5 min."""
    for unit, div in (("d", 86400), ("h", 3600), ("min", 60)):
        if abs(s) >= div:
            return f"{s / div:.3g} {unit}"
    return f"{s:.3g} s"


def number(v):
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.3g}"


GOLDEN = math.pi * (3 - math.sqrt(5))


def spiral(i, gap):
    """The i-th place of an even spread of dots around the centre."""
    return gap * math.sqrt(i) * math.cos(i * GOLDEN), gap * math.sqrt(i) * math.sin(i * GOLDEN)


# ---------------------------------------------------------------- timeline
class TimelineChart(Gtk.DrawingArea):
    """One dot per period, on both sides of the command."""

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True, css_classes=["chart"])
        self.set_size_request(-1, 150)
        self.t = self.effect = None
        self.color_by, self.fade, self.span = "strength", 0.1, (0, 1)
        self.at = None
        self.set_draw_func(self._draw)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda _c, x, _y: self._hover(x))
        motion.connect("leave", lambda *_: self._hover(None))
        self.add_controller(motion)

    def show(self, t, effect, before, after, color_by, fade):
        self.t, self.effect, self.span = t, effect, (-before, after)
        self.color_by, self.fade = color_by, fade
        self.queue_draw()

    def _hover(self, x):
        self.at = x
        self.queue_draw()

    def _draw(self, _a, cr, w, h):
        fg = self.get_color()
        ink = (fg.red, fg.green, fg.blue)
        dark = sum(ink) / 3 > 0.5
        back = (0.13, 0.13, 0.15) if dark else (0.98, 0.98, 0.98)
        cr.select_font_face("sans-serif")
        cr.set_font_size(11)

        def text(s, x, y, alpha=0.65, align=0.0, plate=False):
            adv = cr.text_extents(s).x_advance
            x = min(max(2, x - align * adv), w - adv - 2)
            if plate:
                cr.set_source_rgba(*back, 0.88)
                cr.rectangle(x - 3, y - 11, adv + 6, 15)
                cr.fill()
            cr.set_source_rgba(*ink, alpha)
            cr.move_to(x, y)
            cr.show_text(s)

        if not self.t or not self.t.points:
            msg = "Select an effect to see its timeline" if not self.t else "No data in this time range"
            text(msg, w / 2, h / 2, 0.5, 0.5)
            return
        t = self.t
        left, right, top, bottom = 58, 104, 22, 24
        vals = [v for _, v in t.points]
        band = effects.NORMAL * t.noise
        lo = min(vals + [t.baseline - band])
        hi = max(vals + [t.baseline + band])
        if min(vals) >= 0:
            lo = 0.0                        # counts and rates: show how near nothing they are
        pad = (hi - lo or 1.0) * 0.06
        hi, lo = hi + pad, lo - (0 if lo == 0 else pad)
        x0, x1 = self.span
        X = lambda o: left + (o - x0) / (x1 - x0) * (w - left - right)
        Y = lambda v: h - bottom - (v - lo) / (hi - lo) * (h - top - bottom)

        step = _nice((hi - lo) / 4)
        v = math.ceil(lo / step) * step
        cr.set_line_width(1)
        while v <= hi:
            cr.set_source_rgba(*ink, 0.08)
            cr.move_to(left, Y(v))
            cr.line_to(w - right, Y(v))
            cr.stroke()
            text(number(v), left - 8, Y(v) + 4, 0.55, 1.0)
            v += step
        step = next((s for s in (10, 30, 60, 300, 600, 900, 1800, 3600, 7200, 21600, 43200, 86400) if (x1 - x0) / s <= 9),
                    (x1 - x0) / 8)
        o = math.ceil(x0 / step) * step
        while o <= x1:
            if o != 0:
                text(("+" if o > 0 else "-") + span_text(abs(o)), X(o), h - 6, 0.55, 0.5)
            o += step

        # normal range and the median before the command
        cr.set_source_rgba(*ink, 0.07)
        y_hi, y_lo = max(top, Y(t.baseline + band)), min(h - bottom, Y(t.baseline - band))
        cr.rectangle(left, y_hi, w - left - right, max(1, y_lo - y_hi))
        cr.fill()
        cr.set_source_rgba(*ink, 0.55)
        cr.set_line_width(1.5)
        cr.set_dash([6, 4])
        cr.move_to(left, Y(t.baseline))
        cr.line_to(w - right, Y(t.baseline))
        cr.stroke()
        cr.set_dash([])
        text(f"before {number(t.baseline)}", w - right + 6, Y(t.baseline) + 4, 0.8)

        # the command, and other commands on the same target
        for o, _ in t.marks:
            cr.set_source_rgba(*ink, 0.3)
            cr.set_line_width(1)
            cr.set_dash([2, 3])
            cr.move_to(X(o), top)
            cr.line_to(X(o), h - bottom)
            cr.stroke()
        cr.set_dash([])
        cr.set_source_rgba(*ink, 0.9)
        cr.set_line_width(1.5)
        cr.move_to(X(0), top - 4)
        cr.line_to(X(0), h - bottom + 4)
        cr.stroke()
        name = self.effect.command.text
        text(name, X(0) + 5, 12, 0.95)
        busy = [(X(0), X(0) + 10 + cr.text_extents(name).x_advance)]
        for o, name in t.marks:
            a, b = X(o), X(o) + 8 + cr.text_extents(name).x_advance
            if b < w - 2 and all(b < p or q < a for p, q in busy):
                text(name, a + 3, 12, 0.6)
                busy.append((a, b))

        def score(o, v):
            return self.effect.score(v, t.noise, t.baseline) if o > 0 else 0.0

        for o, v in sorted(t.points, key=lambda p: abs(score(*p))):
            s = score(o, v)
            cr.set_source_rgb(*back)
            cr.arc(X(o), Y(v), 5.5, 0, 2 * math.pi)
            cr.fill()
            # Fainter than this and the ordinary periods could not be read
            cr.set_source_rgba(*(score_rgb(s, dark, self.color_by) if s else ink), max(0.35, self.fade, abs(s)))
            cr.arc(X(o), Y(v), 4, 0, 2 * math.pi)
            cr.fill()

        if self.at is not None and left <= self.at <= w - right:
            o, v = min(t.points, key=lambda p: abs(X(p[0]) - self.at))
            cr.set_source_rgba(*ink, 0.35)
            cr.set_line_width(1)
            cr.move_to(X(o), top)
            cr.line_to(X(o), h - bottom)
            cr.stroke()
            cr.set_source_rgba(*ink, 0.9)
            cr.arc(X(o), Y(v), 6, 0, 2 * math.pi)
            cr.stroke()
            when = f"{span_text(abs(o))} {'after' if o > 0 else 'before'}"
            text(f"{number(v)} · {when}", X(o), max(top + 12, Y(v) - 12), 1.0, 0.5, plate=True)


def _nice(x):
    p = 10 ** math.floor(math.log10(x)) if x > 0 else 1
    return next(m * p for m in (1, 2, 5, 10) if m * p >= x * 0.999)


# ---------------------------------------------------------------- page
class EffectsView(Gtk.Box):
    COLUMNS = ["effect", "strength", "intensity", "before", "change", "lasted", "settled after", "left after undo",
               "elsewhere", "cut short"]

    def __init__(self, toast, stores_changed):
        super().__init__(orientation=V)
        self.toast, self.stores_changed = toast, stores_changed
        self.backend = self.col = self.recipe = self.doc_id = self.effect = None
        self.recipes, self.keep_result, self._busy = [], False, False

        self.stack = Gtk.Stack(vexpand=True)
        self.panel = GraphPanel(on_select=self._on_node, draggable=False)
        self.panel.use_scores("one dot = one period after a command · each cluster is one effect, the strongest in the middle")
        self.panel.describe = self._describe
        self.panel.set_caption("Nearer = stronger effect · drag to orbit")
        self.panel.caption.set_margin_top(42)       # below the summary, which is long
        self.grid = ResultGrid()
        self.grid.view.connect("activate", lambda _v, i: self._show_effect(self.col.effects[self.grid.model.get_item(i).row_id]))
        self.editor = Gtk.TextView(monospace=True, top_margin=12, left_margin=12, right_margin=12, bottom_margin=12,
                                   css_classes=["code-view"])
        self.error = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["console-msg", "error"])
        edit = Gtk.Box(orientation=V)
        edit.append(self.error)
        edit.append(Gtk.ScrolledWindow(vexpand=True, child=self.editor))
        apply = Gtk.Button(label="Apply", css_classes=["suggested-action"], tooltip_text="Measure and draw with this recipe")
        apply.connect("clicked", lambda *_: self._apply())
        edit.append(toolbar(Gtk.Label(label="The recipe says what to compare and how to draw it", css_classes=["dim-label"]),
                            spacer(), apply))
        switcher = tabbed(self.stack, (self.panel, "swarm", "Swarm"), (self.grid, "table", "Effects"),
                          (edit, "recipe", "Recipe"))

        self.pick = Gtk.DropDown(tooltip_text="Recipe")
        self.pick.connect("notify::selected", lambda *_: None if self._busy else self._use(self.pick.get_selected()))
        self.info = Gtk.Label(css_classes=["mono", "dim-label"], ellipsize=Pango.EllipsizeMode.END)
        self.append(toolbar(switcher, self.pick, spacer(), self.info,
                            icon_button("document-save-symbolic", "Save the recipe in the database", self._save),
                            icon_button("folder-new-symbolic", "Save the effects as a table, vectors and links", self._collect)))

        self.chart = TimelineChart()
        self.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, css_classes=["timeline-title"])
        self.before = self._choice(SPANS, "Time shown before the command", "before_s")
        self.after = self._choice(SPANS, "Time shown after the command", "after_s")
        self.period = self._choice(PERIODS, "Length of a period: one dot each", "period_s")
        self.agg = self._choice([(a, a) for a in effects.AGGREGATES], "How the values of a period become one", "aggregate")
        self.controls = {"before_s": self.before, "after_s": self.after, "period_s": self.period, "aggregate": self.agg}
        bar = Gtk.Box(spacing=6, css_classes=["view-toolbar"])
        for w in (self.title, Gtk.Label(label="before", css_classes=["dim-label"]), self.before,
                  Gtk.Label(label="after", css_classes=["dim-label"]), self.after,
                  Gtk.Label(label="per", css_classes=["dim-label"]), self.period, self.agg):
            bar.append(w)
        low = Gtk.Box(orientation=V, css_classes=["timeline-pane"])
        low.append(bar)
        low.append(self.chart)
        self.paned = Gtk.Paned(orientation=V, vexpand=True, start_child=self.stack, end_child=low, position=430,
                               shrink_start_child=False, shrink_end_child=False, css_classes=["console-paned"])
        self.append(self.paned)

    def _choice(self, options, tip, key):
        d = Gtk.DropDown.new_from_strings([o[0] for o in options])
        d.set_tooltip_text(tip)
        d.options = list(options)
        d.connect("notify::selected", lambda *_: self._changed(key, d))
        return d

    def _set_choice(self, d, value):
        """Selects value, adding it to the list when the recipe holds another."""
        if value not in [v for _, v in d.options]:
            d.options.append((span_text(value) if isinstance(value, (int, float)) else str(value), value))
            d.get_model().append(d.options[-1][0])
        d.set_selected([v for _, v in d.options].index(value))

    def _fail(self, e):
        self.toast(str(e))

    # ---- recipes
    def load(self, backend):
        if self.keep_result:
            return
        self.backend = backend
        try:
            self.recipes = effects.load_recipes(backend)
        except (BackendError, NotImplementedError) as e:
            self.recipes = []
            self._fail(e)
        self._busy = True
        self.pick.set_model(Gtk.StringList.new([str(r.get("title", d)) for d, r in self.recipes] + ["New recipe"]))
        ids = [d for d, _ in self.recipes]
        at = ids.index(self.doc_id) if self.doc_id in ids else 0
        self.pick.set_selected(at)
        self._busy = False
        self._use(at)

    def _use(self, i):
        if i < len(self.recipes):
            self.doc_id, recipe = self.recipes[i]
            self._run(recipe)
            if self.stack.get_visible_child_name() == "recipe" and self.col:
                self.stack.set_visible_child_name("swarm")
        else:
            self.doc_id = None
            self.recipe = copy.deepcopy(effects.DEFAULTS)
            self._clear()
            self._write_editor(self.recipe)
            self.info.set_text("name the tables to compare, then Apply")
            self.stack.set_visible_child_name("recipe")

    def _clear(self):
        self.col = self.effect = None
        self.panel.canvas.set_graph([], [])
        self.panel.info.set_text("")
        self.grid.set_result(Result(self.COLUMNS, [], 0, 0.0))
        self._show_effect(None)

    def _write_editor(self, recipe):
        self.editor.get_buffer().set_text(json.dumps(recipe, indent=2, ensure_ascii=False))
        self.error.set_visible(False)

    def _read_editor(self):
        b = self.editor.get_buffer()
        try:
            return effects.make_recipe(json.loads(b.get_text(b.get_start_iter(), b.get_end_iter(), False)))
        except json.JSONDecodeError as e:
            raise effects.RecipeError(f"Not valid JSON: {e.msg} (line {e.lineno})") from None

    def _apply(self):
        try:
            recipe = self._read_editor()
        except BackendError as e:
            self._show_error(e)
            return False
        if self._run(recipe):
            self.stack.set_visible_child_name("swarm")
            return True
        return False

    def _show_error(self, e):
        self.error.set_text(str(e))
        self.error.set_visible(True)

    def _run(self, recipe):
        try:
            col = effects.compute(self.backend, recipe)
        except (BackendError, NotImplementedError) as e:
            self._clear()
            self._write_editor(recipe)
            self._show_error(e)
            self.stack.set_visible_child_name("recipe")
            return False
        self.col, self.recipe = col, col.recipe
        self._write_editor(self.recipe)
        self._busy = True
        for key, d in self.controls.items():
            self._set_choice(d, self.recipe["timeline"][key])
        self._busy = False
        self._fill()
        return True

    def _save(self):
        if not self.backend:
            return
        try:
            recipe = self._read_editor()
            self.doc_id = effects.save_recipe(self.backend, recipe, self.doc_id)
        except (BackendError, NotImplementedError) as e:
            self._fail(e)
            return
        self.toast(f"Saved recipe “{recipe['title']}”")
        self.stores_changed()
        self.load(self.backend)

    def _collect(self):
        if not self.col:
            self.toast("There are no effects to save")
            return

        def go(v):
            try:
                made = effects.save_collection(self.backend, self.col, v["name"].strip())
            except (BackendError, NotImplementedError) as e:
                self._fail(e)
                return
            self.toast("Created " + ", ".join(f"{k} ({n})" for k, n in made.items()))
            self.stores_changed()

        form(self.get_root(), "Save effects as a collection", [("name", "Name", "changes")], "Create", go,
             "Creates a table of effects, a vector per effect, and links from sessions to commands to effects.")

    # ---- results
    def _fill(self):
        col, rows = self.col, []
        for e in col.effects:
            rows.append((e.label, round(e.strength, 1), round(e.intensity, 2), number(e.baseline), f"{e.change:+.4g}",
                         span_text(e.lasted_s),
                         "not settled" if e.settled_s is None else span_text(e.settled_s) if e.settled_s else "at once",
                         "" if e.remaining is None else f"{e.remaining:.0%}", round(e.background, 1), e.cut_short))
        self.grid.set_result(Result(self.COLUMNS, rows, len(rows), 0.0, row_ids=list(range(len(rows)))))
        strong = sum(e.intensity > 0 for e in col.effects)
        self.summary = f"{len(col.commands)} commands · {strong} of {len(col.effects)} effects above normal"
        if col.skipped:
            self.summary += f" · {col.skipped} with too little data"
        self.info.set_text("")
        self._draw_swarm()
        self._show_effect(col.effects[0] if col.effects else None)

    def _draw_swarm(self):
        """A cluster of dots per effect: itself in the middle and its periods around
        it, the first ones nearest. Clusters go from the strongest effect outward."""
        swarm, all_ = self.recipe["swarm"], self.col.effects
        self.dots, nodes, edges, weights, commands, shown = [], [], [], [], {}, []
        cloud = 7.0
        most = max((len(e.after) for e in all_), default=1)
        between = max(40.0, 1.7 * cloud * math.sqrt(most + 2))
        for e in all_:
            if len(nodes) + len(e.after) + 1 > MAX_DOTS:
                break
            x, y = spiral(len(shown), between)
            hub = len(nodes)
            shown.append(hub)
            nodes.append({"id": f"e{hub}", "label": e.label, "x": x, "y": y, "r": 3 + 5 * e.intensity,
                          "color": (0.5, 0.5, 0.5), "score": math.copysign(e.intensity, e.strength), "z": e.intensity})
            self.dots.append((e, None))
            for k, (o, v) in enumerate(e.after):
                dx, dy = spiral(k + 2, cloud)
                s = e.score(v)
                nodes.append({"id": f"p{hub}.{k}", "label": e.label, "x": x + dx, "y": y + dy, "r": 2.2 + 1.3 * abs(s),
                              "color": (0.5, 0.5, 0.5), "score": s, "z": abs(s)})
                self.dots.append((e, (o, v)))
            if swarm["show_commands"] and e.intensity > 0:
                commands.setdefault(id(e.command), (e, []))[1].append(hub)
        for i, (e, hubs) in enumerate(commands.values()):
            c, at = e.command, nodes[hubs[0]]
            out = cloud * math.sqrt(len(e.after) + 2) + 10
            turn = i * GOLDEN
            nodes.append({"id": f"c{c.id}", "label": f"{c.text} on {c.where}" if c.where else c.text,
                          "x": at["x"] + out * math.cos(turn), "y": at["y"] + out * math.sin(turn),
                          "r": 4, "color": (0.6, 0.6, 0.6), "z": e.intensity})
            self.dots.append(c)
            edges += [(len(nodes) - 1, h) for h in hubs]
            weights += [nodes[h]["z"] for h in hubs]
        canvas = self.panel.canvas
        canvas.set_graph(nodes, edges, directed=True, weights=weights)
        canvas.set_scores(swarm["color_by"], swarm["fade"], [h for h in shown[:swarm["pin"]] if nodes[h]["z"] > 0])
        self.panel.score_bar.queue_draw()
        self.panel.info.set_text(self.summary + (f" · strongest {len(shown)} drawn" if len(shown) < len(all_) else ""))

    def _describe(self, kind, idx):
        if kind == "edge":
            a, b = self.panel.canvas.edges[idx]
            return "followed by", [("command", self.dots[a].text), ("effect", self.dots[b][0].label)]
        d = self.dots[idx]
        if isinstance(d, effects.Command):
            who = self.col.sessions.get(d.session, (None, None))[1]
            return d.text, [("on", d.where or "everything")] + ([("session", f"{who} ({d.session})")] if who else [])
        e, period = d
        if period is None:
            return e.label, self._facts(e)
        return e.label, [("this period", f"{number(period[1])}, {span_text(period[0])} after"),
                         ("before the command", number(e.baseline))]

    @staticmethod
    def _facts(e):
        facts = [("strength", f"{e.strength:+.1f}× normal variation"),
                 ("change", f"{number(e.baseline)} → {number(e.baseline + e.change)}"),
                 ("lasted", span_text(e.lasted_s)),
                 ("settled", "not within the window" if e.settled_s is None else f"after {span_text(e.settled_s)}" if e.settled_s else "at once")]
        if e.remaining is not None:
            facts.append(("left after undo", f"{e.remaining:.0%} of the change"))
        if abs(e.background) > effects.NORMAL:
            facts.append(("same moment elsewhere", f"{e.background:+.1f}×"))
        if e.cut_short:
            facts.append(("note", "another change came close"))
        return facts

    def _on_node(self, i):
        if i is None:
            return
        d = self.dots[i]
        if isinstance(d, effects.Command):
            best = next(e for e in self.col.effects if e.command is d)
            self.panel.set_hud(d.text, f"{d.where} · timeline shows its strongest effect", [])
            self._show_effect(best)
        else:
            self.panel.set_hud(d[0].label, " · ".join(f"{k}: {v}" for k, v in self._facts(d[0])), [])
            self._show_effect(d[0])

    # ---- timeline
    def _changed(self, key, d):
        if self._busy or not self.recipe:
            return
        try:
            new = copy.deepcopy(self.recipe)
            new["timeline"][key] = d.options[d.get_selected()][1]
            new = effects.make_recipe(new)
        except BackendError as e:
            self._fail(e)
            self._busy = True
            self._set_choice(d, self.recipe["timeline"][key])
            self._busy = False
            return
        self.recipe = new
        if self.col:
            self.col.recipe = new
        self._write_editor(new)
        self._show_effect(self.effect)

    def _show_effect(self, e):
        self.effect = e
        if e is None:
            self.title.set_text("")
            self.chart.show(None, None, 0, 1, "strength", 0.1)
            return
        t, s = self.recipe["timeline"], self.recipe["swarm"]
        self.title.set_text(f"{e.metric} on {e.where}: {t['aggregate']} per {span_text(t['period_s'])} around “{e.command.text}”")
        self.title.set_tooltip_text(" · ".join(f"{k}: {v}" for k, v in self._facts(e)))
        self.chart.show(effects.timeline(self.col, e), e, t["before_s"], t["after_s"], s["color_by"], s["fade"])
