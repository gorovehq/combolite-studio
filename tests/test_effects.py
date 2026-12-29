"""Effect recipes against the sample network, whose effects are known."""
import copy
import os
import tempfile
import unittest

from combolite_gui import effects, netsample
from combolite_gui.backend import BackendError, NativeBackend, Result


class Rows:
    """Just enough of a backend for effects.compute(): tables in memory."""

    def __init__(self, tables):
        self.tables = tables

    def table_schema(self, name):
        if name not in self.tables:
            raise BackendError(f"No store named '{name}'")
        return Result(["column"], [(c,) for c in self.tables[name][0]], 0, 0.0)

    def table_rows(self, name, offset, limit, filter_text=""):
        rows = self.tables[name]
        cols = list(rows[0])
        return Result(cols, [tuple(r[c] for c in cols) for r in rows], len(rows), 0.0, row_ids=[r["id"] for r in rows])


def network(command, metric, minutes=120, at=60, others=()):
    """One port, one command at minute at, metric(minute) as its value."""
    ports = [("p1", metric), *others]
    m = [dict(id=0, ts=60 * t, device="d", port=p, metric="m", value=float(f(t))) for t in range(minutes) for p, f in ports]
    return Rows({"commands": [dict(id=1, ts=60 * at, session_id=1, device="d", port="p1", command=command)],
                 "sessions": [dict(id=1, user="u")], "port_metrics": m})


def wobble(t):
    return (t * 7919 % 13 - 6) / 6


class TestRecipe(unittest.TestCase):
    def bad(self, part, key, value, text):
        r = copy.deepcopy(netsample.RECIPE)
        r[part][key] = value
        with self.assertRaisesRegex(effects.RecipeError, text):
            effects.make_recipe(r)

    def test_defaults_fill_gaps(self):
        r = effects.make_recipe({"commands": {"store": "c"}, "metrics": {"store": "m"}})
        self.assertEqual(r["effect"], effects.DEFAULTS["effect"])
        self.assertEqual(effects.DEFAULTS["commands"]["store"], "")

    def test_rejects(self):
        self.bad("effect", "perod_s", 5, "perod_s")
        self.bad("effect", "period_s", 0, "period_s")
        self.bad("effect", "period_s", 1800, "at least 5 periods")
        self.bad("timeline", "period_s", True, "period_s")
        self.bad("timeline", "after_s", 1e8, "5000 periods")
        self.bad("timeline", "aggregate", "median", "aggregate")
        self.bad("swarm", "color_by", "rainbow", "color_by")
        self.bad("swarm", "fade", 2, "fade")
        self.bad("commands", "store", "", "commands.store")
        self.bad("commands", "match", "port", "match")

    def test_unknown_column_is_named(self):
        r = copy.deepcopy(netsample.RECIPE)
        r["metrics"]["value"] = "val"
        with self.assertRaisesRegex(effects.RecipeError, "no column 'val'"):
            effects.compute(Rows(netsample.sample_rows()), r)


class TestScoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.col = effects.compute(Rows(netsample.sample_rows()), netsample.RECIPE)

    def find(self, text, metric):
        return next(e for e in self.col.effects if e.command.text == text and e.metric == metric)

    def test_finds_exactly_the_planted_effects(self):
        planted = {(d, p, c, m) for _, d, p, c, m, _ in netsample.PLANTED}
        for seed in (1, 2, 3, 4, 7):
            with self.subTest(seed=seed):
                col = effects.compute(Rows(netsample.sample_rows(seed)), netsample.RECIPE)
                found = {(*e.target, e.command.text, e.metric) for e in col.effects if e.intensity > 0}
                self.assertLessEqual(planted, found)
                # Chance alone may lift a few faint ones just over the line
                extra = [e.intensity for e in col.effects if e.intensity > 0
                         and (*e.target, e.command.text, e.metric) not in planted]
                self.assertLessEqual(len(extra), 2)
                self.assertLess(max(extra, default=0), 0.35)

    def test_shutdown_is_drawn_at_full_intensity(self):
        e = self.find("shutdown", "traffic_mbps")
        self.assertEqual(e.intensity, 1.0)
        self.assertLess(e.strength, 0)
        self.assertAlmostEqual(e.change, -e.baseline)
        self.assertEqual(e.lasted_s, 25 * 60)       # until the port was opened again
        self.assertTrue(e.cut_short)
        self.assertTrue(all(e.score(v) == -1.0 for _, v in e.after))

    def test_what_is_left_after_an_undo(self):
        self.assertAlmostEqual(self.find("shutdown", "traffic_mbps").remaining, 0.3, delta=0.05)
        self.assertEqual(self.find("duplex half", "errors").remaining, 0.0)
        self.assertIsNone(self.find("service-policy input limit-60", "traffic_mbps").remaining)

    def test_a_change_seen_everywhere_is_not_the_commands(self):
        e = self.find("description surge test", "traffic_mbps")
        self.assertGreater(e.background, effects.NORMAL)
        self.assertEqual(e.intensity, 0.0)
        self.assertGreater(e.change, 0.4 * e.baseline)

    def test_same_recipe_same_result(self):
        again = effects.compute(Rows(netsample.sample_rows()), netsample.RECIPE)
        self.assertEqual([(e.label, e.strength) for e in again.effects], [(e.label, e.strength) for e in self.col.effects])

    def test_settling_time(self):
        def slow(t):        # jumps at the command, then falls back over 15 minutes
            return 100 + wobble(t) + (max(0, 90 - 6 * (t - 60)) if t >= 60 else 0)
        e = effects.compute(network("x", slow), netsample.RECIPE).effects[0]
        self.assertGreater(e.strength, 0)
        self.assertTrue(9 * 60 <= e.settled_s <= 15 * 60, e.settled_s)

    def test_too_little_data_is_skipped(self):
        col = effects.compute(network("x", lambda t: 1, at=2), netsample.RECIPE)
        self.assertEqual((col.effects, col.skipped), ([], 1))

    def test_flat_metric_does_not_divide_by_zero(self):
        e = effects.compute(network("x", lambda t: 0), netsample.RECIPE).effects[0]
        self.assertEqual((e.strength, e.intensity), (0.0, 0.0))

    def test_no_period_spans_the_command(self):
        pts = effects.buckets(([0, 50, 100, 110, 160], [1, 2, 3, 4, 5]), 100, 0, 200, 60, "sum")
        self.assertEqual(pts, [(-90, 1.0), (-30, 2.0), (30, 7.0), (90, 5.0)])

    def test_timeline(self):
        e = self.find("duplex half", "errors")
        t = effects.timeline(self.col, e, {"period_s": 300, "aggregate": "sum", "before_s": 1800, "after_s": 1800})
        self.assertEqual(len(t.points), 12)
        rows = [r for r in netsample.sample_rows()["port_metrics"]
                if (r["device"], r["port"], r["metric"]) == ("edge-sw1", "Gi0/3", "errors")]
        first = sum(r["value"] for r in rows if 0 <= r["ts"] - e.command.ts < 300)
        self.assertEqual(next(v for o, v in t.points if o > 0), first)
        undo = effects.timeline(self.col, e, {"after_s": 3660}).marks
        self.assertIn((3600, "no duplex half"), undo)


class TestStored(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.b = NativeBackend()
        self.b.create(os.path.join(self.dir.name, "net.cdbarch"))
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(self.b.close)

    def test_sample_recipe_and_collection(self):
        b = self.b
        doc = netsample.build(b)
        (doc_id, recipe), = effects.load_recipes(b)
        self.assertEqual((doc_id, recipe), (doc, effects.make_recipe(netsample.RECIPE)))
        recipe["title"] = "Mine"
        self.assertEqual(effects.save_recipe(b, recipe, doc_id), doc_id)
        self.assertEqual(effects.load_recipes(b)[0][1]["title"], "Mine")

        col = effects.compute(b, recipe)
        same = effects.compute(Rows(netsample.sample_rows()), recipe)
        self.assertEqual([(e.label, e.strength) for e in col.effects], [(e.label, e.strength) for e in same.effects])
        made = effects.save_collection(b, col, "net")
        counts = {s.name: s.count for s in b.list_stores()}
        self.assertEqual({k: counts[k] for k in made}, made)
        self.assertEqual(made["net_issued"], len(col.commands))
        top = b.execute('scan("net_effects") | sort(intensity desc) | limit(5)')
        self.assertEqual({r[top.columns.index("intensity")] > 0 for r in top.rows}, {True})
        with self.assertRaisesRegex(BackendError, "exists already"):
            effects.save_collection(b, col, "net")
        with self.assertRaisesRegex(BackendError, "collection name"):
            effects.save_collection(b, col, "a b")

    def test_failed_save_leaves_nothing(self):
        b = self.b
        netsample.build(b)
        col = effects.compute(b, netsample.RECIPE)
        before = {s.name for s in b.list_stores()}
        b.vector_insert_many = lambda *_: (_ for _ in ()).throw(BackendError("no room"))
        with self.assertRaisesRegex(BackendError, "no room"):
            effects.save_collection(b, col, "net")
        self.assertEqual({s.name for s in b.list_stores()}, before)

    def test_insert_many_undoes_a_failed_batch(self):
        b = self.b
        b.create_table("t", [("id", "INTEGER", True, True), ("v", "REAL", False, False)])
        self.assertEqual(len(b.table_insert_many("t", [dict(id=i, v=i / 2) for i in range(2500)])), 2500)
        with self.assertRaises(BackendError):
            b.table_insert_many("t", [dict(id=9000, v=1), dict(id=5, v=1)])     # 5 is taken
        self.assertEqual(b.table_rows("t", 0, 1).total, 2500)
        b.table_insert("t", dict(id=9000, v=1.0))
        self.assertEqual(b.table_rows("t", 0, 1).total, 2501)


if __name__ == "__main__":
    unittest.main()
