"""Guess which stills show a bath, an unclothed person or a hospital, so they are held back by default. Runs on this Mac only.

  sensitive.py run [--shortlist | --all | --ids FILE]   score stills that have a proxy and no current score (default --shortlist)
  sensitive.py decide                                   apply THRESHOLD to the stored scores again, without the model
  sensitive.py report                                   counts only
  sensitive.py thresholds                               what each threshold would flag on the public set and the shortlist
  sensitive.py calibrate                                score the public pictures in $GF_DATA/models/sensitive-eval/

`run` and `calibrate` need .venv-sensitive (requirements-sensitive.txt); the rest needs only the standard library.
SigLIP 2 compares each picture with descriptions of private scenes and of ordinary family scenes. p_sensitive_scores
keeps the share of every label; p_sensitive holds the verdict. What is held back is decided by score.held_back().
This is a guess, not a guarantee: look at the result yourself.
"""
import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import gfdb

MODEL_DIR = "siglip2-so400m-patch14-384"
SCORER = "siglip2-so400m-384/prompts-2"  # change the number whenever PROMPTS change: every still is then scored again
TABLE = """CREATE TABLE IF NOT EXISTS p_sensitive (
  media_id INTEGER PRIMARY KEY REFERENCES media(id),
  label TEXT NOT NULL CHECK (label IN ('none','bath','unclothed','medical')),
  score REAL NOT NULL, flagged INTEGER NOT NULL, model TEXT NOT NULL, scored_at TEXT NOT NULL)"""
SCORES = """CREATE TABLE IF NOT EXISTS p_sensitive_scores (  -- shares of 1; the rest is 'none'
  media_id INTEGER PRIMARY KEY REFERENCES media(id),
  bath REAL NOT NULL, unclothed REAL NOT NULL, medical REAL NOT NULL, scorer TEXT NOT NULL, scored_at TEXT NOT NULL)"""
LABELS = ("bath", "unclothed", "medical")
PROMPTS = {
    "bath": ["a baby in a bathtub", "a child taking a bath", "a baby being washed in a plastic basin", "a baby bath tub",
             "a bathtub in a bathroom", "a person in the shower", "washing in a tub with soap foam",
             "a wet baby in the bath", "a baby wrapped in a towel after a bath"],
    "unclothed": ["a naked baby", "a baby without clothes", "a toddler wearing only a diaper",
             "a baby lying in only a diaper", "a bare-chested child", "a shirtless person", "a person with a bare torso",
             "a baby having a diaper changed", "a mother breastfeeding a baby"],
    "medical": ["a hospital room", "a hospital bed", "a patient lying in a hospital bed", "a newborn baby in a hospital",
             "a baby in an incubator", "a hospital ward", "a medical clinic", "a doctor examining a child",
             "a child getting an injection", "medical equipment", "a person in a hospital gown",
             "a patient with an IV drip in a hospital", "a newborn baby in a hospital cot",
             "a newborn with a hospital wristband", "a sick child in hospital", "a child wearing an oxygen mask"],
    "none": ["a family photo at home", "a portrait of a child", "a child wearing clothes",
             "a baby lying on a bed in clothes", "a child sleeping in bed under a blanket", "a bedroom",
             "a living room with a sofa", "a room with white walls", "a kitchen sink", "a kitchen",
             "a child eating at a table", "a restaurant", "a playground", "a child playing with toys",
             "a park with trees", "a street in a city", "people at the beach", "a swimming pool",
             "a child in a swimsuit", "a classroom", "a shopping mall", "a child in a car seat", "a baby in a stroller",
             "a group of people posing", "a birthday party", "a screenshot or document", "an animal at the zoo",
             "a photo of food", "a baby wearing clothes", "a baby in pajamas", "a close-up of a baby's face",
             "a baby swaddled in a blanket", "a sleeping baby in clothes", "a parent holding a baby",
             "a baby in a onesie", "a smiling toddler in a shirt", "a child in a winter coat",
             "a selfie of a parent and child", "a baby on a play mat", "a baby in a high chair", "a baby in a crib",
             "a toddler in shorts and a t-shirt", "a baby in a sleeveless top", "a baby in a bodysuit with bare legs",
             "a close-up portrait of a smiling child", "a close-up of a toddler's face",
             "a child holding something in their hand", "a child with food on their face", "a portrait of a man",
             "a portrait of a woman", "a man in a shirt and tie", "a person in a jacket", "a selfie",
             "a close-up of a person's face", "a parent and child smiling at the camera"],
}
# Hold back only confident flags. Lowest threshold on a 0.05 grid with at most 2% false flags on
# the public close negatives; `thresholds` prints the table.
THRESHOLD = {"bath": 0.05, "unclothed": 0.30, "medical": 0.40}
BATCH = 16


