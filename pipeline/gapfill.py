"""Find faces in the stills QuMagie never scanned and join them to its groups. Everything is local.

  gapfill.py proxies    decode the gap stills from NAS_ROOT into $GF_DATA/proxies
  gapfill.py detect     faces, crops and embeddings from those proxies
  gapfill.py refs       embeddings of known QuMagie faces: references and a hold-out set
  gapfill.py thumbs     the same from QuMagie's thumbnails, for photos that could not be read
  gapfill.py evaluate   precision and recall of the matching on the hold-out set
  gapfill.py assign     group the local faces and recount the groups

Every step skips finished work, so a re-run only handles what is new.
"""
import json
import random
import sqlite3
import sys
import time
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from PIL import Image
from sklearn.cluster import AgglomerativeClustering

import facelib
import gfdb

LOCAL = gfdb.LOCAL_GROUP_BASE
MIN_SCORE = 0.75
PRIVATE = """
CREATE TABLE IF NOT EXISTS p_gap (          -- one row per still this step handled
  media_id INTEGER PRIMARY KEY, status TEXT NOT NULL, detector TEXT, faces INTEGER);
CREATE TABLE IF NOT EXISTS p_face_emb (     -- embeddings of local faces
  face_id INTEGER, model TEXT, det_score REAL, marks TEXT, emb BLOB, PRIMARY KEY (face_id, model));
CREATE TABLE IF NOT EXISTS p_ref (          -- QuMagie faces found again by the local detector
  face_id INTEGER, model TEXT, split TEXT NOT NULL, status TEXT NOT NULL, iou REAL, det_score REAL, emb BLOB,
  source TEXT NOT NULL DEFAULT 'photo',     -- 'thumb': from QuMagie's thumbnail, the photo was unreachable
  PRIMARY KEY (face_id, model));
"""


def open_db() -> sqlite3.Connection:
    db = gfdb.connect()
    db.executescript(PRIVATE)
    if "source" not in [c[1] for c in db.execute("PRAGMA table_info(p_ref)")]:
        db.execute("ALTER TABLE p_ref ADD COLUMN source TEXT NOT NULL DEFAULT 'photo'")
    return db


def case_twins(db) -> set[str]:
    """Paths that differ from another file only in letter case. SMB on macOS can open the wrong one."""
    paths = [p for p, in db.execute("SELECT path FROM media UNION ALL SELECT live_video_path FROM media "
                                    "WHERE live_video_path IS NOT NULL")]
    seen = Counter(p.casefold() for p in paths)
    return {p for p in paths if seen[p.casefold()] > 1}


def targets(db) -> list[tuple[int, str]]:
    """Stills QuMagie never scanned and that have no scanned twin (p_unscanned comes from the export)."""
    return db.execute("""SELECT id, path FROM media WHERE id IN (SELECT media_id FROM p_unscanned) ORDER BY id""").fetchall()


