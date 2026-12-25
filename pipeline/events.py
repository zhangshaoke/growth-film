"""A second set of contact sheets for what the monthly quota thins out: birthdays, big days, group pictures, and the
time before the birth.

  events.py plan [--again]      pools into p_event_pool, with what has to be fetched (no NAS). A pool that is planned stays
                                as it is unless --again is given, because its proxies count as here already once fetched
  events.py fetch [birthday]    proxies for the pools, birthdays first (needs the NAS; two reads at a time)
  (then: sensitive.py run --all, so that every new proxy has a verdict)
  events.py rank                faces, sharpness and SigLIP 2 features of the pools into p_event_look (.venv-sensitive)
  events.py check [all]         documents and empty scenes among the pools without a required child's face, into p_event_check
                                (.venv-sensitive); `all` also checks every other still that is on a sheet
  events.py select              picks into p_event_pick (--dry-run prints the counts only)
  events.py sheets [N ...]      $GF_DATA/sheets/event-NNN.jpg and event-index.tsv; with numbers only those pages. A pick that may
                                no longer be shown leaves its cell blank, so every other label stays with its picture
  events.py motion              Live motion of the picks into $GF_DATA/motion/, ids into live-ids-events.txt (needs the NAS)

It never touches candidates, p_lapse, sheet-NNN.jpg or index.tsv. What may be shown is decided by score.held_back().
"""
import json
import math
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

import facelib
import fetch
import gfdb
import score
import sheets
from gapfill import case_twins

BEFORE, AFTER = 3, 16            # days around a birthday, both ends included
BIG_DAYS, PER_QUARTER = 24, 3
MONTHS_BEFORE, ALBUM = 10, gfdb.ALBUM_FOLDER + "/"
OTHER_PX = 80                    # width of a face that counts in a group picture, on a 2048 px copy
FETCH = dict(birthday=125, bigday=10, group=160, album=75, before=85)  # new proxies per birthday, per big day, and for the rest
MAX_STILLS, MAX_BYTES = 900, 4e9
PICKS = dict(birthday=40, bigday=6, group=60, before=40)
PER_DAY = dict(birthday=16, bigday=6, group=3, before=14)
ON_THE_DAY = 4
SAME = 0.93                      # two stills of one day this alike count as the same picture
LOOK = "events-1"                # change when a measurement or a prompt changes
MAX_CHARS, MAX_DIGITS = 15, 6     # printed text in a still that may be shown stays below both
MAX_DOC, MAX_BLUR, MIN_SCENE = 0.10, 0.50, 0.50
CHECK = "check-1"                # the same for `check`
READS = 2

PRIVATE = """
CREATE TABLE IF NOT EXISTS p_event_pool (   -- event: 'B1'..'B4', 'D01'..'D24', 'G', 'P'; a still can be in G and one other
  media_id INTEGER NOT NULL, event TEXT NOT NULL, day TEXT NOT NULL,
  fresh INTEGER NOT NULL,                    -- 1 = had no proxy when it was planned
  PRIMARY KEY (media_id, event));
CREATE TABLE IF NOT EXISTS p_event_look (   -- faces: [[det, sharp, frontal, roll, luma, width px, is the child], ...]
  media_id INTEGER PRIMARY KEY, look TEXT NOT NULL, party REAL NOT NULL, couple REAL NOT NULL, sharp REAL NOT NULL, luma REAL NOT NULL,
  faces TEXT NOT NULL, feature BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS p_event_check (  -- chars, digits: how much printed text there is; the text itself is never kept
  media_id INTEGER PRIMARY KEY, look TEXT NOT NULL, chars INTEGER NOT NULL, digits INTEGER NOT NULL,
  doc REAL NOT NULL, scene REAL NOT NULL, blur REAL NOT NULL);
CREATE TABLE IF NOT EXISTS p_event_pick (
  media_id INTEGER PRIMARY KEY, event TEXT NOT NULL, rank INTEGER NOT NULL, score REAL NOT NULL, sheet TEXT, sheet_cell TEXT);
"""
PARTY = ["a birthday cake", "a birthday cake with candles", "a child blowing out birthday candles", "a birthday party",
         "balloons and party decorations", "a child opening a gift", "wrapped presents", "a child wearing a party hat",
         "a family gathering around a table", "a large family posing together", "people singing happy birthday"]
COUPLE = ["a wedding photo", "a bride and groom", "a couple posing together", "a pregnant woman", "a maternity photo",
          "a couple expecting a baby", "a man touching the belly of a pregnant woman", "a portrait of a couple", "a couple taking a selfie"]
DOCUMENT = ["an identity card", "a passport", "a bank card", "a certificate", "a household register booklet", "a printed form",
            "a contract on paper", "a medical report", "an ultrasound image", "a ticket", "a receipt", "a screenshot of a chat",
            "a screenshot of an app", "a page of printed text", "a sheet of paper with writing", "a photo of a document",
            "a hand holding a card with text", "a computer screen with text", "a medicine label"]