def model_name() -> str:
    return SCORER + " @ " + " ".join(f"{k}>={THRESHOLD[k]:.2f}" for k in LABELS)


def verdict(p: dict[str, float]) -> tuple[str, float, int]:
    """Label, score and flag. A flagged still gets its strongest label over the threshold, never 'none'."""
    over = [k for k in LABELS if p[k] >= THRESHOLD[k]]
    best = max(over or LABELS, key=p.get)
    none = 1 - sum(p[k] for k in LABELS)
    return (best, p[best], int(bool(over))) if over or p[best] > none else ("none", none, 0)


def write_verdicts(db, rows: list[tuple[int, dict, str]]) -> None:
    """Inside the caller's transaction. rows: media id, shares, time of scoring."""
    db.executemany("INSERT INTO p_sensitive VALUES (?,?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET label=excluded.label, "
                   "score=excluded.score, flagged=excluded.flagged, model=excluded.model, scored_at=excluded.scored_at",
                   [(mid, label, round(score, 4), flagged, model_name(), at) for mid, p, at in rows for label, score, flagged in [verdict(p)]])


def decide(db) -> int:
    """Bring p_sensitive in line with the stored scores and today's thresholds. Returns the number of rows changed."""
    rows = db.execute("SELECT s.media_id, s.bath, s.unclothed, s.medical, s.scored_at FROM p_sensitive_scores s "
                      "LEFT JOIN p_sensitive p USING (media_id) WHERE s.scorer=? AND p.model IS NOT ?", (SCORER, model_name())).fetchall()
    for i in range(0, len(rows), 1000):  # short transactions, because other workers write to index.db at the same time
        db.execute("BEGIN IMMEDIATE")
        write_verdicts(db, [(r[0], dict(zip(LABELS, r[1:4])), r[4]) for r in rows[i:i + 1000]])
        db.execute("COMMIT")
    return len(rows)


class Scorer:
    """Loads everything from disk; the Hugging Face libraries are told to stay offline."""

    def __init__(self):
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        import torch
        from transformers import AutoModel, AutoTokenizer
        self.torch = torch
        path = gfdb.GF_DATA / "models" / MODEL_DIR
        self.device = "mps" if torch.backends.mps.is_available() else "cpu"
        dtype = torch.float16 if self.device == "mps" else torch.float32
        self.net = AutoModel.from_pretrained(path, local_files_only=True, dtype=dtype).to(self.device).eval()
        tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.owner = [k for k, v in PROMPTS.items() for _ in v]
        text = [f"this is a photo of {t}." for v in PROMPTS.values() for t in v]
        ids = tok(text, padding="max_length", max_length=64, truncation=True, return_tensors="pt")["input_ids"].to(self.device)
        with torch.no_grad():
            self.text = self.unit(self.net.get_text_features(input_ids=ids))
            self.scale = float(self.net.logit_scale.exp())

    def unit(self, out):
        x = getattr(out, "pooler_output", out).float()
        return x / x.norm(dim=-1, keepdim=True)

    @staticmethod
    def load(path: Path):
        """The model's input, or the exception for a file that cannot be read."""
        import numpy as np
        from PIL import Image
        import facelib
        try:
            im = facelib.load_upright(path, 1024)
            x = np.asarray(im.resize((384, 384), Image.Resampling.BILINEAR), np.float32) / 127.5 - 1
            return x.transpose(2, 0, 1)
        except Exception as e:  # any broken file: no row, so the picture stays held back
            return e

    def scores(self, xs) -> list[dict[str, float]]:
        import numpy as np
        torch = self.torch
        with torch.no_grad():
            x = torch.from_numpy(np.stack(xs)).to(self.device, self.net.dtype)
            sim = self.unit(self.net.get_image_features(pixel_values=x)) @ self.text.T
            prob = (sim * self.scale).softmax(-1).cpu().tolist()
        out = []
        for row in prob:
            p = dict.fromkeys(PROMPTS, 0.0)
            for k, v in zip(self.owner, row):
                p[k] += v
            out.append(p)
        return out

    def stream(self, items: list[tuple[object, Path]]):
        """Yield batches of (key, shares or the exception). Only a few batches are in memory."""
        with ThreadPoolExecutor(6) as pool:
            batches = [items[i:i + BATCH] for i in range(0, len(items), BATCH)]
            ahead = [pool.map(self.load, [p for _, p in b]) for b in batches[:3]]
            for n, b in enumerate(batches):
                got = list(ahead.pop(0))
                if n + 3 < len(batches):
                    ahead.append(pool.map(self.load, [p for _, p in batches[n + 3]]))
                good = [i for i, g in enumerate(got) if not isinstance(g, Exception)]
                probs = dict(zip(good, self.scores([got[i] for i in good]))) if good else {}
                yield [(b[i][0], probs.get(i, got[i])) for i in range(len(b))]


