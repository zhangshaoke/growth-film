"""Local review page for growth-film. Standard library, plus Pillow to scale thumbnails.

Listens on 127.0.0.1 only. Reads $GF_DATA/index.db and writes only the two decision tables.
Scaled thumbnails are cached in $GF_DATA/review-thumbs/, which can be deleted at any time.
Logs never contain file paths, names or dates from the library.
"""

import json
import mimetypes
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps

HOST = "127.0.0.1"
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/": "index.html",
    "/app.js": "app.js",
    "/faces.js": "faces.js",
    "/candidates.js": "candidates.js",
    "/held.js": "held.js",
    "/style.css": "style.css",
}
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
ROLES = {"child", "mom", "dad", "grandparent", "family", "other"}
DECISIONS = {"ban", "no_ai", "star", "ok"}
SAMPLES_PER_GROUP = 12
MAX_BODY = 100_000
THUMB_EDGE = 640

# Same definitions as docs/contracts.md, with the later value 'ok'. Only used if the pipeline has not created them yet.
DECISION_TABLES = {
    "group_decisions": """CREATE TABLE IF NOT EXISTS group_decisions (
  group_id INTEGER PRIMARY KEY REFERENCES face_groups(id),
  role TEXT NOT NULL CHECK (role IN ('child','mom','dad','grandparent','family','other')),
  decided_at TEXT NOT NULL
)""",
    "media_decisions": """CREATE TABLE IF NOT EXISTS media_decisions (
  media_id INTEGER NOT NULL REFERENCES media(id),
  decision TEXT NOT NULL CHECK (decision IN ('ban','no_ai','star','ok')),
  note TEXT, decided_at TEXT NOT NULL,
  PRIMARY KEY (media_id, decision)
)""",
}


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def now():
    return datetime.now().isoformat(timespec="seconds")


def only_decision_writes(action, table, _column, _db, _trigger):
    """SQLite authorizer: any write outside the decision tables is refused by the database itself."""
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        return sqlite3.SQLITE_OK if table in DECISION_TABLES else sqlite3.SQLITE_DENY
    reads = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION)
    return sqlite3.SQLITE_OK if action in reads else sqlite3.SQLITE_DENY


