"""Score the child's stills and pick the ones worth using. Local only; decisions are read, never written.

  score.py first     pool, first-pass score, shortlist and face-lapse picks (works without the NAS)
  score.py refine    second-pass score from proxies into `scores`; finds the eyes of face-lapse picks
  score.py compare   how far refine moves the first-pass order, on stills that have a proxy
  score.py lapse     face-lapse picks again, without held-back stills (--dry-run prints the counts only)
  score.py select    final pick into `candidates` (--dry-run prints the counts only)

select, lapse and sheets.py leave out what held_back() returns: sensitive scenes and stills nobody checked.

Everything that depends on the birthday is recomputed from meta.child_birthday on each run.
"""
import json
import math
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import cv2
import numpy as np
from PIL import Image

import facelib
import gfdb

PARENTS = ("mom", "dad", "grandparent")
SCORER = "2b1-1"         # change when a measurement changes, so old rows are measured again

SHORTLIST = dict(size=40, per_day=6, per_minute=2, family=8, live=10, floor=0.25)
CANDIDATES = dict(size=16, per_day=3, per_minute=1, family=3, live=4, floor=0.40)
LAPSE_PER_MONTH = 3

PRIVATE = """
CREATE TABLE IF NOT EXISTS p_face_look (    -- measurements of one child face; view: 'thumb' or 'proxy'
  face_id INTEGER, view TEXT, scorer TEXT NOT NULL, found INTEGER NOT NULL, det REAL, sharp REAL, frontal REAL,
  roll REAL, luma REAL, eyes TEXT, PRIMARY KEY (face_id, view));
CREATE TABLE IF NOT EXISTS p_pool (         -- every usable still of the child
  media_id INTEGER PRIMARY KEY, age_month INTEGER NOT NULL, face_id INTEGER, company TEXT NOT NULL, first_score REAL);
CREATE TABLE IF NOT EXISTS p_shortlist (
  media_id INTEGER PRIMARY KEY, age_month INTEGER NOT NULL, rank INTEGER NOT NULL, score REAL, why TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS p_lapse (        -- eyes: [[x,y],[x,y]] normalized to the image, left one first
  media_id INTEGER PRIMARY KEY, age_month INTEGER NOT NULL, rank INTEGER NOT NULL, face_id INTEGER NOT NULL,
  eyes TEXT, status TEXT NOT NULL CHECK (status IN ('ready','pending','not found')));
"""


def open_db(path=None) -> sqlite3.Connection:
    db = gfdb.connect(path)
    db.executescript(PRIVATE)
    return db


def replace_rows(db, table, rows) -> None:
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(f"DELETE FROM {table}")
        if rows:
            db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def age_month(taken_at: str, birthday: date) -> int:
    """Whole months since the birthday; negative before it."""
    d = date.fromisoformat(taken_at[:10])
    return (d.year - birthday.year) * 12 + d.month - birthday.month - (d.day < birthday.day)


# --- measuring one face --------------------------------------------------------------------------

def look(rgb: np.ndarray, face: facelib.Face) -> tuple:
    """(det, sharp, frontal, roll, luma) of a detected face."""
    size = 112
    aligned = facelib.align(rgb, face.marks)
    gray = cv2.cvtColor(aligned, cv2.COLOR_RGB2GRAY).astype(np.float32)[16:size - 4, 12:size - 12]
    # Edge energy relative to contrast, so a dim but crisp face is not called blurred.
    sharp = float(cv2.Laplacian(gray, cv2.CV_32F).var() / (gray.var() + 25))
    left, right, nose, mouth_l, mouth_r = face.marks
    axis = right - left
    span = float(np.hypot(*axis)) or 1.0
    along = lambda p: float((p - left) @ axis) / span ** 2  # 0 at the left eye, 1 at the right
    turn = abs(along(nose) - 0.5) + 0.5 * abs(along((mouth_l + mouth_r) / 2) - 0.5)
    roll = abs(math.degrees(math.atan2(float(axis[1]), float(axis[0]))))
    return face.score, sharp, max(0.0, 1 - turn / 0.45), roll, float(gray.mean())