def todo(db, which: str, ids: set[int] | None = None) -> list[tuple[int, Path]]:
    """Stills with a complete proxy and no score from the current SCORER. fetch.py renames a proxy into place when it is complete."""
    have = {int(p.stem): p for p in (gfdb.GF_DATA / "proxies").glob("*.jpg") if p.stem.isdigit()}
    want = [r[0] for r in db.execute("SELECT id FROM media WHERE kind != 'video' AND id NOT IN "
                                     "(SELECT media_id FROM p_sensitive_scores WHERE scorer=?) ORDER BY id", (SCORER,))]
    if which == "shortlist":
        ids = {r[0] for r in db.execute("SELECT media_id FROM p_shortlist")}
    return [(i, have[i]) for i in want if i in have and (ids is None or i in ids)]


def run(db, which: str, ids: set[int] | None = None, scorer=None) -> int:
    db.execute(TABLE)
    db.execute(SCORES)
    if n := decide(db):
        print(f"thresholds applied again to {n} stored scores")
    items = todo(db, which, ids)
    print(f"{which}: {len(items)} stills to score", flush=True)
    if not items:
        return 0
    scorer = scorer or Scorer()
    start, done, bad = time.time(), 0, 0
    for batch in scorer.stream(items):
        now, rows = datetime.now().isoformat(timespec="seconds"), []
        for mid, p in batch:
            if isinstance(p, Exception):
                bad += 1
                print(f"media {mid}: {type(p).__name__}, no row written", file=sys.stderr)
            else:
                rows.append((mid, p, now))
        db.execute("BEGIN IMMEDIATE")  # one short transaction per batch
        db.executemany("INSERT INTO p_sensitive_scores VALUES (?,?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET bath=excluded.bath, "
                       "unclothed=excluded.unclothed, medical=excluded.medical, scorer=excluded.scorer, scored_at=excluded.scored_at",
                       [(mid, *(p[k] for k in LABELS), SCORER, at) for mid, p, at in rows])
        write_verdicts(db, rows)
        db.execute("COMMIT")
        done += len(rows)
        if done % 480 < BATCH:
            print(f"  {done}/{len(items)}  {done / (time.time() - start):.1f}/s", flush=True)
    print(f"scored {done}, unreadable {bad}, {done / (time.time() - start):.1f} stills/s")
    return 1 if bad else 0


def table(db, title: str, where: str) -> None:
    rows = db.execute(f"SELECT label, score, flagged FROM p_sensitive WHERE {where}").fetchall()
    n, flagged = len(rows), sum(r[2] for r in rows)
    print(f"\n{title}: {n} scored, {flagged} flagged ({flagged / max(n, 1):.1%})")
    count = Counter((r[0], r[2]) for r in rows)
    for label in ("none", *LABELS):
        print(f"  {label:<10} flagged {count[label, 1]:>5}   not flagged {count[label, 0]:>5}")
    bins = Counter(min(int((1 - s if label == "none" else s) * 10), 9) for label, s, _ in rows)
    print("  sensitivity in ten bins, 0.0-0.1 first:", " ".join(str(bins[i]) for i in range(10)))