SCENE = ["people", "a child", "a family", "a birthday cake", "candles", "balloons", "food on a table", "a meal", "toys",
         "a decorated room", "party decorations", "a gift"]
EMPTY = ["an empty floor", "an empty room", "a street without people", "a road", "a building", "a product", "a package in a box",
         "a wall", "a car", "furniture", "an appliance", "a landscape", "the sky", "a dark picture"]
BLURRED = ["a blurry photo", "an out of focus picture", "a picture with motion blur", "an accidental photo"]
ORDER = "BDGP"
NAMES = dict(D="bigday", G="group", P="before")
ORDINARY = ["a portrait of a child", "a child playing with toys", "a child at home", "a child in a park", "a playground",
            "a street in a city", "a living room", "a bedroom", "a child eating at a table", "a plate of food", "a landscape",
            "a child in a car seat", "a shopping mall", "a classroom", "a selfie", "a screenshot or document", "an animal",
            "a close-up of an object", "a blurry photo", "a building"]


def open_db():
    db = score.open_db()
    db.executescript(PRIVATE)
    return db


# --- pools ---------------------------------------------------------------------------------------

def windows(birthday: date, years=4) -> dict[str, tuple[str, str]]:
    """'B1' -> (first day, last day), both included."""
    out = {}
    for n in range(1, years + 1):
        d = birthday.replace(year=birthday.year + n)
        out[f"B{n}"] = ((d - timedelta(BEFORE)).isoformat(), (d + timedelta(AFTER)).isoformat())
    return out


def quarter(day: str) -> str:
    return f"{day[:4]}-{(int(day[5:7]) - 1) // 3}"


def one_per_group(rows) -> list[dict]:
    """Per similar group the live still, then the better first-pass score. In order of time."""
    best = {}
    for r in sorted(rows, key=lambda r: (not r["live"], -(r["score"] or 0), r["id"])):
        best.setdefault(("group", r["dup"]) if r["dup"] is not None else ("single", r["id"]), r)
    return sorted(best.values(), key=lambda r: (r["taken"], r["id"]))


def share_out(sizes: dict, total: int) -> dict:
    """Split `total` over the keys by the square root of their size, so that a huge day does not take everything."""
    got = dict.fromkeys(sizes, 0)
    for _ in range(min(total, sum(sizes.values()))):
        k = max((k for k in sizes if got[k] < sizes[k]), key=lambda k: (math.sqrt(sizes[k]) / (got[k] + 1), k))
        got[k] += 1
    return got


def evenly(rows: list, n: int) -> list:
    """n rows at even steps through the list."""
    return rows if n >= len(rows) else [rows[int((i + 0.5) * len(rows) / n)] for i in range(n)]


def stills(db) -> list[dict]:
    """Every still a pool may use: pictures/ and the album, no PNG, no screenshot, not a candidate or its copy, not known to be held back."""
    held = {m for m, (why, _) in score.held_back(db).items() if why != "not looked at"}
    unsafe = case_twins(db)
    taken = {m for m, in db.execute("SELECT media_id FROM candidates WHERE media_id IS NOT NULL")}
    groups = {g for g, in db.execute("SELECT dup_group FROM media WHERE dup_group IS NOT NULL AND id IN (SELECT media_id FROM candidates)")}
    screens = {m for m, in db.execute("SELECT media_id FROM tags WHERE tag IN ('截屏','文档','传单','名片','身份文件','条形码和二维码')")}
    child = dict(db.execute("SELECT media_id, first_score FROM p_pool WHERE face_id IS NOT NULL"))
    role = dict(db.execute("SELECT group_id, role FROM group_decisions"))
    faces = defaultdict(list)
    for m, g, w in db.execute("SELECT media_id, group_id, w FROM faces WHERE w IS NOT NULL"):
        faces[m].append((role.get(g), w))
    out = []
    for mid, path, kind, at, w, h, size, dup, proxy in db.execute(
            "SELECT id, path, kind, taken_at, width, height, bytes, dup_group, proxy_path FROM media "
            "WHERE kind<>'video' AND (path LIKE 'pictures/%' OR path LIKE ?) AND lower(path) NOT LIKE '%.png' ORDER BY id", (ALBUM + "%",)):
        if mid in held or mid in taken or dup in groups or mid in screens or path in unsafe:
            continue
        w, h = (w, h) if w and h else (3000, 4000)
        px = w * min(1.0, facelib.LONG_EDGE / max(w, h))
        people = sum(fw * px >= OTHER_PX for _, fw in faces[mid])
        others = [r for r, fw in faces[mid] if r != "child" and fw * px >= OTHER_PX]
        out.append(dict(id=mid, live=kind == "live", taken=at, day=at[:10], bytes=size or 0, dup=dup, proxy=proxy, child=mid in child,
                        score=child.get(mid), album=path.startswith(ALBUM), people=people, others=len(others), family=sum(r in score.PARENTS for r in others)))
    return out