def in_batches(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def write(db, statements) -> None:
    """One short transaction, so the review page never waits long."""
    db.execute("BEGIN IMMEDIATE")
    try:
        for sql, rows in statements:
            db.executemany(sql, rows)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def proxies(db, budget_s: float) -> None:
    out = gfdb.GF_DATA / "proxies"
    out.mkdir(exist_ok=True)
    if not (gfdb.NAS_ROOT / "pictures").is_dir():
        raise SystemExit("NAS_ROOT is not mounted")
    unsafe = case_twins(db)
    done = {m for m, in db.execute("SELECT id FROM media WHERE proxy_path IS NOT NULL")}
    todo = [t for t in targets(db) if t[0] not in done]
    start, stats = time.time(), Counter()

    def make(item):
        mid, path = item
        if path in unsafe:
            return mid, "skipped: letter-case twin"
        try:
            im = facelib.load_upright((gfdb.NAS_ROOT / path).read_bytes())
        except (OSError, ValueError, SyntaxError, EOFError) as e:
            return mid, f"failed: {type(e).__name__}"
        tmp = out / f".{mid}.tmp"
        im.save(tmp, "JPEG", quality=92, subsampling=0)
        tmp.rename(out / f"{mid}.jpg")
        return mid, "proxy"

    with ThreadPoolExecutor(8) as pool:
        for batch in in_batches(todo, 64):
            if time.time() - start > budget_s:
                break
            res = list(pool.map(make, batch))
            stats.update(s for _, s in res)
            write(db, [("INSERT INTO p_gap (media_id, status) VALUES (?,?) ON CONFLICT(media_id) DO UPDATE SET status=excluded.status", res),
                       ("UPDATE media SET proxy_path=? WHERE id=?", [(f"proxies/{m}.jpg", m) for m, s in res if s == "proxy"])])
    left = len(todo) - sum(stats.values())
    print(f"proxies: {dict(stats)}, already done {len(done)}, left {left}, {time.time() - start:.0f}s")


def detect(db, budget_s: float) -> None:
    crops = gfdb.GF_DATA / "local-faces"
    crops.mkdir(exist_ok=True)
    todo = db.execute("""SELECT m.id, m.proxy_path FROM media m JOIN p_gap g ON g.media_id=m.id
                         WHERE g.status='proxy' AND g.detector IS NOT ? ORDER BY m.id""", (facelib.DETECTOR,)).fetchall()
    embedders = [facelib.Embedder(n) for n in facelib.EMBEDDERS]
    start, n_img, n_face = time.time(), 0, 0

    def find(item):
        im = Image.open(gfdb.GF_DATA / item[1]).convert("RGB")
        rgb = np.asarray(im)
        return im, [(f, facelib.align(rgb, f.marks)) for f in facelib.detect(rgb, MIN_SCORE)]

    with ThreadPoolExecutor(8) as pool:
        for batch in in_batches(todo, 64):
            if time.time() - start > budget_s:
                break
            found = list(pool.map(find, batch))
            embs = {e.name: e([a for _, fs in found for _, a in fs]) for e in embedders}
            next_id = max(LOCAL, (db.execute("SELECT max(id) FROM faces").fetchone()[0] or 0) + 1)
            faces, rows, k = [], [], 0
            for (mid, _), (im, fs) in zip(batch, found):
                for f, _ in fs:
                    fid = next_id + k
                    x, y, w, h = f.box
                    facelib.crop_thumb(im, f.box).save(crops / f"{fid}.jpg", "JPEG", quality=90)
                    faces.append((fid, mid, x / im.width, y / im.height, w / im.width, h / im.height, f"local-faces/{fid}.jpg"))
                    marks = json.dumps([[round(float(a) / im.width, 5), round(float(b) / im.height, 5)] for a, b in f.marks])
                    rows += [(fid, name, f.score, marks, e[k].tobytes()) for name, e in embs.items()]
                    k += 1
            write(db, [("INSERT INTO faces (id, media_id, x, y, w, h, thumb_path, source) VALUES (?,?,?,?,?,?,?,'local')", faces),
                       ("INSERT INTO p_face_emb VALUES (?,?,?,?,?)", rows),
                       ("UPDATE p_gap SET detector=?, faces=? WHERE media_id=?",
                        [(facelib.DETECTOR, len(fs), mid) for (mid, _), (_, fs) in zip(batch, found)])])
            n_img, n_face = n_img + len(batch), n_face + k
    print(f"detect: {n_img} stills, {n_face} faces, left {len(todo) - n_img}, {time.time() - start:.0f}s")


# --- references and hold-out -------------------------------------------------------------------

MIN_GROUP_MEDIA, MAX_REFS, HOLDOUT_SHARE = 30, 150, 0.35


def day_split(taken_at: str) -> str:
    """Whole days go to one side, so a hold-out face never has a burst neighbour among the references."""
    return "holdout" if zlib.crc32(taken_at[:10].encode()) % 1000 < HOLDOUT_SHARE * 1000 else "ref"


def spread(rows, limit, key):
    """Up to `limit` rows, taken evenly over key(row)."""
    rng, buckets = random.Random(7), defaultdict(list)
    for r in rows:
        buckets[key(r)].append(r)
    for b in buckets.values():
        rng.shuffle(b)
    out = []
    while len(out) < limit and any(buckets.values()):
        for k in sorted(buckets):
            if buckets[k] and len(out) < limit:
                out.append(buckets[k].pop())
    return out


def pick_known(db) -> list[tuple]:
    """(face_id, split) for the references and the hold-out set. Uses QuMagie faces only."""
    rows = db.execute("""SELECT f.id, f.group_id, m.taken_at, m.path FROM faces f JOIN media m ON m.id=f.media_id
                         WHERE f.source='qumagie' ORDER BY f.id""").fetchall()
    unsafe = case_twins(db)
    groups, media = defaultdict(list), defaultdict(set)
    for r in rows:
        media[r[1]].add(r[3])
        if r[3] not in unsafe:
            groups[r[1]].append(r)
    size = {g: len(s) for g, s in media.items()}
    newest = max((r[2][:4] for r in rows), default="")
    top = sorted(size, key=lambda g: (-size[g], g))[:10]
    picked = []
    for g in groups:
        if size[g] < MIN_GROUP_MEDIA:
            continue
        side = defaultdict(list)
        for r in groups[g]:
            side[day_split(r[2])].append(r)
        picked += [(r[0], "ref") for r in spread(side["ref"], MAX_REFS, lambda r: r[2][:7])]
        if g in top:
            recent = [r for r in side["holdout"] if r[2] >= newest]
            older = [r for r in side["holdout"] if r[2] < newest]
            picked += [(r[0], "holdout") for r in spread(recent, 200, lambda r: r[2][:7]) + spread(older, 200, lambda r: r[2][:7])]
    # People without references: they must not be pulled into a large group.
    small = [r for g in groups if size[g] < MIN_GROUP_MEDIA for r in groups[g] if day_split(r[2]) == "holdout"]
    picked += [(r[0], "outsider") for r in spread(small, 400, lambda r: r[2][:4])]
    return picked


def refs(db, budget_s: float) -> None:
    if not (gfdb.NAS_ROOT / "pictures").is_dir():
        raise SystemExit("NAS_ROOT is not mounted")
    # Photos that could not be read are tried again; so are faces that only have a thumbnail embedding.
    have = {f for f, in db.execute("SELECT face_id FROM p_ref WHERE source='photo' AND status NOT LIKE 'unreadable%'")}
    todo = [p for p in pick_known(db) if p[0] not in have]
    info = {r[0]: r[1:] for r in db.execute("SELECT f.id, m.path, f.x, f.y, f.w, f.h, f.media_id FROM faces f JOIN media m ON m.id=f.media_id WHERE f.source='qumagie'")}
    per_media = defaultdict(list)
    for fid, v in info.items():
        per_media[v[5]].append(v[1:5])
    jobs = defaultdict(list)
    for fid, split in todo:
        jobs[info[fid][0]].append((fid, split))
    embedders = [facelib.Embedder(n) for n in facelib.EMBEDDERS]
    start, stats = time.time(), Counter()

    def find(job):
        path, wanted = job
        try:
            rgb = np.asarray(facelib.load_upright((gfdb.NAS_ROOT / path).read_bytes()))
        except (OSError, ValueError, SyntaxError) as e:
            if not (gfdb.NAS_ROOT / "pictures").is_dir():
                raise SystemExit("NAS_ROOT went away; run the step again when it is back")
            return [(fid, split, f"unreadable: {type(e).__name__}", None, None, None) for fid, split in wanted]
        h, w = rgb.shape[:2]
        found, out = facelib.detect(rgb, MIN_SCORE, min_px=16), []
        for fid, split in wanted:
            x, y, bw, bh = info[fid][1:5]
            box = (x * w, y * h, bw * w, bh * h)
            overlaps = sorted(((facelib.iou(box, f.box), i) for i, f in enumerate(found)), reverse=True)
            if not overlaps or overlaps[0][0] == 0:
                out.append((fid, split, "not found", None, None, None))
            elif overlaps[0][0] < 0.4 or (len(overlaps) > 1 and overlaps[1][0] > 0.15):
                out.append((fid, split, "ambiguous", overlaps[0][0], None, None))
            else:
                f = found[overlaps[0][1]]
                out.append((fid, split, "ok", overlaps[0][0], f.score, facelib.align(rgb, f.marks)))
        return out

    with ThreadPoolExecutor(8) as pool:
        for batch in in_batches(sorted(jobs.items()), 64):
            if time.time() - start > budget_s:
                break
            res = [r for rs in pool.map(find, batch) for r in rs]
            ok = [r for r in res if r[2] == "ok"]
            embs = {e.name: dict(zip((r[0] for r in ok), e([r[5] for r in ok]))) for e in embedders}
            write(db, [("INSERT OR REPLACE INTO p_ref VALUES (?,?,?,?,?,?,?,'photo')", [
                (fid, name, split, status, o, s, embs[name][fid].tobytes() if status == "ok" else None)
                for fid, split, status, o, s, _ in res for name in embs])])
            stats.update(r[1] + " " + r[2] for r in res)
    print(f"refs: {dict(sorted(stats.items()))}, left {len(todo) - sum(stats.values())}, {time.time() - start:.0f}s")


def thumb_face(path):
    """Aligned face from a QuMagie thumbnail, or None when the detector does not see one centred face."""
    im = np.asarray(Image.open(path).convert("RGB"))
    pad = im.shape[1] // 2
    rgb = cv2.copyMakeBorder(im, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    h, w = rgb.shape[:2]
    faces = [f for f in facelib.detect(rgb, 0.6, (512,), 40)
             if abs(f.box[0] + f.box[2] / 2 - w / 2) < 0.2 * im.shape[1] and abs(f.box[1] + f.box[3] / 2 - h / 2) < 0.2 * im.shape[0]]
    return (faces[0].score, facelib.align(rgb, faces[0].marks)) if len(faces) == 1 else None


def thumbs(db, _budget) -> None:
    embedders = [facelib.Embedder(n) for n in facelib.EMBEDDERS]

    def embed(ids):
        with ThreadPoolExecutor(8) as pool:
            found = list(pool.map(lambda i: thumb_face(gfdb.GF_DATA / f"qumagie/facedata/FaceThumb_{i}.jpg"), ids))
        ok = [(i, f) for i, f in zip(ids, found) if f]
        return ok, {e.name: e([f[1] for _, f in ok]) for e in embedders}

    # How close is a thumbnail embedding to the one from the photo of the same face?
    both = db.execute("SELECT face_id, emb FROM p_ref WHERE model='auraface' AND source='photo' AND status='ok' ORDER BY face_id").fetchall()
    both = random.Random(5).sample(both, min(600, len(both)))
    ok, embs = embed([r[0] for r in both])
    photo = {i: np.frombuffer(e, np.float32) for i, e in both}
    same = np.array([photo[i] @ v for (i, _), v in zip(ok, embs["auraface"])])
    print(f"check: {len(ok)} of {len(both)} thumbnails usable, similarity to the photo embedding "
          f"p5/p50/p95 {np.percentile(same, [5, 50, 95]).round(3).tolist()}")

    todo = db.execute("SELECT DISTINCT face_id, split FROM p_ref WHERE status LIKE 'unreadable%' ORDER BY face_id").fetchall()
    ok, embs = embed([r[0] for r in todo])
    split = dict(todo)
    write(db, [("INSERT OR REPLACE INTO p_ref VALUES (?,?,?,'ok',NULL,?,?,'thumb')", [
        (i, name, split[i], f[0], e[k].tobytes()) for name, e in embs.items() for k, (i, f) in enumerate(ok)])])
    print(f"thumbs: {len(ok)} of {len(todo)} unreadable faces filled")


# --- matching -----------------------------------------------------------------------------------

MODEL = "auraface"
TOP_K = 5                       # a score is the mean similarity of the 5 closest reference faces
THRESHOLD, MARGIN = 0.54, 0.12  # chosen with `evaluate` on one library; run it on yours
CLUSTER_SIM, CLUSTER_MIN = 0.50, 5
ONE_PERSON = ("child", "mom", "dad")  # roles that stand for one person; other roles cover several people


def people(db) -> dict[int, str]:
    """group id -> person. QuMagie split one person over many groups; the owner's roles join them again.
    Reads group_decisions and never writes it. Groups without such a role count as their own person."""
    role = dict(db.execute("SELECT group_id, role FROM group_decisions"))
    return {g: role[g] if role.get(g) in ONE_PERSON else f"group {g}" for g, in db.execute("SELECT id FROM face_groups")}


def load_refs(db, model, split):
    rows = db.execute("""SELECT r.face_id, f.group_id, m.taken_at, r.emb, f.media_id FROM p_ref r JOIN faces f ON f.id=r.face_id
        JOIN media m ON m.id=f.media_id WHERE r.model=? AND r.split=? AND r.status='ok' ORDER BY r.face_id""", (model, split)).fetchall()
    emb = np.stack([np.frombuffer(r[3], np.float32) for r in rows]) if rows else np.zeros((0, 1), np.float32)
    return rows, emb


def top_mean(sims, labels, k):
    """(names, matrix): for every row the mean of its k best similarities per label."""
    names = sorted(set(labels))
    labels = np.array(labels)
    return names, np.stack([np.sort(sims[:, labels == n], axis=1)[:, -k:].mean(axis=1) for n in names], axis=1)


def match(emb, ref_emb, ref_groups, person, k=TOP_K):
    """For each face: (nearest person, score, lead over the next person, nearest group of that person)."""
    sims = emb @ ref_emb.T
    names, by_person = top_mean(sims, [person[g] for g in ref_groups], k)
    groups, by_group = top_mean(sims, ref_groups, k)
    order = np.argsort(-by_person, axis=1, kind="stable")
    rows = np.arange(len(emb))
    score = by_person[rows, order[:, 0]]
    lead = score - by_person[rows, order[:, 1]] if len(names) > 1 else np.ones(len(emb))
    who = [names[i] for i in order[:, 0]]
    owner = np.array([person[g] for g in groups])
    near = np.where(owner[None, :] == np.array(who)[:, None], by_group, -2).argmax(axis=1)
    return np.array(who), score, lead, np.array(groups)[near]


def evaluate(db, _budget) -> None:
    person = people(db)
    decided = {g for g, in db.execute("SELECT group_id FROM group_decisions")}
    top = [g for g, in db.execute("SELECT group_id FROM faces WHERE source='qumagie' GROUP BY 1 "
                                  "ORDER BY count(DISTINCT media_id) DESC, 1 LIMIT 10")]
    rate = lambda a, b: f"{a / b:.3f}" if b else "-"
    for model in (MODEL, *[m for m in facelib.EMBEDDERS if m != MODEL]):
        ref, ref_emb = load_refs(db, model, "ref")
        hold, hold_emb = load_refs(db, model, "holdout")
        out, out_emb = load_refs(db, model, "outsider")
        asked = hold + out
        group = np.array([r[1] for r in asked])
        who = np.array([person[g] for g in group])
        unknown = np.array([g not in decided for g in group])
        newest = max((r[2][:4] for r in asked), default="")
        now = np.array([r[2] >= newest for r in asked])
        got, score, lead, near = match(np.concatenate([hold_emb, out_emb]), ref_emb, [r[1] for r in ref], person)
        print(f"\n## {model}: {len(ref)} references in {len({r[1] for r in ref})} groups; {len(hold)} hold-out faces from the ten "
              f"largest groups, {int(now[:len(hold)].sum())} of {newest}; {len(out)} faces from groups without references")
        head = f"| threshold | margin | child precision | child recall | {newest} precision | {newest} recall | taken as child: other person | taken as child: unmarked group |"
        print("\n" + head + "\n" + "|---" * 8 + "|")
        child = who == "child"
        for t, m in [(t, MARGIN) for t in (0.40, 0.44, 0.48, 0.50, 0.52, 0.54, 0.56, 0.60, 0.64, 0.70)] + [(THRESHOLD, m) for m in (0.0, 0.05, 0.2)]:
            said = (got == "child") & (score >= t) & (lead >= m)
            print(f"| {t:.2f} | {m:.2f} | {rate((said & child).sum(), said.sum())} | {rate((said & child).sum(), child.sum())} "
                  f"| {rate((said & child & now).sum(), (said & now).sum())} | {rate((said & child & now).sum(), (child & now).sum())} "
                  f"| {(said & ~child & ~unknown).sum()} | {(said & ~child & unknown).sum()} |")
        sure = (score >= THRESHOLD) & (lead >= MARGIN)
        half = np.array([zlib.crc32(b"half" + r[2][:10].encode()) % 2 for r in asked])
        print("two halves by day, child precision/recall:", [
            (rate((sure & (got == "child") & child & (half == h)).sum(), (sure & (got == "child") & (half == h)).sum()),
             rate((sure & (got == "child") & child & (half == h)).sum(), (child & (half == h)).sum())) for h in (0, 1)])
        if model != MODEL:
            continue
        print(f"\n| group | person | faces | right person P | right person R | exact group P | exact group R | faces {newest} | {newest} person P | {newest} person R |\n" + "|---" * 10 + "|")
        for g in top:
            mine, given = group == g, sure & (near == g)
            print(f"| {g} | {person[g]} | {mine.sum()} | {rate((given & (who == person[g])).sum(), given.sum())} "
                  f"| {rate((mine & sure & (got == who)).sum(), mine.sum())} | {rate((given & mine).sum(), given.sum())} "
                  f"| {rate((given & mine).sum(), mine.sum())} | {(mine & now).sum()} "
                  f"| {rate((given & now & (who == person[g])).sum(), (given & now).sum())} | {rate((mine & now & sure & (got == who)).sum(), (mine & now).sum())} |")
        print("\n| cluster similarity | clusters | faces in clusters | share with the cluster's main person |\n" + "|---" * 4 + "|")
        for t in (0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65):
            lab = cluster(hold_emb, t, CLUSTER_MIN)
            main = sum(Counter(who[:len(hold)][lab == l]).most_common(1)[0][1] for l in set(lab.tolist()) - {-1})
            print(f"| {t:.2f} | {len(set(lab.tolist()) - {-1})} | {(lab >= 0).sum()} | {rate(main, (lab >= 0).sum())} |")


def cluster(emb, min_sim, min_size) -> np.ndarray:
    """Average-link clusters over cosine similarity; -1 where the cluster is smaller than min_size."""
    if len(emb) < 2:
        return np.full(len(emb), -1)
    labels = AgglomerativeClustering(n_clusters=None, distance_threshold=1 - min_sim, metric="cosine",
                                     linkage="average").fit_predict(emb)
    size = Counter(labels.tolist())
    return np.array([l if size[l] >= min_size else -1 for l in labels.tolist()])


def keep_group_ids(labels, previous, next_id) -> dict[int, int]:
    """cluster label -> group id. A cluster keeps the id most of its faces had before, so a role the
    owner gave a local group stays with the same people after a re-run."""
    overlap = Counter((l, p) for l, p in zip(labels, previous) if l >= 0 and p is not None and p >= LOCAL)
    ids, used = {}, set()
    for (l, p), _ in sorted(overlap.items(), key=lambda kv: (-kv[1], kv[0])):
        if l not in ids and p not in used:
            ids[l] = p
            used.add(p)
    for l in dict.fromkeys(l for l in labels if l >= 0):
        if l not in ids:
            ids[l] = next_id
            next_id += 1
    return ids


def assign(db, _budget) -> None:
    rows = db.execute("""SELECT f.id, f.group_id, e.emb, e.det_score * f.w * f.h FROM faces f JOIN p_face_emb e ON e.face_id=f.id
                         WHERE f.source='local' AND e.model=? ORDER BY f.id""", (MODEL,)).fetchall()
    emb = np.stack([np.frombuffer(r[2], np.float32) for r in rows])
    ref, ref_emb = load_refs(db, MODEL, "ref")
    _, best, lead, got = match(emb, ref_emb, [r[1] for r in ref], people(db))
    sure = (best >= THRESHOLD) & (lead >= MARGIN)
    rest = np.flatnonzero(~sure)
    labels = cluster(emb[rest], CLUSTER_SIM, CLUSTER_MIN).tolist()
    top_id = db.execute("SELECT max(LOCAL_ID) FROM (SELECT max(id) LOCAL_ID FROM face_groups UNION ALL "
                        "SELECT max(group_id) FROM group_decisions)").fetchone()[0] or 0
    ids = keep_group_ids(labels, [rows[i][1] for i in rest], max(LOCAL, top_id + 1))
    group = [int(g) if s else None for g, s in zip(got, sure)]
    for i, l in zip(rest, labels):
        group[i] = ids.get(l)
    cover = {}
    for r, g in zip(rows, group):
        if g is not None and g >= LOCAL and r[3] > cover.get(g, (0, 0))[0]:
            cover[g] = (r[3], r[0])
    changed = [(g, r[0]) for r, g in zip(rows, group) if g != r[1]]
    db.execute("BEGIN IMMEDIATE")
    try:
        db.executemany("INSERT INTO face_groups (id, face_count, media_count, cover_face_id) VALUES (?,0,0,?) "
                       "ON CONFLICT(id) DO UPDATE SET cover_face_id=excluded.cover_face_id",
                       [(g, f) for g, (_, f) in sorted(cover.items())])
        db.executemany("UPDATE faces SET group_id=? WHERE id=?", changed)
        gfdb.recount_groups(db)
        db.execute("DELETE FROM face_groups WHERE face_count=0 AND id>=? AND id NOT IN (SELECT group_id FROM group_decisions)", (LOCAL,))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    print(f"assign: {len(rows)} local faces, {int(sure.sum())} joined {len(set(got[sure].tolist()))} QuMagie groups, "
          f"{sum(l >= 0 for l in labels)} in {len(ids)} local groups, {group.count(None)} ungrouped, {len(changed)} changed")


def main() -> None:
    db = open_db()
    budget = float(sys.argv[2]) if len(sys.argv) > 2 else 1e9
    {"proxies": proxies, "detect": detect, "refs": refs, "thumbs": thumbs, "evaluate": evaluate, "assign": assign}[sys.argv[1]](db, budget)


if __name__ == "__main__":
    main()