class Store:
    """Opens the database per request, so a re-exported index.db is picked up without a restart."""

    def __init__(self, data_dir):
        self.root = Path(data_dir).expanduser().resolve()
        self.db_path = self.root / "index.db"

    def connect(self):
        if not self.db_path.is_file():
            raise ApiError(503, "照片资料还没整理好，过一会儿再打开看看。")
        # mode=rw: never create an empty index.db by accident.
        db = sqlite3.connect(f"{self.db_path.as_uri()}?mode=rw", uri=True, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def reader(self):
        db = self.connect()
        db.execute("PRAGMA query_only=ON")
        return closing(db)

    def writer(self):
        db = self.connect()
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            for table, ddl in DECISION_TABLES.items():
                if not has_table(db, table):
                    db.execute(ddl)
            db.set_authorizer(only_decision_writes)
        except BaseException:
            db.close()
            raise
        return closing(db)

    # ---- page 1: who is who

    def groups(self):
        with self.reader() as db:
            roles = roles_by_group(db)
            samples = {}
            # Pick thumbnails evenly from earliest to latest inside each group.
            for row in db.execute(
                """WITH f AS (
                     SELECT f.group_id AS g, f.id AS id,
                            row_number() OVER w - 1 AS i, count(*) OVER (PARTITION BY f.group_id) AS n
                     FROM faces f JOIN media m ON m.id = f.media_id
                     WHERE f.group_id IS NOT NULL AND f.thumb_path IS NOT NULL
                     WINDOW w AS (PARTITION BY f.group_id ORDER BY m.taken_at, f.id))
                   SELECT g, id FROM f
                   WHERE n <= :k OR i = 0
                      OR (i * (:k - 1)) / (n - 1) > ((i - 1) * (:k - 1)) / (n - 1)
                   ORDER BY g, i""",
                {"k": SAMPLES_PER_GROUP},
            ):
                samples.setdefault(row["g"], []).append(row["id"])
            groups = [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "faces": r["face_count"],
                    "photos": r["media_count"],
                    "first": month(r["first_taken_at"]),
                    "last": month(r["last_taken_at"]),
                    "role": roles.get(r["id"]),
                    "samples": samples.get(r["id"], []),
                }
                for r in db.execute("SELECT * FROM face_groups ORDER BY media_count DESC, face_count DESC, id")
            ]
            return {"groups": groups, "timeline": child_timeline(db)}

    def group_months(self, group_id):
        with self.reader() as db:
            if not db.execute("SELECT 1 FROM face_groups WHERE id = ?", (group_id,)).fetchone():
                raise ApiError(404, "找不到这一组，请刷新页面。")
            months = {}
            for r in db.execute(
                """SELECT f.id AS id, substr(m.taken_at, 1, 7) AS month FROM faces f
                   JOIN media m ON m.id = f.media_id WHERE f.group_id = ? ORDER BY m.taken_at, f.id""",
                (group_id,),
            ):
                months.setdefault(r["month"], []).append(r["id"])
            return {"months": [{"month": k, "faces": v} for k, v in months.items()]}

    def set_role(self, group_id, role):
        with self.writer() as db:
            if role is None:
                db.execute("DELETE FROM group_decisions WHERE group_id = ?", (group_id,))
            else:
                db.execute(
                    """INSERT INTO group_decisions (group_id, role, decided_at) VALUES (?, ?, ?)
                       ON CONFLICT (group_id) DO UPDATE SET role = excluded.role, decided_at = excluded.decided_at""",
                    (group_id, role, now()),
                )
            return {"role": role, "timeline": child_timeline(db)}

    # ---- page 2: candidates

    def candidates(self):
        with self.reader() as db:
            marks = {}
            if has_table(db, "media_decisions"):
                for r in db.execute("SELECT media_id, decision FROM media_decisions ORDER BY decision"):
                    marks.setdefault(r["media_id"], []).append(r["decision"])
            items = [
                {
                    "media": r["id"],
                    "month": r["age_month"],
                    "taken_at": r["taken_at"],
                    "date_unsure": r["taken_src"] == "mtime",
                    "kind": r["kind"],
                    "image": r["proxy_path"] is not None,
                    "marks": marks.get(r["id"], []),
                }
                # One card per photo or video, even when several clips of a video are candidates.
                for r in db.execute(
                    """SELECT m.id, m.taken_at, m.taken_src, m.kind, m.proxy_path,
                              min(c.age_month) AS age_month, min(c.rank) AS best
                       FROM candidates c LEFT JOIN clips k ON k.id = c.clip_id
                       JOIN media m ON m.id = coalesce(c.media_id, k.media_id)
                       GROUP BY m.id ORDER BY 6, 7, m.taken_at"""
                )
            ]
            return {"items": items}

    def mark(self, media_id, add, remove):
        """Apply a change and return what actually changed, so the page can undo exactly that."""
        with self.writer() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                query = "SELECT decision FROM media_decisions WHERE media_id = ?"
                before = {r[0] for r in db.execute(query, (media_id,))}
                after = (before - remove) | add
                # "Never use" excludes "must use" and "fine to use"; the newest choice wins.
                if "ban" in add:
                    after -= {"star", "ok"}
                elif add & {"star", "ok"}:
                    after.discard("ban")
                for decision in before - after:
                    db.execute("DELETE FROM media_decisions WHERE media_id = ? AND decision = ?", (media_id, decision))
                for decision in after - before:
                    db.execute(
                        "INSERT INTO media_decisions (media_id, decision, decided_at) VALUES (?, ?, ?)",
                        (media_id, decision, now()),
                    )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return {"marks": sorted(after), "added": sorted(after - before), "removed": sorted(before - after)}

    # ---- page 3: stills the automatic filter held back

    def held(self):
        with self.reader() as db:
            return {
                "items": [
                    {
                        "media": r["media_id"],
                        "month": r["age_month"],
                        "label": r["label"],
                        "taken_at": r["taken_at"],
                        "date_unsure": r["taken_src"] == "mtime",
                        # Checked on disk: the page never releases a still it cannot show.
                        "image": bool(r["proxy_path"]) and (self.root / r["proxy_path"]).is_file(),
                    }
                    for r in held_rows(db)
                ]
            }

    def release(self, age_month, media_ids):
        """Give 'ok' to the listed stills that are still held back and undecided in this month.

        The page names the stills it showed, so one that joined the shortlist later is never let through unseen.
        """
        with self.writer() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                waiting = {r["media_id"] for r in held_rows(db) if r["age_month"] == age_month}
                released = sorted(waiting & media_ids)
                db.executemany(
                    "INSERT INTO media_decisions (media_id, decision, decided_at) VALUES (?, 'ok', ?)",
                    [(media_id, now()) for media_id in released],
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return {"released": released}

    def undo_release(self, media_ids):
        with self.writer() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.executemany(
                    "DELETE FROM media_decisions WHERE media_id = ? AND decision = 'ok'", [(i,) for i in media_ids]
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return {}

    # ---- images

    def image(self, kind, row_id):
        sql = {
            "face": "SELECT thumb_path FROM faces WHERE id = ?",
            "photo": "SELECT proxy_path FROM media WHERE id = ?",
        }[kind]
        with self.reader() as db:
            row = db.execute(sql, (row_id,)).fetchone()
        if not row or not row[0]:
            raise ApiError(404, "没有图")
        # resolve() follows symlinks, so neither "..", absolute paths nor links can leave GF_DATA.
        path = (self.root / row[0]).resolve()
        if not path.is_relative_to(self.root) or path.suffix.lower() not in IMAGE_TYPES:
            raise ApiError(403, "不能打开这个文件")
        if not path.is_file():
            raise ApiError(404, "没有图")
        return path

    def thumbnail(self, media_id):
        source = self.image("photo", media_id)
        stat = source.stat()
        folder = self.root / "review-thumbs"
        # The name changes with the source, so a replaced proxy gets a new thumbnail.
        target = folder / f"{media_id}-{stat.st_mtime_ns:x}-{stat.st_size:x}.jpg"
        if target.is_file():
            return target
        folder.mkdir(exist_ok=True)
        try:
            with Image.open(source) as image:
                image.draft("RGB", (THUMB_EDGE, THUMB_EDGE))  # decode at a reduced size, much faster
                small = ImageOps.exif_transpose(image).convert("RGB")
        except OSError:
            raise ApiError(404, "没有图") from None
        small.thumbnail((THUMB_EDGE, THUMB_EDGE))
        small.info.clear()
        # Write aside and rename, so another request never reads half a file.
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as part:
            try:
                small.save(part, "JPEG", quality=82)
                part.close()
                os.replace(part.name, target)
            except BaseException:
                os.unlink(part.name)
                raise
        return target


def held_rows(db):
    """Shortlisted stills the filter flagged and the owner has not decided on, best first in each month."""
    if not (has_table(db, "p_shortlist") and has_table(db, "p_sensitive")):
        return []
    undecided = ""
    if has_table(db, "media_decisions"):
        undecided = """AND NOT EXISTS (SELECT 1 FROM media_decisions d
                       WHERE d.media_id = s.media_id AND d.decision IN ('ok', 'star', 'ban'))"""
    return db.execute(
        f"""SELECT s.media_id, s.age_month, p.label, m.taken_at, m.taken_src, m.proxy_path
            FROM p_shortlist s JOIN p_sensitive p ON p.media_id = s.media_id JOIN media m ON m.id = s.media_id
            WHERE p.flagged = 1 {undecided} ORDER BY s.age_month, s.rank, s.media_id"""
    ).fetchall()


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def month(taken_at):
    return taken_at[:7] if taken_at else None


def roles_by_group(db):
    if not has_table(db, "group_decisions"):
        return {}
    return {r[0]: r[1] for r in db.execute("SELECT group_id, role FROM group_decisions")}


def child_timeline(db):
    """Photos of the child per month, from the first one to the newest month in the library."""
    if not has_table(db, "group_decisions"):
        return []
    counts = dict(
        db.execute(
            """SELECT substr(m.taken_at, 1, 7), count(DISTINCT m.id) FROM group_decisions d
               JOIN faces f ON f.group_id = d.group_id JOIN media m ON m.id = f.media_id
               WHERE d.role = 'child' GROUP BY 1"""
        ).fetchall()
    )
    if not counts:
        return []
    birthday = db.execute("SELECT value FROM meta WHERE key = 'child_birthday'").fetchone()
    start = min([*counts, *([birthday[0][:7]] if birthday and birthday[0] else [])])
    end = max(max(counts), db.execute("SELECT max(substr(taken_at, 1, 7)) FROM media").fetchone()[0])
    months, (y, m) = [], map(int, start.split("-"))
    while (key := f"{y:04d}-{m:02d}") <= end:
        months.append({"month": key, "photos": counts.get(key, 0)})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


def is_id(value):
    return type(value) is int and 0 <= value < 2**63


def id_set(value):
    if not isinstance(value, list) or not all(is_id(v) for v in value):
        raise ApiError(400, "请求不对")
    return set(value)


def decision_set(value):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value) or not set(value) <= DECISIONS:
        raise ApiError(400, "请求不对")
    return set(value)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    @property
    def store(self):
        return self.server.store

    def do_GET(self):
        self.answer(self.route_get)

    def do_POST(self):
        self.answer(self.route_post)

    def answer(self, route):
        try:
            self.check_caller()
            route()
        except ApiError as e:
            self.send_json({"error": e.message}, e.status)
        except sqlite3.IntegrityError:
            self.send_json({"error": "这一项已经不在资料里了，请刷新页面。"}, 404)
        except sqlite3.OperationalError as e:
            print(f"database error: {e.sqlite_errorname}", file=sys.stderr)
            self.send_json({"error": "照片资料正在更新，请过一会儿再试。"}, 503)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def check_caller(self):
        """Keep other web sites open in the same browser away from the photos and the decisions."""
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in allowed or (origin and origin not in {f"http://{h}" for h in allowed}):
            self.close_connection = True
            raise ApiError(403, "只能在这台电脑上打开")

    def route_get(self):
        path = urlsplit(self.path).path
        if path in STATIC_FILES:
            file = STATIC / STATIC_FILES[path]
            return self.send_file(file, mimetypes.guess_type(file.name)[0] + "; charset=utf-8")
        if path == "/api/groups":
            return self.send_json(self.store.groups())
        if path == "/api/candidates":
            return self.send_json(self.store.candidates())
        if path == "/api/held":
            return self.send_json(self.store.held())
        if m := re.fullmatch(r"/api/groups/([0-9]{1,18})/months", path):
            return self.send_json(self.store.group_months(int(m[1])))
        if m := re.fullmatch(r"/image/(face|photo)/([0-9]{1,18})", path):
            file = self.store.image(m[1], int(m[2]))
            return self.send_file(file, IMAGE_TYPES[file.suffix.lower()])
        if m := re.fullmatch(r"/image/thumb/([0-9]{1,18})", path):
            return self.send_file(self.store.thumbnail(int(m[1])), "image/jpeg")
        raise ApiError(404, "没有这个页面")

    def route_post(self):
        body = self.read_json()
        path = urlsplit(self.path).path
        if path == "/api/role":
            group_id, role = body.get("group"), body.get("role")
            if not is_id(group_id) or "role" not in body or not (role is None or (isinstance(role, str) and role in ROLES)):
                raise ApiError(400, "请求不对")
            return self.send_json(self.store.set_role(group_id, role))
        if path == "/api/mark":
            media_id = body.get("media")
            if not is_id(media_id):
                raise ApiError(400, "请求不对")
            add, remove = decision_set(body.get("add", [])), decision_set(body.get("remove", []))
            if add & remove or ("ban" in add and add & {"star", "ok"}):
                raise ApiError(400, "请求不对")
            return self.send_json(self.store.mark(media_id, add, remove))
        if path == "/api/release":
            if type(body.get("month")) is not int:
                raise ApiError(400, "请求不对")
            return self.send_json(self.store.release(body["month"], id_set(body.get("media"))))
        if path == "/api/release/undo":
            return self.send_json(self.store.undo_release(id_set(body.get("media"))))
        raise ApiError(404, "没有这个页面")

    def read_json(self):
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY or self.headers.get_content_type() != "application/json":
            self.close_connection = True
            raise ApiError(400, "请求不对")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ApiError(400, "请求不对")
        return body

    def send_json(self, value, status=200):
        self.send_body(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(),
                       "application/json; charset=utf-8", status, {"Cache-Control": "no-store"})

    def send_file(self, path, content_type):
        stat = path.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        headers = {"Cache-Control": "private, no-cache", "ETag": etag}
        if self.headers.get("If-None-Match") == etag:
            return self.send_body(b"", content_type, 304, headers)
        self.send_body(path.read_bytes(), content_type, 200, headers)

    def send_body(self, body, content_type, status, headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if status != 304:
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, data_dir, port=0):
        self.store = Store(data_dir)
        super().__init__((HOST, port), Handler)


def main():
    data_dir = os.environ.get("GF_DATA", Path.home() / "Movies/growth-film")
    port = int(os.environ.get("GF_REVIEW_PORT", "8420"))
    try:
        server = Server(data_dir, port)
    except OSError as e:
        sys.exit(f"打不开端口 {port}（{e.strerror}）。页面可能已经在运行，或者换一个：GF_REVIEW_PORT=8421 review/run.sh")
    print(f"请在浏览器打开：http://{HOST}:{server.server_address[1]}/   （按 Ctrl+C 停止）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