def pools(db, scale=1.0) -> tuple[dict[str, list[dict]], Counter]:
    """event -> the stills to look at more closely, and how many similar groups each kind had to begin with."""
    birthday = date.fromisoformat(db.execute("SELECT value FROM meta WHERE key='child_birthday'").fetchone()[0])
    everything, wins, out, found = stills(db), windows(birthday), {}, Counter()
    usable = [r for r in everything if not r["album"]]

    def sample(rows, new):
        """What has a proxy costs nothing and stays; the rest is sampled evenly over each day."""
        fresh = defaultdict(list)
        for r in rows:
            if not r["proxy"]:
                fresh[r["day"]].append(r)
        n = share_out({d: len(v) for d, v in fresh.items()}, int(new * scale))
        return [r for r in rows if r["proxy"]] + [r for d, v in fresh.items() for r in evenly(v, n[d])]

    for name, (low, high) in wins.items():
        rows = one_per_group(r for r in usable if low <= r["day"] <= high)
        found[name] = len(rows)
        out[name] = sample(rows, FETCH["birthday"])
    inside = lambda day: any(low <= day <= high for low, high in wins.values())

    # A day is ranked by all its similar groups with the child, also those that are candidates already.
    size = defaultdict(set)
    for mid, at, dup in db.execute("SELECT m.id, m.taken_at, m.dup_group FROM p_pool p JOIN media m ON m.id=p.media_id "
                                   "WHERE p.face_id IS NOT NULL AND m.path LIKE 'pictures/%' AND lower(m.path) NOT LIKE '%.png'"):
        if not inside(at[:10]):
            size[at[:10]].add(("group", dup) if dup is not None else ("single", mid))
    days, used = [], Counter()
    for d in sorted(size, key=lambda d: (-len(size[d]), d)):
        if len(days) < BIG_DAYS and used[quarter(d)] < PER_QUARTER:
            days.append(d)
            used[quarter(d)] += 1
    for n, d in enumerate(sorted(days), 1):
        rows = one_per_group(r for r in usable if r["day"] == d and r["child"])
        found["D"] += len(rows)
        out[f"D{n:02d}"] = sample(rows, FETCH["bigday"])

    rows = one_per_group(r for r in usable if r["child"] and r["others"] >= 2)
    found["G"] = len(rows)
    by_quarter, per_day = defaultdict(list), Counter()
    for r in sorted(rows, key=lambda r: (-min(r["family"], 3), -min(r["others"], 6), -(r["score"] or 0), r["id"])):
        if per_day[r["day"]] < 2 * PER_DAY["group"]:
            per_day[r["day"]] += 1
            by_quarter[quarter(r["day"])].append(r)
    n = share_out({q: len(v) for q, v in by_quarter.items()}, int(FETCH["group"] * scale))
    out["G"] = [r for q, v in sorted(by_quarter.items()) for r in v[:n[q]]]

    # Album pictures carry the date of the scan or of the retouching, so there only the child's face tells "after the birth".
    album = one_per_group(r for r in everything if r["album"] and not r["child"])
    low = birthday.year * 12 + birthday.month - 1 - MONTHS_BEFORE
    first = date(low // 12, low % 12 + 1, min(birthday.day, 28)).isoformat()
    rows = one_per_group(r for r in usable if first <= r["day"] < birthday.isoformat() and not r["child"])
    found["P"] = len(album) + len(rows)
    n = int(FETCH["before"] * scale)
    people = [r for r in rows if r["people"]]
    chosen = sample(people, FETCH["before"])
    spare = n - sum(not r["proxy"] for r in chosen)  # a face can be missed, a side view of a belly for example
    out["P"] = evenly(album, int(FETCH["album"] * scale)) + chosen + evenly([r for r in rows if not r["people"]], max(spare, 0))
    return out, found


def plan(db, again: bool = False) -> None:
    keep = [] if again else db.execute("SELECT * FROM p_event_pool").fetchall()
    planned = {e for _, e, _, _ in keep}
    size_of = dict(db.execute("SELECT id, bytes FROM media"))
    scale = 1.0
    while True:
        pool, found = pools(db, scale)
        rows = keep + [(r["id"], e, r["day"], int(not r["proxy"])) for e, rs in pool.items() if e not in planned for r in rs]
        fresh = {r[0] for r in rows if r[3]}
        total = sum(size_of[m] or 0 for m in fresh)
        if len(fresh) <= MAX_STILLS and total <= MAX_BYTES:
            break
        scale *= 0.95
        if scale < 0.05:
            raise SystemExit("the pools planned before already use up the budget")
    score.replace_rows(db, "p_event_pool", rows)
    print(f"similar groups left to choose from now: {dict(found)}\nin the pools: {dict(Counter(kind_of(r[1]) for r in rows))}\n"
          f"new proxies: {len(fresh)} stills, {total / 1e9:.2f} GB (budget scaled by {scale:.2f})")
    print("big days per year:", dict(sorted(Counter(d[:4] for d in {r[2] for r in rows if r[1][0] == "D"}).items())))


def kind_of(event: str) -> str:
    return event if event[0] == "B" else event[0]


def name_of(event: str) -> str:
    return f"birthday-{event[1:]}" if event[0] == "B" else NAMES[event[0]]


# --- fetching ------------------------------------------------------------------------------------

def get(db, rows) -> int:
    """rows as in p_fetch. Files that are here already are skipped, so it can be stopped and started again."""
    if not fetch.nas_ok():
        print("NAS_ROOT is not mounted; nothing fetched")
        return 2
    for d in ("proxies", "motion"):
        (gfdb.GF_DATA / d).mkdir(exist_ok=True)
    start, stats = time.time(), Counter()
    with ThreadPoolExecutor(READS) as pool:
        for i in range(0, len(rows), 16):
            if not fetch.nas_ok():
                print(f"NAS_ROOT went away after {i} of {len(rows)}; run again when it is back")
                return 2
            batch = rows[i:i + 16]
            res = list(pool.map(fetch.fetch_one, batch))
            stats.update(res)
            db.execute("BEGIN IMMEDIATE")
            db.executemany("UPDATE media SET proxy_path=? WHERE id=?",
                           [(r[4], r[1]) for r, s in zip(batch, res) if r[2] == "still" and not s.startswith("failed")])
            db.execute("COMMIT")
            if i % 160 == 0:
                print(f"{i + len(batch)} of {len(rows)}, {time.time() - start:.0f}s", flush=True)
    print(f"done: {dict(stats)}, {time.time() - start:.0f}s")
    return int(any(s.startswith("failed") for s in stats))


def fetch_pools(db, only_birthdays: bool) -> int:
    rows = db.execute(f"""SELECT m.path, m.id, 'still', m.bytes, 'proxies/' || m.id || '.jpg' FROM media m
        JOIN (SELECT media_id, min(event) AS e FROM p_event_pool {"WHERE event LIKE 'B%'" if only_birthdays else ""} GROUP BY 1) p ON p.media_id=m.id
        WHERE m.proxy_path IS NULL ORDER BY p.e, m.taken_at, m.id""").fetchall()
    return get(db, rows)


def motion(db) -> int:
    rows = db.execute("""SELECT m.live_video_path, m.id, 'motion', v.bytes, 'motion/' || m.id || '.mov' FROM p_event_pick p JOIN media m ON m.id=p.media_id
        LEFT JOIN p_motion v ON v.path=m.live_video_path WHERE m.live_video_path IS NOT NULL ORDER BY p.event, p.rank""").fetchall()
    unsafe, shown = case_twins(db), {r["id"] for r in items(db) if r["proxy"]}
    rows = [r for r in rows if r[1] in shown]
    missing = [r for r in rows if r[0] not in unsafe and not (gfdb.GF_DATA / r[4]).is_file()]
    code = get(db, missing) if missing else 0
    here = [r[1] for r in rows if (gfdb.GF_DATA / r[4]).is_file()]
    (gfdb.GF_DATA / "live-ids-events.txt").write_text("".join(f"{m}\n" for m in here))
    print(f"live picks: {len(rows)}, with a motion file: {len(here)}")
    return code


# --- looking -------------------------------------------------------------------------------------

def look(path, box) -> tuple[float, float, list]:
    """Sharpness of the best parts of the picture, mean brightness, and its faces."""
    rgb = np.asarray(Image.open(path).convert("RGB"))
    h, w = rgb.shape[:2]
    k = 1024 / max(h, w)
    gray = score.cv2.cvtColor(rgb if k >= 1 else score.cv2.resize(rgb, None, fx=k, fy=k, interpolation=score.cv2.INTER_AREA),
                              score.cv2.COLOR_RGB2GRAY).astype(np.float32)
    lap = score.cv2.Laplacian(gray, score.cv2.CV_32F)
    n = 96
    tiles = [(lap[y:y + n, x:x + n].var() / (gray[y:y + n, x:x + n].var() + 25))
             for y in range(0, max(1, gray.shape[0] - n + 1), n) for x in range(0, max(1, gray.shape[1] - n + 1), n)]
    found = facelib.detect(rgb, 0.6, min_px=24)
    want = (box[0] * w, box[1] * h, box[2] * w, box[3] * h) if box else None
    child = max(found, key=lambda f: facelib.iou(f.box, want), default=None) if want else None
    if child is not None and facelib.iou(child.box, want) < 0.35:
        child = None
    faces = [[round(float(v), 4) for v in (*score.look(rgb, f), f.box[2])] + [int(f is child)] for f in found]
    return float(np.percentile(tiles, 85)), float(gray.mean()), faces


def describe(model, lists):
    """Features of all descriptions, in the order given."""
    from transformers import AutoTokenizer
    import sensitive
    tok = AutoTokenizer.from_pretrained(gfdb.GF_DATA / "models" / sensitive.MODEL_DIR, local_files_only=True)
    ids = tok([f"this is a photo of {t}." for texts in lists for t in texts], padding="max_length", max_length=64, truncation=True,
              return_tensors="pt")["input_ids"].to(model.device)
    with model.torch.no_grad():
        return model.unit(model.net.get_text_features(input_ids=ids))


def rank(db) -> None:
    import sensitive  # needs .venv-sensitive; everything loads from disk
    boxes = {r["id"]: r["box"] for r in score.load_pool(db)[0]}
    todo = [(m, gfdb.GF_DATA / p) for m, p in db.execute(
        """SELECT DISTINCT m.id, m.proxy_path FROM p_event_pool e JOIN media m ON m.id=e.media_id WHERE m.proxy_path IS NOT NULL
           AND m.id NOT IN (SELECT media_id FROM p_event_look WHERE look=?) ORDER BY m.id""", (LOOK,))]
    print(f"{len(todo)} stills to look at", flush=True)
    if not todo:
        return
    model = sensitive.Scorer()
    torch = model.torch
    text = describe(model, [PARTY, COUPLE, ORDINARY])
    start = time.time()
    with ThreadPoolExecutor(4) as pool:
        for i in range(0, len(todo), 16):
            batch = todo[i:i + 16]
            seen = pool.map(lambda t: look(t[1], boxes.get(t[0])), batch)
            xs = list(pool.map(model.load, [p for _, p in batch]))
            for x in xs:
                if isinstance(x, Exception):
                    raise x
            with torch.no_grad():
                f = model.unit(model.net.get_image_features(pixel_values=torch.from_numpy(np.stack(xs)).to(model.device, model.net.dtype)))
                share = ((f @ text.T) * model.scale).softmax(-1).cpu().numpy()
                party, couple = share[:, :len(PARTY)].sum(-1).tolist(), share[:, len(PARTY):len(PARTY + COUPLE)].sum(-1).tolist()
            f = f.cpu().numpy().astype(np.float32)
            rows = [(m, LOOK, round(p, 4), round(c, 4), s, l, json.dumps(fc), v.tobytes())
                    for (m, _), p, c, (s, l, fc), v in zip(batch, party, couple, seen, f)]
            db.execute("BEGIN IMMEDIATE")
            db.executemany("INSERT OR REPLACE INTO p_event_look VALUES (?,?,?,?,?,?,?,?)", rows)
            db.execute("COMMIT")
            if i % 320 == 0:
                print(f"{i + len(batch)} of {len(todo)}, {time.time() - start:.0f}s", flush=True)


# --- documents and empty scenes ------------------------------------------------------------------

def text_counts(items) -> dict[int, tuple[int, int]]:
    """media id -> (characters, longest run of digits), from the text recognition of macOS. It runs here and returns counts only."""
    here = Path(__file__).parent
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["swiftc", "-O", here / "textcount.swift", "-o", f"{d}/textcount"], check=True)
        part = lambda i: subprocess.run([f"{d}/textcount"], input="".join(f"{m}\t{p}\n" for m, p in items[i::3]), text=True, capture_output=True, check=True).stdout
        with ThreadPoolExecutor(3) as pool:
            lines = [line.split("\t") for out in pool.map(part, range(3)) for line in out.splitlines()]
    got = {int(v[0]): (int(v[2]), int(v[4])) for v in lines if len(v) > 5}
    if missing := len(items) - len(got):
        raise SystemExit(f"{missing} stills could not be read for text: {dict(Counter(v[1] for v in lines if len(v) == 2))}")
    return got


