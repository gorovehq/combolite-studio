import os
import shutil
import time
import unittest
from pathlib import Path
from combolite_gui.backend import NativeBackend, Model, Procedure, BackendError


class TestNativeBackend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_dir = "/tmp/combolite_studio_test"
        cls.db_path = f"{cls.db_dir}/test_studio.cdbarch"
        os.makedirs(cls.db_dir, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    @classmethod
    def _cleanup(cls):
        base = "/tmp/combolite_studio_test/test_studio"
        for p in [f"{base}.cdbarch", f"{base}.cdbwork"]:
            if os.path.exists(p):
                if os.path.isdir(p):
                    shutil.rmtree(p)
                else:
                    os.remove(p)

    def setUp(self):
        self._cleanup()
        self.backend = NativeBackend()

    def tearDown(self):
        if hasattr(self, "backend") and self.backend and self.backend.is_open:
            self.backend.close()
        self._cleanup()

    def test_01_lifecycle(self):
        self.backend.create(self.db_path)
        self.assertTrue(self.backend.is_open)
        info = self.backend.file_info()
        self.assertIn("Path", info)
        self.assertEqual(info["Path"], self.db_path)
        self.backend.close()
        self.assertFalse(self.backend.is_open)

        # Reopen
        self.backend.open(self.db_path)
        self.assertTrue(self.backend.is_open)
        self.backend.close()

    def test_02_tables(self):
        self.backend.create(self.db_path)

        # Create table via DDL execution
        res = self.backend.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT);")
        self.assertEqual(res.columns, ["result"])

        stores = self.backend.list_stores()
        tbl_store = next((s for s in stores if s.name == "users"), None)
        self.assertIsNotNone(tbl_store)
        self.assertEqual(tbl_store.model, Model.TABLE)

        # Insert rows
        pk1 = self.backend.table_insert("users", {"id": 1, "name": "Alice", "age": 30})
        self.assertEqual(pk1, 1)
        pk2 = self.backend.table_insert("users", {"id": 2, "name": "Bob", "age": 25})
        self.assertEqual(pk2, 2)

        # Schema
        schema = self.backend.table_schema("users")
        col_names = [r[0] for r in schema.rows]
        self.assertIn("id", col_names)
        self.assertIn("name", col_names)
        self.assertIn("age", col_names)

        # Rows
        rows_res = self.backend.table_rows("users", 0, 10)
        self.assertEqual(rows_res.total, 2)
        self.assertEqual(len(rows_res.rows), 2)

        # Filter
        filtered = self.backend.table_rows("users", 0, 10, filter_text="Alice")
        self.assertEqual(filtered.total, 1)

        # Update
        self.backend.table_update("users", pk1, "age", 31)
        rows_res2 = self.backend.table_rows("users", 0, 10)
        alice_row = next(r for r in rows_res2.rows if r[0] == 1)
        age_idx = rows_res2.columns.index("age")
        self.assertEqual(alice_row[age_idx], 31)

        # Delete
        del_count = self.backend.table_delete("users", [pk2])
        self.assertEqual(del_count, 1)
        rows_res3 = self.backend.table_rows("users", 0, 10)
        self.assertEqual(rows_res3.total, 1)

    def test_03_documents(self):
        self.backend.create(self.db_path)

        # Create document pool
        self.backend.execute("CREATE POOL articles;")
        doc_id = self.backend.doc_create("articles", {"title": "First Article", "content": "Hello World"})
        self.assertTrue(doc_id.startswith("doc-"))

        # doc_get
        doc = self.backend.doc_get("articles", doc_id)
        self.assertEqual(doc["title"], "First Article")
        self.assertEqual(doc["content"], "Hello World")
        self.assertEqual(doc["_rev"], 1)

        # doc_put (update rev)
        new_rev = self.backend.doc_put("articles", doc_id, {"title": "Updated Article", "content": "Hello Universe"})
        self.assertEqual(new_rev, 2)
        doc_v2 = self.backend.doc_get("articles", doc_id, rev=2)
        self.assertEqual(doc_v2["title"], "Updated Article")
        self.assertEqual(doc_v2["content"], "Hello Universe")

        # doc_revisions
        revs = self.backend.doc_revisions("articles", doc_id)
        self.assertEqual(revs, [1, 2])

        # doc_list
        hits = self.backend.doc_list("articles", limit=10)
        self.assertTrue(len(hits) >= 1)
        self.assertEqual(hits[0].id, doc_id)

        # doc_delete
        self.backend.doc_delete("articles", doc_id)
        with self.assertRaises(BackendError):
            self.backend.doc_get("articles", doc_id)

    def test_04_vectors(self):
        self.backend.create(self.db_path)

        # Create collection
        self.backend.execute("CREATE COLLECTION embeddings DIMS 4;")
        self.backend.vector_put("embeddings", "vec-00001", [1.0, 0.0, 0.0, 0.0])
        self.backend.vector_put("embeddings", "vec-00002", [0.0, 1.0, 0.0, 0.0])

        # vector_get
        v1 = self.backend.vector_get("embeddings", "vec-00001")
        self.assertEqual(len(v1), 4)
        self.assertAlmostEqual(v1[0], 1.0)

        # vector_search
        search_res = self.backend.vector_search("embeddings", "[1.0, 0.0, 0.0, 0.0]", 2)
        self.assertEqual(len(search_res), 2)
        self.assertEqual(search_res[0][0], "vec-00001")
        self.assertAlmostEqual(search_res[0][1], 0.0, places=3)

        # vector_graph
        graph = self.backend.vector_graph("embeddings")
        self.assertIn("vec-00001", graph.ids)
        self.assertIn("vec-00002", graph.ids)
        self.assertEqual(len(graph.vectors), 2)

        # vector_delete
        self.backend.vector_delete("embeddings", "vec-00002")
        with self.assertRaises(BackendError):
            self.backend.vector_get("embeddings", "vec-00002")

    def test_05_links(self):
        self.backend.create(self.db_path)

        self.backend.execute("CREATE TABLE authors (id INT PRIMARY KEY, name TEXT);")
        self.backend.execute("CREATE TABLE books (id INT PRIMARY KEY, title TEXT);")
        a_pk = self.backend.table_insert("authors", {"id": 1, "name": "Author A"})
        b_pk = self.backend.table_insert("books", {"id": 1, "title": "Book 101"})

        self.backend.execute("CREATE LINK written_by CARDINALITY n:1;")
        self.backend.link_add("written_by", f"books-{b_pk}", f"authors-{a_pk}", weight=1.0)

        edges = self.backend.link_edges("written_by")
        self.assertEqual(edges.total, 1)
        self.assertEqual(edges.rows[0][0], f"books-{b_pk}")
        self.assertEqual(edges.rows[0][1], f"authors-{a_pk}")

        del_cnt = self.backend.link_delete("written_by", [(f"books-{b_pk}", f"authors-{a_pk}")])
        self.assertEqual(del_cnt, 1)
        edges2 = self.backend.link_edges("written_by")
        self.assertEqual(edges2.total, 0)

    def test_06_timeseries(self):
        self.backend.create(self.db_path)

        self.backend.execute("CREATE TIMESERIES metrics;")
        now = time.time()
        self.backend.ts_append("metrics", now, 42.5)

        pts = self.backend.ts_points("metrics", 3600)
        self.assertTrue(len(pts) >= 1)
        self.assertAlmostEqual(pts[-1][1], 42.5, places=1)

    def test_07_procedures_and_queries(self):
        self.backend.create(self.db_path)

        self.backend.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT);")
        self.backend.table_insert("users", {"id": 1, "name": "Alice", "age": 30})
        self.backend.table_insert("users", {"id": 2, "name": "Bob", "age": 25})

        initial_count = len(self.backend.proc_list())
        p = Procedure("get_users", ["$a"], "FROM users LIMIT 5", "Retrieve users")
        self.backend.proc_save(p)
        procs = self.backend.proc_list()
        self.assertEqual(len(procs), initial_count + 1)
        self.assertIn("get_users", [pr.name for pr in procs])

        # Call procedure
        call_res = self.backend.execute("CALL get_users")
        self.assertEqual(call_res.total, 2)

        # Direct query with Scan
        q_res = self.backend.execute("SELECT * FROM Scan(\"users\") LIMIT 10;")
        self.assertEqual(q_res.total, 2)

        # Direct query with rewritten from
        q_res2 = self.backend.execute("FROM users LIMIT 10")
        self.assertEqual(q_res2.total, 2)

        self.backend.proc_delete("get_users")
        self.assertEqual(len(self.backend.proc_list()), initial_count)

    def test_08_explain_plan(self):
        self.backend.create(self.db_path)
        self.backend.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT);")

        # Explain DDL
        plan_ddl = self.backend.explain("CREATE POOL my_docs;")
        self.assertEqual(plan_ddl.columns, ["step", "operator", "target", "details"])
        self.assertTrue(len(plan_ddl.rows) >= 1)

        # Explain Query
        plan_q = self.backend.explain("SELECT * FROM Scan(\"users\") LIMIT 10;")
        self.assertEqual(plan_q.columns, ["step", "operator", "target", "details"])
        self.assertTrue(len(plan_q.rows) >= 1)
        ops = [r[1] for r in plan_q.rows]
        self.assertIn("SCAN", ops)
        self.assertIn("LIMIT", ops)

    def test_09_open_large_demo_database(self):
        # GutenFree Diet as reorganized: catalog and library, named passages,
        # links between the entities themselves
        demo_path = Path(__file__).resolve().parents[3] / "db-combolite" / "demo" / "gutenfree" / "data" / "gutenfree-v2.cdbarch"
        if not demo_path.exists():
            self.skipTest("gutenfree-v2.cdbarch demo database not found")

        self.backend.open(str(demo_path))
        store_map = {s.name: s for s in self.backend.list_stores()}
        for name in ("catalog", "library", "passages", "passage_vec", "passage_bits", "book_vec", "metrics"):
            self.assertIn(name, store_map)
        self.assertEqual(store_map["catalog"].count, 79875)
        self.assertEqual(store_map["library"].count, 121)
        self.assertEqual(store_map["passages"].count, 16033)
        self.assertEqual(store_map["passage_vec"].count, 16033)
        self.assertEqual(store_map["book_vec"].count, 121)

        # The library says what is stored, in words and keys
        lib = self.backend.execute("call ingestion_records")
        self.assertEqual(len(lib.rows), 121)
        for col in ("ebook", "title", "passages", "first_passage", "last_passage", "ingested", "embedded"):
            self.assertIn(col, lib.columns)
        row = dict(zip(lib.columns, lib.rows[0]))
        self.assertRegex(row["first_passage"], r"^\d+/0000$")

        # A passage is named and says what it contains
        docs = self.backend.doc_list("passages", limit=1)
        doc = self.backend.doc_get("passages", docs[0].id)
        for field in ("passage", "ebook", "title", "seq", "hint", "words", "text"):
            self.assertIn(field, doc)
        self.assertRegex(docs[0].title, r"^\d+/\d{4} · .+ \(.+\)$")  # "<passage> · <hint> (<title>)"

        # Links and vectors point at entities a person recognizes
        edges = self.backend.link_edges("has_passage", 5)
        self.assertEqual(edges.columns[-2:], ["source_label", "target_label"])
        self.assertTrue(edges.rows[0][4].startswith("library "))
        self.assertEqual(self.backend.vector_source_label("passage_vec", "vec-00001"),
                         self.backend.doc_list("passages", limit=1)[0].title)

        # A whole book is one table row (host profile: rows as large as doc_max)
        self.assertEqual(store_map["book_text"].count, 121)
        res = self.backend.execute("select title, body from book_text where ebook = 5776")
        self.assertEqual(res.columns, ["title", "body"])
        self.assertEqual(len(res.rows), 1)
        self.assertGreater(len(res.rows[0][1]), 500000)

        # ... and so is every passage of one, in order, past the old 256-row sort limit
        res = self.backend.execute("select passage from passages where ebook = 68881 order by seq")
        self.assertGreater(len(res.rows), 256)
        self.assertEqual([r[0] for r in res.rows], sorted(r[0] for r in res.rows))

    def test_10_ingestion_records_need_a_library(self):
        self.backend.create(self.db_path)
        with self.assertRaises(BackendError):
            self.backend.execute("call ingestion_records")

    def test_11_console_queries_read_real_rows(self):
        self.backend.create(self.db_path)
        self.backend.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, years INT);")
        for pk, name, age in [(1, "Alice", 30), (2, "Bob", 25), (3, "Cara", 41)]:
            self.backend.table_insert("users", {"id": pk, "name": name, "years": age})

        # A filter returns the matching rows, by column name, in schema order
        res = self.backend.execute("from users where years > 28")
        self.assertEqual(res.columns, ["$id", "id", "name", "years"])
        self.assertEqual([r[2] for r in res.rows], ["Alice", "Cara"])

        # No match is no rows, not some other rows
        self.assertEqual(self.backend.execute("from users where years > 99").rows, [])

        # Projection and sort
        res = self.backend.execute("select name from users order by years desc")
        self.assertEqual(res.columns, ["name"])
        self.assertEqual([r[0] for r in res.rows], ["Cara", "Alice", "Bob"])

        # A query that does not compile is an error, not a procedure's result
        with self.assertRaises(BackendError) as ctx:
            self.backend.execute("select count(*) from users")
        self.assertIn("CMBQL error", str(ctx.exception))

    def test_12_compact_and_dedup(self):
        self.backend.create(self.db_path)
        moved, reclaimed = self.backend.compact()
        self.assertIsInstance(moved, int)
        self.assertIsInstance(reclaimed, int)

        swept = self.backend.dedup_sweep()
        self.assertIsInstance(swept, int)

        stats = self.backend.dedup_stats()
        self.assertIn("events", stats)
        self.assertIn("bytes_saved", stats)
        self.assertEqual(stats["events"], 0)
        self.assertEqual(stats["bytes_saved"], 0)

    def test_13_dedup_normalization_bindings(self):
        import ctypes
        self.backend.create(self.db_path)
        lib = self.backend.clib.lib

        # 1. Test cdb_dedup_normalize_text
        raw = b"   \tHello,    world!  \r\n\r\n\r\nNext   line.  \r\n"
        out_buf = ctypes.create_string_buffer(256)
        out_len = ctypes.c_size_t(0)
        rc = lib.cdb_dedup_normalize_text(raw, len(raw), out_buf, len(out_buf), ctypes.byref(out_len))
        self.assertEqual(rc, 0)
        norm_text = out_buf.raw[:out_len.value].decode("utf-8")
        self.assertEqual(norm_text, "Hello, world!\n\nNext line.")

        # 2. Test cdb_dedup_next_paragraph
        doc = b"Paragraph 1\r\n\r\nParagraph 2\n\nParagraph 3"
        cursor = ctypes.c_size_t(0)
        p_start = ctypes.c_size_t(0)
        p_len = ctypes.c_size_t(0)

        rc = lib.cdb_dedup_next_paragraph(doc, len(doc), ctypes.byref(cursor), ctypes.byref(p_start), ctypes.byref(p_len))
        self.assertEqual(rc, 0)
        self.assertEqual(doc[p_start.value : p_start.value + p_len.value], b"Paragraph 1")

        rc = lib.cdb_dedup_next_paragraph(doc, len(doc), ctypes.byref(cursor), ctypes.byref(p_start), ctypes.byref(p_len))
        self.assertEqual(rc, 0)
        self.assertEqual(doc[p_start.value : p_start.value + p_len.value], b"Paragraph 2")

        # 3. Test cdb_dedup_compute_hash_normalized
        scratch = ctypes.create_string_buffer(256)
        hash_out = (ctypes.c_uint8 * 32)()
        norm_len = ctypes.c_size_t(0)
        skipped = ctypes.c_int(0)

        # Tiny text < 64 bytes is skipped
        rc = lib.cdb_dedup_compute_hash_normalized(
            self.backend._db, 0, b"tiny", 4, scratch, len(scratch), 64,
            ctypes.byref(hash_out), ctypes.byref(norm_len), ctypes.byref(skipped)
        )
        self.assertEqual(rc, 0)
        self.assertEqual(skipped.value, 1)

        # Text >= 64 bytes is hashed
        long_text = b"This is a longer text chunk that exceeds sixty-four bytes in total length for dedup."
        rc = lib.cdb_dedup_compute_hash_normalized(
            self.backend._db, 0, long_text, len(long_text), scratch, len(scratch), 64,
            ctypes.byref(hash_out), ctypes.byref(norm_len), ctypes.byref(skipped)
        )
        self.assertEqual(rc, 0)
        self.assertEqual(skipped.value, 0)
        self.assertTrue(any(b != 0 for b in hash_out))

    def _names(self):
        return dict(r[:2] for r in self.backend.table_rows("people", 0, 50).rows)

    def _people(self):
        """Primary keys that are not the engine's entry IDs (1, 2, 3)."""
        self.backend.create(self.db_path)
        self.backend.execute("CREATE TABLE people (id INT PRIMARY KEY, name TEXT);")
        for pk, name in ((3, "alice"), (1, "bob"), (2, "carol")):
            self.backend.table_insert("people", {"id": pk, "name": name})
        res = self.backend.table_rows("people", 0, 50)
        self.assertEqual(len(res.row_ids), 3)
        return {r[0]: i for r, i in zip(res.rows, res.row_ids)}

    def test_14_row_edits_reach_the_selected_row(self):
        ids = self._people()
        self.backend.table_update("people", ids[1], "name", "BOB")
        self.assertEqual(self._names(), {3: "alice", 1: "BOB", 2: "carol"})
        self.assertEqual(self.backend.table_delete("people", [ids[3]]), 1)
        self.assertEqual(self._names(), {1: "BOB", 2: "carol"})

        # The IDs stay with their rows through a filter and paging.
        res = self.backend.table_rows("people", 0, 50, filter_text="carol")
        self.assertEqual((res.rows[0][0], res.row_ids), (2, [ids[2]]))
        res = self.backend.table_rows("people", 1, 1)
        self.assertEqual(res.row_ids, [ids[res.rows[0][0]]])

        # A row that is gone: an error, and the others in the call stay.
        with self.assertRaises(BackendError):
            self.backend.table_delete("people", [ids[2], ids[3]])
        self.assertEqual(self._names(), {1: "BOB", 2: "carol"})

    def test_15_refused_writes_are_errors(self):
        self._people()
        for stmt in ('INSERT INTO TABLE "people" (nope) VALUES (1);',
                     'INSERT INTO TABLE "people" (id, name) VALUES (1, "again");'):
            with self.assertRaises(BackendError, msg=stmt):
                self.backend.execute(stmt)
        self.assertEqual(self._names(), {3: "alice", 1: "bob", 2: "carol"})
        self.backend.execute('INSERT INTO TABLE "people" (id, name) VALUES (4, "dave");')
        self.assertEqual(self._names()[4], "dave")

    def test_16_long_statement_is_written_whole(self):
        self._people()
        name = "n" * 700
        self.backend.execute(f'INSERT INTO TABLE "people" (id, name) VALUES (5, "{name}");')
        self.assertEqual(self._names()[5], name)

    def test_17_where_id_is_the_primary_key(self):
        self._people()
        self.backend.execute("DELETE FROM people WHERE id = 3")
        self.assertEqual(self._names(), {1: "bob", 2: "carol"})
        # UPDATE too; text in strings and comments is left alone.
        ids = {r[0]: i for r, i in zip(*(lambda t: (t.rows, t.row_ids))(self.backend.table_rows("people", 0, 50)))}
        self.assertEqual(
            self.backend._row_key_to_entry('UPDATE "people" SET "where id = 2;" WHERE id = 1; -- where id = 2'),
            f'UPDATE "people" SET "where id = 2;" WHERE ENTRY = {ids[1]}; -- where id = 2')
        for stmt in ("DELETE FROM people WHERE id = 3",       # gone
                     "DELETE FROM people WHERE id = 'x'",     # not this column's type
                     "DELETE FROM people WHERE id = 1 OR id = 2"):
            with self.assertRaises(BackendError, msg=stmt):
                self.backend.execute(stmt)
        self.assertEqual(self._names(), {1: "bob", 2: "carol"})
        # The entry ID can still be named, and reaches that entry.
        self.backend.execute(f"DELETE FROM people WHERE ENTRY = {ids[2]}")
        self.assertEqual(self._names(), {1: "bob"})

    def test_18_where_id_with_a_text_key(self):
        self.backend.create(self.db_path)
        self.backend.execute("CREATE TABLE tags (id TEXT PRIMARY KEY, name TEXT);")
        for pk in ("b", "a"):
            self.backend.table_insert("tags", {"id": pk, "name": pk * 2})
        self.backend.execute('DELETE FROM tags WHERE id = "a"')
        self.assertEqual([r[0] for r in self.backend.table_rows("tags", 0, 50).rows], ["b"])

    def test_19_insert_reports_a_failed_commit(self):
        self._people()
        lib = self.backend.clib.lib
        real = lib.cdb_tx_commit

        def refuse(db):
            lib.cdb_tx_abort(db)
            return -17  # CDB_E_COLLISION
        lib.cdb_tx_commit = refuse
        try:
            with self.assertRaises(BackendError):
                self.backend.table_insert("people", {"id": 9, "name": "zed"})
        finally:
            lib.cdb_tx_commit = real
        self.assertNotIn(9, self._names())


if __name__ == "__main__":
    unittest.main()