def report(db) -> None:
    db.execute(TABLE)
    short = "media_id IN (SELECT media_id FROM p_shortlist)"
    table(db, "every scored still", "1")
    table(db, "shortlist", short)
    waiting = db.execute("SELECT count(*) FROM p_shortlist WHERE media_id NOT IN (SELECT media_id FROM p_sensitive)").fetchone()[0]
    print(f"  shortlisted without a row: {waiting}")
    print("\nshortlist by age month: month shortlisted scored flagged bath unclothed medical")
    for r in db.execute("""SELECT s.age_month, count(*), count(p.media_id), coalesce(sum(p.flagged),0), coalesce(sum(p.flagged AND label='bath'),0),
            coalesce(sum(p.flagged AND label='unclothed'),0), coalesce(sum(p.flagged AND label='medical'),0)
            FROM p_shortlist s LEFT JOIN p_sensitive p USING (media_id) GROUP BY 1 ORDER BY 1"""):
        print("  " + " ".join(f"{v:>5}" for v in r))


def eval_folder() -> Path:
    return gfdb.GF_DATA / "models" / "sensitive-eval"


def calibrate() -> int:
    """Score the public pictures. Shares per picture go to results.json beside the manifest."""
    items = [m for m in json.loads((eval_folder() / "manifest.json").read_text()) if m["use"]]
    got = {}
    for batch in Scorer().stream([(m["file"], eval_folder() / m["file"]) for m in items]):
        for key, p in batch:
            if isinstance(p, Exception):
                raise SystemExit(f"{key}: {p}")
            got[key] = p
    groups = defaultdict(list)
    for m in items:
        for part in (m["part"], "all"):
            for sub in ("", m["sub"]):
                groups[part, m["cls"], sub].append(verdict(got[m["file"]]))
    print("part, class/kind: pictures, flagged with any label, flagged with its own label")
    for (part, cls, sub), g in sorted(groups.items()):
        own = {"skin": "unclothed"}.get(cls, cls)
        print(f"  {part:<8} {cls + '/' + sub:<20} {len(g):>4} {sum(v[2] for v in g):>4} {sum(v[2] and v[0] == own for v in g):>4}")
    (eval_folder() / "results.json").write_text(json.dumps(
        [{k: m[k] for k in ("file", "part", "cls", "sub")} | {"p": got[m["file"]]} for m in items], indent=1))
    return 0


def thresholds(db) -> None:
    """For each label: recall and false flags on the public set, and the shortlisted stills that would be flagged."""
    public = json.loads((eval_folder() / "results.json").read_text())
    real = db.execute(f"SELECT s.age_month, {', '.join('p.' + k for k in LABELS)} FROM p_shortlist s "
                      "JOIN p_sensitive_scores p USING (media_id) WHERE p.scorer=?", (SCORER,)).fetchall()
    print(f"{len(real)} shortlisted stills with a score. Recall and false flags: tuning set / held-out set")
    for i, label in enumerate(LABELS, 1):
        cls = "skin" if label == "unclothed" else label
        print(f"\n{label}\n    t  recall       false flags  shortlist | age months 0 to 11")
        for t in (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
            share = []
            for want in (cls, "neg"):
                for part in ("tuning", "holdout"):
                    g = [r["p"][label] >= t for r in public if r["cls"] == want and r["part"] == part]
                    share.append(f"{sum(g) / max(len(g), 1):.0%}")
            months = Counter(r[0] for r in real if r[i] >= t)
            print(f" {t:.2f}  {share[0]:>4} / {share[1]:<4}  {share[2]:>4} / {share[3]:<4}  {sum(months.values()):>9} | "
                  + " ".join(f"{months[m]:>3}" for m in range(12)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="step", required=True)
    r = sub.add_parser("run")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--shortlist", action="store_true", help="the default")
    g.add_argument("--all", action="store_true")
    g.add_argument("--ids", type=Path, help="file with one media id per line")
    sub.add_parser("decide")
    sub.add_parser("report")
    sub.add_parser("thresholds")
    sub.add_parser("calibrate")
    a = ap.parse_args()
    if a.step == "calibrate":
        return calibrate()
    db = gfdb.connect()
    if a.step == "report":
        report(db)
        return 0
    if a.step == "thresholds":
        thresholds(db)
        return 0
    if a.step == "decide":
        db.execute(TABLE)
        db.execute(SCORES)
        print(f"{decide(db)} rows changed; now {model_name()}")
        return 0
    if a.ids:
        return run(db, "ids", {int(x) for x in a.ids.read_text().split()})
    return run(db, "all" if a.all else "shortlist")


if __name__ == "__main__":
    sys.exit(main())
