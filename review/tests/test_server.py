"""API tests on a synthetic fixture. Run with review/test.sh."""

import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

REVIEW = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REVIEW), str(REVIEW / "fixtures")]

import make_fixture  # noqa: E402
import migrate_ok  # noqa: E402
import server  # noqa: E402
from PIL import Image  # noqa: E402


def connects(address, port):
    try:
        socket.create_connection((address, port), timeout=1).close()
        return True
    except OSError:
        return False


class ReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = Path(tempfile.mkdtemp(prefix="gf-review-test-"))
        cls.addClassCleanup(shutil.rmtree, cls.temp)
        make_fixture.build(cls.temp / "template")

    def setUp(self):
        self.data = self.temp / self.id().rsplit(".", 1)[-1]
        self.data.mkdir()
        shutil.copy(self.temp / "template" / "index.db", self.data)
        (self.data / "qumagie/facedata").mkdir(parents=True)
        shutil.copy(self.temp / "template/qumagie/facedata/FaceThumb_1.jpg", self.data / "qumagie/facedata")
        self.start()
        self.addCleanup(lambda: self.stop())  # late lookup: a test may restart the server

    def start(self):
        self.server = server.Server(self.data)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        port = self.server.server_address[1]
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=20)) as connection:
            headers = {"Content-Type": "application/json", **(headers or {})}
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            return response.status, response.read(), response

    def get(self, path):
        status, body, _ = self.request("GET", path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def post(self, path, body):
        status, raw, _ = self.request("POST", path, body)
        self.assertEqual(status, 200, raw)
        return json.loads(raw)

    def db(self):
        return closing(sqlite3.connect(self.data / "index.db", isolation_level=None))

    def rows(self, sql):
        with self.db() as db:
            return db.execute(sql).fetchall()

    # ---- group roles

    def test_role_set_change_clear(self):
        for role in ("child", "mom", "dad", "grandparent", "family", "other"):
            self.post("/api/role", {"group": 3, "role": role})
            self.assertEqual(self.rows("SELECT group_id, role FROM group_decisions"), [(3, role)])
        self.assertRegex(self.rows("SELECT decided_at FROM group_decisions")[0][0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        self.post("/api/role", {"group": 3, "role": None})
        self.assertEqual(self.rows("SELECT * FROM group_decisions"), [])

    def test_timeline_adds_child_groups_and_keeps_gaps(self):
        for group in range(1, 13):
            timeline = self.post("/api/role", {"group": group, "role": "child"})["timeline"]
        want = dict(self.rows("""SELECT substr(taken_at, 1, 7), count(DISTINCT m.id) FROM faces f
                                 JOIN media m ON m.id = f.media_id WHERE group_id BETWEEN 1 AND 12 GROUP BY 1"""))
        self.assertEqual({m["month"]: m["photos"] for m in timeline if m["photos"]}, want)
        self.assertEqual(len(timeline), 48)
        self.assertEqual([m["month"] for m in timeline if not m["photos"]], ["2020-04", "2020-05"])
        self.assertEqual(self.get("/api/groups")["timeline"], timeline)

    def test_timeline_starts_at_birthday_when_known(self):
        with self.db() as db:
            db.execute("INSERT INTO meta VALUES ('child_birthday', '2018-06-15')")
        timeline = self.post("/api/role", {"group": 1, "role": "child"})["timeline"]
        self.assertEqual(timeline[0], {"month": "2018-06", "photos": 0})

    def test_groups_sorted_with_samples_spread_over_time(self):
        groups = self.get("/api/groups")["groups"]
        self.assertGreaterEqual(len(groups), 40)
        self.assertEqual([g["photos"] for g in groups], sorted((g["photos"] for g in groups), reverse=True))
        for group in groups:
            faces = [r[0] for r in self.rows(f"""SELECT f.id FROM faces f JOIN media m ON m.id = f.media_id
                                                 WHERE group_id = {group['id']} ORDER BY taken_at, f.id""")]
            self.assertEqual(len(group["samples"]), min(12, len(faces)))
            self.assertEqual((group["samples"][0], group["samples"][-1]), (faces[0], faces[-1]))
            self.assertEqual(group["samples"], [f for f in faces if f in group["samples"]])

    def test_group_months_has_every_face(self):
        months = self.get("/api/groups/1/months")["months"]
        self.assertEqual([m["month"] for m in months], sorted(m["month"] for m in months))
        count = self.rows("SELECT count(*) FROM faces WHERE group_id = 1")[0][0]
        self.assertEqual(sum(len(m["faces"]) for m in months), count)
        self.assertEqual(self.request("GET", "/api/groups/999999/months")[0], 404)

    # ---- media decisions

    def test_each_mark_set_and_undo(self):
        media = self.get("/api/candidates")["items"][0]["media"]
        for decision in ("ban", "no_ai", "star"):
            done = self.post("/api/mark", {"media": media, "add": [decision]})
            self.assertEqual(self.rows("SELECT media_id, decision FROM media_decisions"), [(media, decision)])
            self.post("/api/mark", {"media": media, "add": done["removed"], "remove": done["added"]})
            self.assertEqual(self.rows("SELECT * FROM media_decisions"), [])

    def test_ban_replaces_star_keeps_no_ai_and_undo_restores(self):
        media = self.get("/api/candidates")["items"][0]["media"]
        self.post("/api/mark", {"media": media, "add": ["star", "no_ai"]})
        done = self.post("/api/mark", {"media": media, "add": ["ban"]})
        self.assertEqual(done, {"marks": ["ban", "no_ai"], "added": ["ban"], "removed": ["star"]})
        done = self.post("/api/mark", {"media": media, "add": done["removed"], "remove": done["added"]})
        self.assertEqual(done["marks"], ["no_ai", "star"])

    def test_candidates_include_clip_only_rows_once(self):
        with self.db() as db:
            media, clip = db.execute("""SELECT k.media_id, k.id FROM candidates c JOIN clips k ON k.id = c.clip_id
                                        WHERE c.media_id IS NULL LIMIT 1""").fetchone()
            db.execute("INSERT INTO candidates (clip_id, age_month, rank) VALUES (?, 0, 99)", (clip,))
        items = self.get("/api/candidates")["items"]
        self.assertEqual(len(items), 300)
        self.assertEqual(sum(i["media"] == media for i in items), 1)

    def test_empty_candidates(self):
        with self.db() as db:
            db.execute("DELETE FROM candidates")
        self.assertEqual(self.get("/api/candidates"), {"items": []})

    # ---- held-back stills

    HELD_SQL = """SELECT media_id FROM p_shortlist WHERE media_id IN (SELECT media_id FROM p_sensitive WHERE flagged = 1)
                  AND media_id NOT IN (SELECT media_id FROM media_decisions WHERE decision IN ('ok', 'star', 'ban'))"""

    def held(self):
        return self.get("/api/held")["items"]

    def assert_held_matches_sql(self):
        held = [i["media"] for i in self.held()]
        self.assertEqual(sorted(held), sorted(r[0] for r in self.rows(self.HELD_SQL)))
        return held

    def test_held_is_exactly_the_flagged_undecided_shortlist(self):
        held = self.assert_held_matches_sql()
        self.assertEqual(len(held), 60)
        for media, decision in zip(held, ("ban", "star", "ok", "no_ai")):
            self.post("/api/mark", {"media": media, "add": [decision]})
        # no_ai alone does not say whether the still may be used, so it stays listed.
        self.assertEqual(self.assert_held_matches_sql(), held[3:])
        with self.db() as db:
            order = [r[0] for r in db.execute(f"SELECT media_id FROM p_shortlist WHERE media_id IN ({self.HELD_SQL}) ORDER BY age_month, rank")]
        self.assertEqual([i["media"] for i in self.held()], order)

    def test_release_month_skips_banned_and_other_months(self):
        items = self.held()
        month = [i["media"] for i in items if i["month"] == 0]
        self.assertGreater(len(month), 3)
        self.post("/api/mark", {"media": month[1], "add": ["ban"]})
        want = sorted(set(month) - {month[1]})
        # Naming a still of another month, or a banned one, must not let it through.
        other = next(i["media"] for i in items if i["month"] != 0)
        done = self.post("/api/release", {"month": 0, "media": [*month, other]})
        self.assertEqual(done["released"], want)
        self.assertEqual(self.rows("SELECT media_id FROM media_decisions WHERE decision = 'ok' ORDER BY 1"), [(i,) for i in want])
        self.assertEqual(self.rows("SELECT media_id FROM media_decisions WHERE decision = 'ban'"), [(month[1],)])
        self.assertEqual(len(self.assert_held_matches_sql()), len(items) - len(month))

        self.post("/api/release/undo", {"media": done["released"]})
        self.assertEqual(self.rows("SELECT media_id, decision FROM media_decisions"), [(month[1], "ban")])
        self.post("/api/mark", {"media": month[1], "remove": ["ban"]})
        self.assertEqual(self.held(), items)

    def test_release_only_lets_named_stills_through(self):
        month = [i["media"] for i in self.held() if i["month"] == 0]
        self.assertEqual(self.post("/api/release", {"month": 0, "media": month[:2]})["released"], sorted(month[:2]))
        self.assertEqual(len(self.rows("SELECT * FROM media_decisions")), 2)

    def test_ok_shows_on_candidates_and_ban_replaces_it(self):
        media = self.get("/api/candidates")["items"][0]["media"]
        self.post("/api/mark", {"media": media, "add": ["ok"]})
        self.assertEqual(self.get("/api/candidates")["items"][0]["marks"], ["ok"])
        done = self.post("/api/mark", {"media": media, "add": ["ban"]})
        self.assertEqual((done["marks"], done["removed"]), (["ban"], ["ok"]))

    def test_held_is_empty_without_pipeline_tables(self):
        with self.db() as db:
            db.execute("DROP TABLE p_sensitive")
        self.assertEqual(self.held(), [])

    def test_thumbnail_is_small_cached_and_follows_its_source(self):
        media = self.held()[0]["media"]
        self.assertFalse(self.held()[0]["image"])  # its proxy is not in this test's folder yet
        source = self.data / f"proxies/{media}.jpg"
        source.parent.mkdir()
        picture = Image.new("RGB", (2048, 1536), "red")
        exif = Image.Exif()
        exif[0x0112] = 6  # stored sideways
        exif[0x010E] = "private note"
        picture.save(source, exif=exif)
        self.assertTrue(self.held()[0]["image"])
        body = self.request("GET", f"/image/thumb/{media}")[1]
        cached = list((self.data / "review-thumbs").iterdir())
        self.assertEqual([c.read_bytes() for c in cached], [body])
        with Image.open(cached[0]) as small:
            self.assertEqual((small.size, dict(small.getexif())), ((480, 640), {}))
        stamp = cached[0].stat().st_mtime_ns
        self.request("GET", f"/image/thumb/{media}")
        self.assertEqual(cached[0].stat().st_mtime_ns, stamp)
        Image.new("RGB", (300, 200), "blue").save(source)
        self.assertNotEqual(self.request("GET", f"/image/thumb/{media}")[1], body)
        source.write_bytes(b"not a picture")
        self.assertEqual(self.request("GET", f"/image/thumb/{media}")[0], 404)
        source.unlink()
        source.symlink_to(self.temp / "template/proxies" / f"{media}.jpg")
        self.assertEqual(self.request("GET", f"/image/thumb/{media}")[0], 403)

    # ---- migration

    def old_database(self):
        path = self.data / "old.db"
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.executescript(make_fixture.schema().replace(migrate_ok.NEW_CHECK, migrate_ok.OLD_CHECK))
            db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src) VALUES (1, 'a', 'photo', '2018-10-01', 'exif')")
            db.executemany("INSERT INTO media_decisions VALUES (1, ?, ?, 't')", [("ban", None), ("star", "note")])
        return path

    def dump(self, path):
        with closing(sqlite3.connect(path)) as db:
            return (db.execute("SELECT * FROM media_decisions ORDER BY 1, 2").fetchall(),
                    db.execute("SELECT name, sql FROM sqlite_master ORDER BY 1").fetchall())

    def test_migration_keeps_rows_and_is_idempotent(self):
        path = self.old_database()
        rows, schema = self.dump(path)
        self.assertEqual(migrate_ok.migrate(path), (True, 2, 2))
        after = self.dump(path)
        self.assertEqual(after[0], rows)
        self.assertEqual([n for n, _ in after[1]], [n for n, _ in schema])
        with closing(sqlite3.connect(path)) as db:
            db.execute("INSERT INTO media_decisions VALUES (1, 'ok', NULL, 't')")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO media_decisions VALUES (1, 'maybe', NULL, 't')")
            db.rollback()
        self.assertEqual(migrate_ok.migrate(path), (False, 2, 2))
        self.assertEqual(self.dump(path), after)

    def test_migration_refuses_what_it_does_not_know_and_changes_nothing(self):
        path = self.old_database()
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE INDEX surprise ON media_decisions (decision)")
        before = self.dump(path)
        with self.assertRaises(migrate_ok.MigrationRefused):
            migrate_ok.migrate(path)
        self.assertEqual(self.dump(path), before)

    def test_migration_rolls_back_when_a_row_would_be_lost(self):
        path = self.old_database()
        before = self.dump(path)
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            broken = migrate_ok.NEW_CHECK
            migrate_ok.NEW_CHECK = "decision IN ('ban','ok')"  # would reject the existing star
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    migrate_ok.rebuild(db)
            finally:
                migrate_ok.NEW_CHECK = broken
            db.execute("ROLLBACK")
        self.assertEqual(self.dump(path), before)

    # ---- persistence and sharing the database with the pipeline

    def test_decisions_survive_restart(self):
        media = self.get("/api/candidates")["items"][0]["media"]
        self.post("/api/role", {"group": 2, "role": "child"})
        self.post("/api/mark", {"media": media, "add": ["star"]})
        self.stop()
        self.start()
        self.assertEqual([g["id"] for g in self.get("/api/groups")["groups"] if g["role"] == "child"], [2])
        self.assertEqual([i["media"] for i in self.get("/api/candidates")["items"] if i["marks"]], [media])

    def test_pipeline_can_write_while_page_is_in_use(self):
        self.assertEqual(self.rows("PRAGMA journal_mode"), [("wal",)])
        with self.db() as pipeline, self.server.store.reader() as page:
            cursor = page.execute("SELECT id FROM faces")  # a page read that is still going on
            cursor.fetchone()
            pipeline.execute("BEGIN IMMEDIATE")
            pipeline.execute("INSERT INTO scores (media_id, total) VALUES (1, 0.5)")
            self.get("/api/groups")  # the page still reads during the open write
            pipeline.execute("COMMIT")
            self.assertGreater(len(cursor.fetchall()), 3000)
        self.post("/api/role", {"group": 1, "role": "child"})
        self.assertEqual(self.rows("SELECT total FROM scores"), [(0.5,)])

    def test_page_can_only_write_decision_tables(self):
        for sql in ("UPDATE media SET place = 'x'", "UPDATE p_sensitive SET flagged = 0", "DELETE FROM p_shortlist", "DELETE FROM faces", "DROP TABLE scores", "INSERT INTO meta VALUES ('a','b')"):
            with self.server.store.writer() as db, self.assertRaises(sqlite3.DatabaseError):
                db.execute(sql)
            with self.server.store.reader() as db, self.assertRaises(sqlite3.DatabaseError):
                db.execute(sql)

    def test_missing_decision_tables_are_created_on_first_decision(self):
        with self.db() as db:
            db.executescript("DROP TABLE group_decisions; DROP TABLE media_decisions")
        self.assertEqual(self.get("/api/groups")["timeline"], [])
        self.assertEqual(len(self.get("/api/candidates")["items"]), 300)
        self.post("/api/role", {"group": 1, "role": "child"})
        # The fallback definition must stay identical to the contract plus the migration.
        contract = sqlite3.connect(self.temp / "template" / "index.db")
        for table in server.DECISION_TABLES:
            query = f"SELECT sql FROM sqlite_master WHERE name = '{table}'"
            self.assertEqual(self.rows(query), contract.execute(query).fetchall())
        contract.close()

    def test_missing_database_is_explained_and_not_created(self):
        for file in self.data.glob("index.db*"):
            file.unlink()
        status, body, _ = self.request("GET", "/api/groups")
        self.assertEqual(status, 503)
        self.assertIn("还没整理好", json.loads(body)["error"])
        self.assertFalse((self.data / "index.db").exists())

    # ---- what the server refuses

    def test_images_only_from_data_folder(self):
        status, body, response = self.request("GET", "/image/face/1")
        self.assertEqual((status, response.headers["Content-Type"]), (200, "image/jpeg"))
        self.assertEqual(body, (self.data / "qumagie/facedata/FaceThumb_1.jpg").read_bytes())
        self.assertEqual(self.request("GET", "/image/face/1", headers={"If-None-Match": response.headers["ETag"]})[0], 304)
        self.assertEqual(self.request("GET", "/image/face/2")[0], 404)  # file is not there

        outside = self.temp / "outside.jpg"
        shutil.copy(self.data / "qumagie/facedata/FaceThumb_1.jpg", outside)
        (self.data / "link.jpg").symlink_to(outside)
        for path in ("../outside.jpg", str(outside), "link.jpg", "qumagie/../../outside.jpg", "index.db"):
            with self.db() as db:
                db.execute("UPDATE faces SET thumb_path = ? WHERE id = 1", (path,))
                db.execute("UPDATE media SET proxy_path = ? WHERE id = 1", (path,))
            self.assertEqual(self.request("GET", "/image/face/1")[0], 403, path)
            self.assertEqual(self.request("GET", "/image/photo/1")[0], 403, path)
        for path in ("/../server.py", "/index.db", "/image/face/../../index.db", "/image/face/%2e%2e", "/static/app.js"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_listens_on_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        port = self.server.server_address[1]
        listening = subprocess.run(
            ["lsof", "-nP", "-a", "-p", str(os.getpid()), f"-iTCP:{port}", "-sTCP:LISTEN", "-Fn"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertEqual([line for line in listening.splitlines() if line[0] == "n"], [f"n127.0.0.1:{port}"])

        with closing(socket.socket()) as free:
            free.bind(("127.0.0.1", 0))  # reserved but not listening
            unused = free.getsockname()[1]
            output = subprocess.run(["ifconfig"], capture_output=True, text=True, check=True).stdout
            for address in re.findall(r"\binet (\S+)", output):
                # A proxy tunnel on this Mac accepts every port, so it says nothing about this server.
                if not address.startswith("127.") and not connects(address, unused):
                    self.assertFalse(connects(address, port), address)

    def test_other_web_sites_are_refused(self):
        self.assertEqual(self.request("GET", "/api/groups", headers={"Host": "evil.example"})[0], 403)
        body = {"group": 1, "role": "child"}
        self.assertEqual(self.request("POST", "/api/role", body, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/api/role", body, {"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.rows("SELECT * FROM group_decisions"), [])

    def test_bad_requests_change_nothing(self):
        for path, body, want in (
            ("/api/role", {"group": 1, "role": "baby"}, 400),
            ("/api/role", {"group": 1}, 400),
            ("/api/role", {"group": "1", "role": "child"}, 400),
            ("/api/role", {"group": 1, "role": []}, 400),
            ("/api/role", {"group": 999999, "role": "child"}, 404),
            ("/api/mark", {"media": 1, "add": ["delete"]}, 400),
            ("/api/mark", {"media": 1, "add": ["ban", "star"]}, 400),
            ("/api/mark", {"media": 999999, "add": ["ban"]}, 404),
            ("/api/mark", {"media": 1, "add": ["ban", "ok"]}, 400),
            ("/api/mark", [], 400),
            ("/api/release", {"month": "0", "media": [1]}, 400),
            ("/api/release", {"month": 0, "media": ["1"]}, 400),
            ("/api/release", {"month": 0}, 400),
            ("/api/release/undo", {"media": 1}, 400),
        ):
            self.assertEqual(self.request("POST", path, body)[0], want, body)
        self.assertEqual(self.rows("SELECT 1 FROM group_decisions UNION ALL SELECT 1 FROM media_decisions"), [])


if __name__ == "__main__":
    unittest.main()