def look_thumb(path):
    """Measure the face in a 150 px face crop, or None when no single centred face is found."""
    im = np.asarray(Image.open(path).convert("RGB"))
    pad = im.shape[1] // 2
    rgb = cv2.copyMakeBorder(im, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    h, w = rgb.shape[:2]
    near = [f for f in facelib.detect(rgb, 0.6, (512,), 40)
            if abs(f.box[0] + f.box[2] / 2 - w / 2) < 0.2 * im.shape[1] and abs(f.box[1] + f.box[3] / 2 - h / 2) < 0.2 * im.shape[0]]
    return (*look(rgb, near[0]), None) if len(near) == 1 else None


def look_proxy(path, box):
    """Measure the face at `box` (normalized) in a proxy, with its eye points."""
    rgb = np.asarray(Image.open(path).convert("RGB"))
    h, w = rgb.shape[:2]
    want = (box[0] * w, box[1] * h, box[2] * w, box[3] * h)
    found = max(facelib.detect(rgb, 0.6, min_px=16), key=lambda f: facelib.iou(f.box, want), default=None)
    if found is None or facelib.iou(found.box, want) < 0.35:
        return None
    eyes = json.dumps([[round(float(x) / w, 5), round(float(y) / h, 5)] for x, y in found.marks[:2]])
    return (*look(rgb, found), eyes)


def measure(db, view: str, jobs) -> tuple[int, int]:
    """Measure faces that have no current row for this view. jobs: (face_id, path, box or None)."""
    have = {f for f, in db.execute("SELECT face_id FROM p_face_look WHERE view=? AND scorer=?", (view, SCORER))}
    todo = [j for j in jobs if j[0] not in have]
    run = (lambda j: look_thumb(j[1])) if view == "thumb" else (lambda j: look_proxy(j[1], j[2]))
    with ThreadPoolExecutor(8) as pool:
        for i in range(0, len(todo), 256):
            batch = todo[i:i + 256]
            rows = [(j[0], view, SCORER, int(m is not None), *(m or (None,) * 6)) for j, m in zip(batch, pool.map(run, batch))]
            db.execute("BEGIN IMMEDIATE")
            db.executemany("INSERT OR REPLACE INTO p_face_look VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            db.execute("COMMIT")
    return len(todo), len(jobs)


# --- scores --------------------------------------------------------------------------------------

def ramp(x, low, high) -> float:
    return min(1.0, max(0.0, (x - low) / (high - low)))


def quality(m, sharp_range) -> dict:
    """Turn measurements into 0..1 parts. `sharp_range` is (10th, 97th) percentile of log sharpness."""
    return dict(sharp=ramp(math.log(m["sharp"] + 1e-6), *sharp_range), det=ramp(m["det"], 0.65, 0.93),
                frontal=m["frontal"], upright=1 - ramp(m["roll"], 20, 70),
                light=min(ramp(m["luma"], 35, 85), 1 - ramp(m["luma"], 205, 245)))


def size_part(face_share, face_px) -> float:
    """Best when the face fills a fair part of the picture and has enough pixels to look good at 1080p."""
    fill = ramp(face_share, 0.03, 0.28) * (1 - 0.3 * ramp(face_share, 0.55, 0.85))
    return fill * (0.4 + 0.6 * ramp(face_px, 60, 380))


def total(q, size, live) -> float:
    return (0.30 * q["sharp"] + 0.25 * size + 0.17 * q["frontal"] + 0.12 * q["det"] + 0.08 * q["light"]
            + 0.04 * q["upright"] + 0.04 * live)


def sharp_range(values) -> tuple[float, float]:
    logs = np.log(np.array(values) + 1e-6)
    low, high = np.percentile(logs, [10, 97])
    return float(low), float(max(high, low + 0.1))


# --- what must not be used -----------------------------------------------------------------------

def held_back(db) -> dict[int, tuple[str, str]]:
    """media id -> (reason, label) for every still the contract keeps out of candidates, sheets and face-lapse.

    ban and no_ai win over everything and cover every copy: the same dup_group, or the same file name with another
    ending. Then star and ok let a still through. Then p_sensitive decides, once that table exists: flagged stills are
    out, so are their copies unless the owner cleared the flagged one, and so is a still without a row.
    `reason` is 'ban', 'no_ai', 'flagged', 'copy of a flagged still' or 'not looked at'."""
    dup, stem, members, twins = {}, {}, defaultdict(set), defaultdict(set)
    for mid, path, g in db.execute("SELECT id, path, dup_group FROM media WHERE kind<>'video'"):
        dup[mid], stem[mid] = g, os.path.splitext(path)[0].lower()
        twins[stem[mid]].add(mid)
        if g is not None:
            members[g].add(mid)
    marks = defaultdict(set)
    for mid, d in db.execute("SELECT media_id, decision FROM media_decisions"):
        marks[d].add(mid)
    out: dict[int, tuple[str, str]] = {}
    for d in ("ban", "no_ai"):
        for mid in marks[d] & dup.keys():
            for m in {mid} | members.get(dup[mid], set()) | twins[stem[mid]]:
                out.setdefault(m, (d, "owner"))
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='p_sensitive'").fetchone():
        return out
    seen = {m: (label, flagged) for m, label, flagged in db.execute("SELECT media_id, label, flagged FROM p_sensitive")}
    free = marks["star"] | marks["ok"]
    flagged = [m for m in dup if seen.get(m, (None, 0))[1] and m not in free]
    for m in flagged:
        out.setdefault(m, ("flagged", seen[m][0]))
    for m in flagged:
        for copy in members.get(dup[m], set()) - free:
            out.setdefault(copy, ("copy of a flagged still", seen[m][0]))
    for m in dup:
        if m not in seen and m not in free:
            out.setdefault(m, ("not looked at", ""))
    return out


# --- pool ----------------------------------------------------------------------------------------

def load_pool(db) -> tuple[list[dict], Counter]:
    """Every still of the child that may be used, with the largest child face and the company."""
    row = db.execute("SELECT value FROM meta WHERE key='child_birthday'").fetchone()
    if not row:
        raise SystemExit("meta.child_birthday is not set in index.db")
    birthday = date.fromisoformat(row[0])
    role = dict(db.execute("SELECT group_id, role FROM group_decisions"))
    marks = defaultdict(set)
    for mid, d in db.execute("SELECT media_id, decision FROM media_decisions"):
        marks[mid].add(d)
    dup = dict(db.execute("SELECT id, dup_group FROM media WHERE dup_group IS NOT NULL"))
    # A ban or no_ai mark covers every copy of the same shot.
    spread = defaultdict(set)
    for mid, ds in marks.items():
        if mid in dup:
            spread[dup[mid]] |= ds & {"ban", "no_ai"}
    faces = defaultdict(list)
    for r in db.execute("SELECT media_id, id, group_id, x, y, w, h, thumb_path FROM faces ORDER BY id"):
        faces[r[0]].append(r[1:])
    screens = {m for m, in db.execute("SELECT media_id FROM tags WHERE tag IN ('截屏','文档','传单','名片')")}
    pool, stats = [], Counter()
    for mid, path, kind, taken, w, h, group, proxy, live_path in db.execute(
            "SELECT id, path, kind, taken_at, width, height, dup_group, proxy_path, live_video_path FROM media WHERE kind<>'video' ORDER BY id"):
        child = [f for f in faces[mid] if role.get(f[1]) == "child"]
        star = "star" in marks[mid]
        if not child and not star:
            continue
        stats["child stills"] += bool(child)
        mine = marks[mid] | spread.get(group, set())
        month = age_month(taken, birthday)
        why = "ban" if "ban" in mine else "before the birthday" if month < 0 else "screenshot or document" if mid in screens and not star else None
        if why:
            stats[f"left out: {why}"] += 1
            continue
        best = max(child, key=lambda f: ((f[4] or 0) * (f[5] or 0), -f[0]), default=None)
        others = [role.get(f[1]) for f in faces[mid] if role.get(f[1]) != "child"]
        company = [p for p in PARENTS if p in others] + (["others"] if any(o not in PARENTS for o in others) else [])
        pool.append(dict(id=mid, path=path, live=kind == "live", live_path=live_path, taken=taken, month=month, dup=group,
                         proxy=proxy, star=star, face=best[0] if best else None, box=best[2:6] if best else None,
                         thumb=best[6] if best else None, w=w, h=h, company=company, no_ai="no_ai" in mine))
    stats["pool"] = len(pool)
    return pool, stats


def pick(rows, size, per_day, per_minute, family, live, floor):
    """Choose from one month's rows (each has score, day, minute, dup, family, live, star).

    Stars always go in. Then the best family and live stills fill their quotas, then the best of the rest.
    One per dup_group, at most per_minute per minute and per_day per day. Returns rows, best first."""
    chosen, days, minutes, dups = {}, Counter(), Counter(), set()

    def add(r, why):
        chosen[r["id"]] = {**r, "why": why}
        days[r["taken"][:10]] += 1
        minutes[r["taken"][:16]] += 1
        if r["dup"] is not None:
            dups.add(r["dup"])

    order = sorted(rows, key=lambda r: (-(r["score"] or 0), r["id"]))
    for r in order:
        if r["star"]:
            add(r, "star")
    usable = [r for r in order if r["score"] is not None and r["score"] >= floor]
    for why, want, test in (("family", family, lambda r: r["family"]), ("live", live, lambda r: r["live"]), ("best", size, lambda r: True)):
        for r in usable:
            if len(chosen) >= size or sum(map(test, chosen.values())) >= want:
                break
            if (r["id"] not in chosen and test(r) and r["dup"] not in dups and days[r["taken"][:10]] < per_day
                    and minutes[r["taken"][:16]] < per_minute):
                add(r, why)
    return sorted(chosen.values(), key=lambda r: (not r["star"], -(r["score"] or 0), r["id"]))


def one_per_shot(rows):
    """Keep one row per dup_group over all months: every star, else the best row of the earliest month.
    A later date in the same group is usually a re-saved copy."""
    groups = defaultdict(list)
    for r in rows:
        groups[("group", r["dup"]) if r["dup"] is not None else ("single", r["id"])].append(r)
    out = []
    for rs in groups.values():
        out += [r for r in rs if r["star"]] or [min(rs, key=lambda r: (r["score"] is None, r["month"], -(r["score"] or 0), r["id"]))]
    return sorted(out, key=lambda r: r["id"])


def by_month(rows):
    out = defaultdict(list)
    for r in rows:
        out[r["month"]].append(r)
    return sorted(out.items())


def looks(db, view) -> dict[int, dict]:
    keys = ("found", "det", "sharp", "frontal", "roll", "luma", "eyes")
    return {r[0]: dict(zip(keys, r[1:])) for r in db.execute(
        f"SELECT face_id, {', '.join(keys)} FROM p_face_look WHERE view=? AND scorer=?", (view, SCORER))}


def face_dims(r, long_edge=facelib.LONG_EDGE):
    """(share of the short side, face width in px on a 2048 px copy). Stills without a stored size use the proxy."""
    w, h = r["w"], r["h"]
    if not w or not h:
        w, h = Image.open(gfdb.GF_DATA / r["proxy"]).size if r["proxy"] else (3, 4)
    k = min(1.0, long_edge / max(w, h))
    return r["box"][3] * h / min(w, h), r["box"][2] * w * k


def score_rows(pool, seen) -> None:
    """Set r['score'] and r['parts'] from the measurements in `seen`; None where the face was not found."""
    usable = [seen[r["face"]]["sharp"] for r in pool if seen.get(r["face"], {}).get("found")]
    span = sharp_range(usable) if usable else (0.0, 1.0)
    for r in pool:
        m = seen.get(r["face"])
        r["score"], r["parts"] = None, None
        if m and m["found"]:
            q = quality(m, span)
            size = size_part(*face_dims(r))
            r["parts"] = dict(q, size=size)
            r["score"] = round(total(q, size, r["live"]), 4)


def lapse_picks(rows) -> list[dict]:
    """Up to LAPSE_PER_MONTH sharp frontal stills of one month, best first, each from another day."""
    good = [r for r in rows if r["score"] is not None and r["parts"]["frontal"] >= 0.6 and r["parts"]["upright"] >= 0.8
            and r["parts"]["sharp"] >= 0.35 and face_dims(r)[1] >= 120]
    good.sort(key=lambda r: (-(r["parts"]["frontal"] + r["parts"]["sharp"] + r["parts"]["size"]), r["id"]))
    out, days, dups = [], set(), set()
    for r in good:
        if len(out) < LAPSE_PER_MONTH and r["taken"][:10] not in days and r["dup"] not in dups:
            out.append(r)
            days.add(r["taken"][:10])
            dups |= {r["dup"]} - {None}
    return out


def lapse(db, dry: bool) -> None:
    """Rebuild p_lapse without held-back stills. The order is the one `first` uses, so a pick that may stay does stay,
    and a held-back one gives way to the next good still of its month that has a proxy and eye points."""
    held, seen = held_back(db), looks(db, "proxy")
    exact = {f: json.loads(m)[:2] for f, m in db.execute("SELECT face_id, marks FROM p_face_emb WHERE model='auraface'")}
    pool, _ = load_pool(db)
    score_rows(pool, looks(db, "thumb"))
    eyes = {}
    for r in pool:
        points = exact.get(r["face"]) or json.loads(seen.get(r["face"], {}).get("eyes") or "null")
        if points and r["id"] not in held and r["proxy"] and (gfdb.GF_DATA / r["proxy"]).is_file():
            eyes[r["id"]] = json.dumps(points)
    before = defaultdict(set)
    for m, month in db.execute("SELECT media_id, age_month FROM p_lapse"):
        before[month].add(m)
    picks = {month: lapse_picks(rows) for month, rows in by_month(one_per_shot([r for r in pool if r["id"] in eyes]))}
    was, now = set().union(*before.values()), {r["id"] for rows in picks.values() for r in rows}
    print(f"face-lapse picks before: {len(was)}, of them held back: {sum(m in held for m in was)}; "
          f"after: {len(now)}, kept: {len(was & now)}, new: {len(now - was)}")
    for text, few in (("no pick", lambda n: n == 0), (f"fewer than {LAPSE_PER_MONTH} picks", lambda n: 0 < n < LAPSE_PER_MONTH)):
        months = [m for m in sorted({r["month"] for r in pool}) if few(len(picks.get(m, [])))]
        print(f"months with {text}: {', '.join(map(str, months)) or 'none'}")
    if dry:
        print("dry run, nothing written")
        return
    replace_rows(db, "p_lapse", [(r["id"], month, i, r["face"], eyes[r["id"]], "ready")
                                 for month, rows in picks.items() for i, r in enumerate(rows, 1)])


def first(db) -> None:
    pool, stats = load_pool(db)
    todo = measure(db, "thumb", [(r["face"], gfdb.GF_DATA / r["thumb"], None) for r in pool if r["thumb"]])
    stats["faces measured now"] = todo[0]
    seen = looks(db, "thumb")
    score_rows(pool, seen)
    for r in pool:
        r["family"] = any(p in r["company"] for p in PARENTS)
    stats["no first-pass score (face unclear in the crop)"] = sum(r["score"] is None for r in pool)
    short, lapse = [], []
    exact = {f: json.loads(m) for f, m in db.execute("SELECT face_id, marks FROM p_face_emb WHERE model='auraface'")}
    old = {m: (e, s) for m, e, s in db.execute("SELECT media_id, eyes, status FROM p_lapse WHERE status<>'pending'")}
    for month, rows in by_month(one_per_shot(pool)):
        chosen = pick(rows, **SHORTLIST)
        short += [(r["id"], month, i, r["score"], r["why"]) for i, r in enumerate(chosen, 1)]
        for i, r in enumerate(lapse_picks(rows), 1):
            if r["face"] in exact:
                eyes, status = json.dumps(exact[r["face"]][:2]), "ready"
            else:
                eyes, status = old.get(r["id"], (None, "pending"))
            lapse.append((r["id"], month, i, r["face"], eyes, status))
    replace_rows(db, "p_pool", [(r["id"], r["month"], r["face"], ",".join(r["company"]) or "alone", r["score"]) for r in pool])
    replace_rows(db, "p_shortlist", short)
    replace_rows(db, "p_lapse", lapse)
    stats["shortlisted"], stats["face-lapse picks"] = len(short), len(lapse)
    for k, n in stats.items():
        print(f"{k}: {n}")


def refined(db):
    """The pool members that have a proxy, scored from it."""
    pool, _ = load_pool(db)
    pool = [r for r in pool if r["proxy"] and (gfdb.GF_DATA / r["proxy"]).is_file()]
    for r in pool:
        r["family"] = any(p in r["company"] for p in PARENTS)
    score_rows(pool, looks(db, "proxy"))
    return pool


def refine(db) -> None:
    pool, _ = load_pool(db)
    ready = [r for r in pool if r["face"] and r["proxy"] and (gfdb.GF_DATA / r["proxy"]).is_file()]
    done = measure(db, "proxy", [(r["face"], gfdb.GF_DATA / r["proxy"], r["box"]) for r in ready])
    seen, rows = looks(db, "proxy"), []
    for r in refined(db):
        if r["score"] is not None:
            p = r["parts"]
            face_q = (p["frontal"] + p["det"] + p["light"] + p["upright"]) / 4
            rows.append((r["id"], round(p["sharp"], 4), round(face_q, 4), None, round(r["box"][2] * r["box"][3], 6), r["score"]))
    eyes = [(seen[f]["eyes"], "ready" if seen[f]["found"] else "not found", m)
            for m, f in db.execute("SELECT media_id, face_id FROM p_lapse WHERE status='pending'").fetchall() if f in seen]
    replace_rows(db, "scores", rows)
    db.execute("BEGIN IMMEDIATE")
    db.executemany("UPDATE p_lapse SET eyes=?, status=? WHERE media_id=?", eyes)
    db.execute("COMMIT")
    print(f"pool stills with a proxy: {len(ready)}, measured now: {done[0]}, scored: {len(rows)}, "
          f"face not found again: {len(ready) - len(rows)}, face-lapse eyes set: {len(eyes)}")


def ranks(v):
    order = np.argsort(np.argsort(v, kind="stable"), kind="stable")
    return order.astype(float)


def compare(db) -> None:
    before = dict(db.execute("SELECT media_id, first_score FROM p_pool"))
    rows = [dict(r, first=before.get(r["id"])) for r in refined(db)]
    both = [r for r in rows if r["first"] is not None and r["score"] is not None]
    print(f"stills with both scores: {len(both)}, rank correlation over all: "
          f"{np.corrcoef(ranks([r['first'] for r in both]), ranks([r['score'] for r in both]))[0, 1]:.2f}")
    print("\n| age month | stills with both scores | rank correlation | first-pass top 16 still in refined top 16 | refined top 16 inside first-pass top 40 |\n|---|---|---|---|---|")
    for month, rs in by_month(both):
        if len(rs) < 24:
            continue
        top = lambda k, n=16: {r["id"] for r in sorted(rs, key=lambda r: (-r[k], r["id"]))[:n]}
        c = np.corrcoef(ranks([r["first"] for r in rs]), ranks([r["score"] for r in rs]))[0, 1]
        print(f"| {month} | {len(rs)} | {c:.2f} | {len(top('first') & top('score'))} | {len(top('first', 40) & top('score'))} |")


def select(db, dry: bool) -> None:
    held = held_back(db)
    short = [m for m, in db.execute("SELECT media_id FROM p_shortlist")]
    print(f"shortlisted: {len(short)}, held back: {sum(m in held for m in short)}")
    for (reason, label), n in sorted(Counter(held[m] for m in short if m in held).items()):
        print(f"  {reason}{f', {label}' if label else ''}: {n}")
    everyone = refined(db)
    print(f"shortlisted without a proxy, so not selectable: {len(set(short) - {r['id'] for r in everyone})}")
    pool = [r for r in everyone if r["id"] not in held]
    stars = {r["id"] for r in load_pool(db)[0] if r["star"]} - {r["id"] for r in everyone}
    picked = {month: pick(rows, **CANDIDATES) for month, rows in by_month(one_per_shot(pool))}
    n = {m: len(rows) for m, rows in picked.items()}
    print(f"candidates: {sum(n.values())} stills in {sum(v > 0 for v in n.values())} age months; "
          f"starred stills without a proxy: {len(stars)}")
    print("\n| age month | stills with a proxy | held back | usable | good enough | candidates | live | with family |\n" + "|---" * 8 + "|")
    for month, rows in by_month(everyone):
        ok = [r for r in rows if r["id"] not in held]
        got = picked.get(month, [])
        print(f"| {month} | {len(rows)} | {len(rows) - len(ok)} | {len(ok)} | {sum((r['score'] or 0) >= CANDIDATES['floor'] for r in ok)} "
              f"| {len(got)} | {sum(r['live'] for r in got)} | {sum(r['family'] for r in got)} |")
    print("\n| chapter | candidates | live | with mom, dad or grandparent |\n|---|---|---|---|")
    for low, high in ((0, 11), (12, 23), (24, 35), (36, 50)):
        got = [r for m, rows in picked.items() if low <= m <= high for r in rows]
        print(f"| months {low}-{high} | {len(got)} | {sum(r['live'] for r in got)} | {sum(r['family'] for r in got)} |")
    if dry:
        print("\ndry run, nothing written")
        return
    out = [(r["id"], month, i) for month, rows in picked.items() for i, r in enumerate(rows, 1)]
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("DELETE FROM candidates WHERE clip_id IS NULL")  # clip rows belong to the video track
        db.executemany("INSERT INTO candidates (media_id, age_month, rank) VALUES (?,?,?)", out)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def main() -> None:
    db = open_db()
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step in ("select", "lapse"):
        {"select": select, "lapse": lapse}[step](db, "--dry-run" in sys.argv)
    elif step in ("first", "refine", "compare"):
        {"first": first, "refine": refine, "compare": compare}[step](db)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