def crops(path) -> np.ndarray:
    """The whole picture and six overlapping parts, so that a card on a table is not lost in the rest."""
    im = facelib.load_upright(path, 1536)
    w, h = im.size
    s = int(min(w, h) * 0.62)
    boxes = [(0, 0, w, h)] + [(x, y, x + s, y + s) for x in (0, w - s) for y in (0, (h - s) // 2, h - s)]
    return np.stack([(np.asarray(im.crop(b).resize((384, 384), Image.Resampling.BILINEAR), np.float32) / 127.5 - 1).transpose(2, 0, 1) for b in boxes])


def shares(model, told, x) -> tuple[float, float, float]:
    """Document share of the part that looks most like one; scene and blur share of the whole picture."""
    with model.torch.no_grad():
        f = model.unit(model.net.get_image_features(pixel_values=model.torch.from_numpy(x).to(model.device, model.net.dtype)))
        share = ((f @ told.T) * model.scale).softmax(-1).cpu().numpy()
    ends = np.cumsum([0, *map(len, (DOCUMENT, SCENE, EMPTY, BLURRED))])
    doc, scene, _, blur = (share[:, a:b].sum(-1) for a, b in zip(ends, ends[1:]))
    return round(float(doc.max()), 4), round(float(scene[0]), 4), round(float(blur[0]), 4)


def check(db, everything: bool) -> None:
    import sensitive  # needs .venv-sensitive
    also = "UNION SELECT media_id FROM p_event_pick UNION SELECT media_id FROM candidates WHERE clip_id IS NULL" if everything else ""
    todo = [(m, gfdb.GF_DATA / p) for m, p in db.execute(
        f"""SELECT id, proxy_path FROM media WHERE proxy_path IS NOT NULL AND id IN (SELECT media_id FROM p_event_pick WHERE event GLOB '[BP]*' {also})
            AND id NOT IN (SELECT media_id FROM p_event_check WHERE look=?) ORDER BY id""", (CHECK,))]
    print(f"{len(todo)} stills to check", flush=True)
    if not todo:
        return
    text, model, start = text_counts(todo), sensitive.Scorer(), time.time()
    with ThreadPoolExecutor(6) as pool:
        told = describe(model, [DOCUMENT, SCENE, EMPTY, BLURRED])
        for i in range(0, len(todo), 64):
            batch = todo[i:i + 64]
            rows = [(m, CHECK, *text[m], *shares(model, told, x)) for (m, _), x in zip(batch, pool.map(lambda t: crops(t[1]), batch))]
            db.execute("BEGIN IMMEDIATE")
            db.executemany("INSERT OR REPLACE INTO p_event_check VALUES (?,?,?,?,?,?,?)", rows)
            db.execute("COMMIT")
            print(f"{i + len(batch)} of {len(todo)}, {time.time() - start:.0f}s", flush=True)


def faults(chars, digits, doc, scene, blur, person: bool, birthday: bool) -> str | None:
    """Why a still stays off the sheets, or None. Strict on purpose: a wrongly dropped still costs nothing."""
    if chars >= MAX_CHARS or digits >= MAX_DIGITS or doc >= MAX_DOC:
        return "document"
    if birthday and blur >= MAX_BLUR:
        return "blurred"
    if birthday and not person and scene < MIN_SCENE:
        return "empty scene"
    return None


def failing(db) -> dict[int, str]:
    """Picks of the pools that need no child's face and that fail the check, or were never checked."""
    seen = {r[0]: r[1:] for r in db.execute("SELECT media_id, chars, digits, doc, scene, blur FROM p_event_check WHERE look=?", (CHECK,))}
    person = {m: any(f[5] >= 40 and f[0] >= 0.7 for f in json.loads(j)) for m, j in db.execute("SELECT media_id, faces FROM p_event_look")}
    out = {}
    for m, e in db.execute("SELECT media_id, event FROM p_event_pick WHERE event GLOB '[BP]*'"):
        why = faults(*seen[m], person.get(m, False), e[0] == "B") if m in seen else "not checked"
        if why:
            out[m] = why
    return out


# --- choosing ------------------------------------------------------------------------------------

def rate(rows) -> None:
    """Set r['rate'] = {kind: score} from the measurements."""
    if not rows:
        return
    span = score.sharp_range([r["sharp"] for r in rows])
    marks = [f[1] for r in rows for f in r["faces"]]
    face_span = score.sharp_range(marks) if marks else (0.0, 1.0)
    for r in rows:
        light = min(score.ramp(r["luma"], 30, 80), 1 - score.ramp(r["luma"], 200, 245))
        picture = 0.7 * score.ramp(math.log(r["sharp"] + 1e-6), *span) + 0.3 * light
        good = []
        for det, sharp, frontal, roll, luma, px, child in r["faces"]:
            q = score.quality(dict(det=det, sharp=sharp, frontal=frontal, roll=roll, luma=luma), face_span)
            good.append((child, px, (0.45 * q["sharp"] + 0.35 * q["frontal"] + 0.1 * q["light"] + 0.1 * q["det"]) * score.ramp(px, 20, 110)))
        best = max((g for _, _, g in good), default=0)
        child = max((g for c, _, g in good if c), default=0)
        crowd = sorted((g for _, px, g in good if px >= OTHER_PX), reverse=True)[:6]
        pair = sum(crowd[:2]) / 2 * (1.0 if len(crowd) < 3 else 0.6)
        r["rate"] = dict(P=0.35 * r["couple"] + 0.3 * pair + 0.25 * picture + 0.05 * min(r["family"], 2),
                         B=0.5 * r["party"] + 0.25 * picture + 0.25 * max(child, 0.8 * best), D=0.6 * child + 0.4 * picture,
                         G=0.35 * sum(crowd) / 6 + 0.25 * (sum(crowd) / max(len(crowd), 1)) + 0.2 * child + 0.1 * picture
                           + 0.1 * min(r["family"], 2) / 2 - 0.3 * (len(crowd) < 3))


def choose(rows, kind: str, size: int, per_day: int, taken=()) -> list[dict]:
    """Best first, but each pick lowers what looks like it. `taken`: stills picked for another event."""
    out, days = [], Counter()
    seen = defaultdict(list)
    for r in taken:
        seen[r["day"]].append(r["feature"])
    ids, dups = {r["id"] for r in taken}, {r["dup"] for r in taken} - {None}
    left = [r for r in rows if r["id"] not in ids]
    while left and len(out) < size:
        def worth(r):
            return r["rate"][kind] - 0.35 * max((float(r["feature"] @ o["feature"]) for o in out), default=0), -r["id"]
        left = [r for r in left if days[r["day"]] < per_day and r["dup"] not in dups
                and all(float(r["feature"] @ f) < SAME for f in seen[r["day"]])]
        if not left:
            break
        r = max(left, key=worth)
        left.remove(r)
        out.append(r)
        days[r["day"]] += 1
        seen[r["day"]].append(r["feature"])
        dups |= {r["dup"]} - {None}
    return out


def choose_groups(rows, size, per_day, taken) -> list[dict]:
    """Group pictures, shared out over the calendar quarters."""
    by_quarter = defaultdict(list)
    for r in rows:
        by_quarter[quarter(r["day"])].append(r)
    full = {q: choose(v, "G", size, per_day, taken) for q, v in by_quarter.items()}
    n = share_out({q: len(v) for q, v in full.items()}, size)
    return sorted((r for q, v in full.items() for r in v[:n[q]]), key=lambda r: (-r["rate"]["G"], r["id"]))


def choose_birthday(rows, size, per_day, taken, day) -> list[dict]:
    """The birthday itself gets up to ON_THE_DAY cells even when another day of the window has better party pictures."""
    own = choose([r for r in rows if r["day"] == day], "B", ON_THE_DAY, per_day, taken)
    rest = choose(rows, "B", size - len(own), per_day, [*taken, *own])
    return sorted(own + rest, key=lambda r: (-r["rate"]["B"], r["id"]))


def choose_before(rows, size, per_day, taken) -> list[dict]:
    """Half from the album, half from the months before the birth; what one side lacks the other fills."""
    sides = [choose([r for r in rows if r["album"] == a], "P", size, per_day, taken) for a in (True, False)]
    n = max(size // 2, size - len(sides[1])), max(size - size // 2, size - len(sides[0]))
    return sorted((r for side, k in zip(sides, n) for r in side[:k]), key=lambda r: (-r["rate"]["P"], r["id"]))


def family_faces(db) -> Counter:
    return Counter(m for m, in db.execute(f"""SELECT f.media_id FROM faces f JOIN group_decisions d ON d.group_id=f.group_id
        WHERE d.role IN ({','.join('?' * len(score.PARENTS))})""", score.PARENTS))


def select(db, dry: bool) -> None:
    held, family = score.held_back(db), family_faces(db)
    birthday = db.execute("SELECT value FROM meta WHERE key='child_birthday'").fetchone()[0]
    now = {m for m, in db.execute("SELECT media_id FROM candidates WHERE media_id IS NOT NULL")}
    events, looks = defaultdict(list), {}
    for mid, party, couple, sharp, luma, faces, feature, dup, path in db.execute(
            "SELECT l.media_id, party, couple, sharp, luma, faces, feature, dup_group, path FROM p_event_look l JOIN media m ON m.id=l.media_id WHERE look=?", (LOOK,)):
        looks[mid] = dict(id=mid, party=party, couple=couple, sharp=sharp, luma=luma, faces=json.loads(faces), dup=dup, family=family[mid], album=path.startswith(ALBUM),
                          feature=np.frombuffer(feature, np.float32))
    rate(list(looks.values()))
    count = defaultdict(Counter)
    for mid, event, day, proxy in db.execute("SELECT e.media_id, event, day, proxy_path FROM p_event_pool e JOIN media m ON m.id=e.media_id ORDER BY 1"):
        c = count[kind_of(event)]
        c["pool"] += 1
        c["with a proxy"] += proxy is not None
        c["held back"] += proxy is not None and mid in held
        if mid in looks and mid not in held and mid not in now:
            events[event].append(looks[mid] | {"day": day})
    picked, order = {}, sorted(events, key=lambda e: (ORDER.index(e[0]), e))
    for e in order:
        before = [r for rows in picked.values() for r in rows]
        kind = "birthday" if e[0] == "B" else NAMES[e[0]]
        size, cap = PICKS[kind], PER_DAY[kind]
        if e[0] == "B":
            picked[e] = choose_birthday(events[e], size, cap, before, f"{int(birthday[:4]) + int(e[1:])}{birthday[4:10]}")
        else:
            picked[e] = {"G": choose_groups, "P": choose_before}[e](events[e], size, cap, before) if e in "GP" else choose(events[e], e[0], size, cap, before)
        count[kind_of(e)]["selected"] += len(picked[e])
    print("| pool | " + " | ".join(heads := ("pool", "with a proxy", "held back", "selected")) + " |\n" + "|---" * 5 + "|")
    for k in sorted(count, key=lambda k: (ORDER.index(k[0]), k)):
        print(f"| {k} | " + " | ".join(str(count[k][h]) for h in heads) + " |")
    print("days with picks per birthday:", {e: len({r["day"] for r in v}) for e, v in picked.items() if e[0] == "B"})
    print("birthday picks with party share over 0.5:", {e: sum(r["party"] > 0.5 for r in v) for e, v in picked.items() if e[0] == "B"})
    print("big days below 6 picks:", sum(len(v) < 6 for e, v in picked.items() if e[0] == "D"))
    print("group picks per year:", dict(sorted(Counter(r["day"][:4] for r in picked.get("G", [])).items())))
    print("before picks with couple share over 0.5:", sum(r["couple"] > 0.5 for r in picked.get("P", [])), "with a parent:", sum(r["family"] > 0 for r in picked.get("P", [])))
    if dry:
        print("dry run, nothing written")
        return
    score.replace_rows(db, "p_event_pick", [(r["id"], e, i, round(r["rate"][e[0]], 4), None, None) for e, rows in picked.items() for i, r in enumerate(rows, 1)])


# --- sheets --------------------------------------------------------------------------------------

def items(db) -> list[dict]:
    """Every pick in story order. `proxy` is None where the still may not be shown now; its cell then stays blank."""
    held, bad = score.held_back(db), failing(db)
    now = {m for m, in db.execute("SELECT media_id FROM candidates WHERE media_id IS NOT NULL")}
    rows = [dict(id=m, event=e, cell=f"{e}-{n:02d}", kind=k, day=at[:10],
                 proxy=p if p and m not in held and m not in now and m not in bad and (gfdb.GF_DATA / p).is_file() else None)
            for m, e, n, p, k, at in db.execute(
        "SELECT p.media_id, event, rank, proxy_path, kind, taken_at FROM p_event_pick p JOIN media m ON m.id=p.media_id")]
    return sorted(rows, key=lambda r: (ORDER.index(r["event"][0]), r["event"], r["cell"]))


def pages(rows) -> list[list[dict]]:
    """Each birthday, the big days, the group pictures and the time before start on a new page."""
    parts, n = defaultdict(list), sheets.COLS * sheets.ROWS
    for r in rows:
        parts[kind_of(r["event"])].append(r)
    return [v[i:i + n] for v in parts.values() for i in range(0, len(v), n)]


def build(db, only: set[int] | None = None) -> int:
    """Write the pages, or only those with the given numbers, and the whole index. A page is replaced in one step."""
    out = gfdb.GF_DATA / "sheets"
    out.mkdir(exist_ok=True)
    name = lambda n: f"event-{n:03d}.jpg"
    boxes, family = {r["id"]: r["box"] for r in score.load_pool(db)[0]}, family_faces(db)
    while (todo := items(db)) and any(r["proxy"] for r in todo):
        laid = dict(enumerate(pages(todo), 1))
        redo = set(laid) if only is None else only & set(laid)
        on_page = {m: s for m, s in db.execute("SELECT media_id, sheet FROM p_event_pick")}
        if stale := sorted(n for n in set(laid) - redo if any(on_page[r["id"]] and not r["proxy"] for r in laid[n])):
            raise SystemExit(f"pages {stale} show a still that may no longer be shown; rebuild them too")
        drawn = {n: sheets.draw(laid[n]) for n in sorted(redo)}
        lines, cells = ["sheet\tcell\tmedia_id\tkind\torientation\tfamily\tface_share\tevent\tdate"], []
        for n, page in laid.items():
            for r in page:
                if not r["proxy"]:
                    cells.append((None, None, r["id"]))
                    continue
                box = boxes.get(r["id"])
                lines.append("\t".join((name(n), r["cell"], str(r["id"]), r["kind"], sheets.orientation(gfdb.GF_DATA / r["proxy"]),
                                        "yes" if family[r["id"]] else "no", f"{box[2] * box[3]:.4f}" if box else "", name_of(r["event"]), r["day"])))
                cells.append((name(n), r["cell"], r["id"]))
        db.execute("BEGIN IMMEDIATE")  # nobody can add a decision between this check and the files
        try:
            if items(db) != todo:
                db.execute("ROLLBACK")
                continue
            for old in out.glob("event-*.jpg"):
                if old.name not in {name(n) for n in set(laid) - redo}:
                    old.unlink()
            for n, data in drawn.items():
                (out / name(n)).write_bytes(data)
            (out / "event-index.tsv").write_text("\n".join(lines) + "\n")
            db.executemany("UPDATE p_event_pick SET sheet=?, sheet_cell=? WHERE media_id=?", cells)
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            for n in redo:
                (out / name(n)).unlink(missing_ok=True)
            raise
        print(f"pages written: {len(redo)} of {len(laid)}, stills {len(lines) - 1}, blank cells {sum(s is None for s, _, _ in cells)}")
        return 0
    for old in (*out.glob("event-*.jpg"), out / "event-index.tsv"):  # nothing may be shown any more
        old.unlink(missing_ok=True)
    raise SystemExit("nothing to show; run `events.py select` first")


def main() -> int:
    step, db = (sys.argv[1] if len(sys.argv) > 1 else ""), open_db()
    if step == "fetch":
        return fetch_pools(db, "birthday" in sys.argv)
    if step == "select":
        return select(db, "--dry-run" in sys.argv) or 0
    if step == "plan":
        return plan(db, "--again" in sys.argv) or 0
    if step == "check":
        return check(db, "all" in sys.argv) or 0
    if step == "sheets":
        return build(db, {int(n) for n in sys.argv[2:]} or None)
    if step in ("rank", "motion"):
        return {"rank": rank, "motion": motion}[step](db) or 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main())
