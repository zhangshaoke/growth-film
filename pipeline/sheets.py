"""Lay out contact sheets from `candidates` into $GF_DATA/sheets/, the only folder cloud AI may look at.

Pages hold 5 by 4 cells of 400 px, ordered by age month and rank. A cell shows its label and nothing else;
`candidates.sheet` and `candidates.sheet_cell` lead from there to the media id. Pages carry no metadata.
Everything score.held_back() returns is left out. That is checked before drawing and again, with the database
locked against new decisions, just before the pages are written. index.tsv lists every cell for whoever picks shots.
"""
import io
import sys

from PIL import Image, ImageDraw, ImageFont

import gfdb
import score

COLS, ROWS, CELL, LABEL = 5, 4, 400, 32


def items(db) -> list[dict]:
    """Stills that may be shown as the decisions and flags are now, in story order."""
    held = score.held_back(db)
    return [dict(id=mid, cell=f"{month:02d}-{rank:02d}", proxy=proxy) for mid, month, rank, proxy in db.execute(
        """SELECT c.media_id, c.age_month, c.rank, m.proxy_path FROM candidates c JOIN media m ON m.id=c.media_id
           WHERE c.clip_id IS NULL AND m.proxy_path IS NOT NULL ORDER BY c.age_month, c.rank, c.media_id""")
        if mid not in held and (gfdb.GF_DATA / proxy).is_file()]


def draw(page: list[dict]) -> bytes:
    """One page as JPEG. Only pixels are copied, so nothing from the source files' metadata comes along."""
    sheet = Image.new("RGB", (COLS * CELL, ROWS * (CELL + LABEL)), "white")
    pen, font = ImageDraw.Draw(sheet), ImageFont.load_default(24)
    for i, it in enumerate(page):
        x, y = i % COLS * CELL, i // COLS * (CELL + LABEL)
        if it["proxy"]:  # without one the cell stays blank and keeps its label
            with Image.open(gfdb.GF_DATA / it["proxy"]) as im:
                im = im.convert("RGB")
                im.thumbnail((CELL - 4, CELL - 4), Image.Resampling.LANCZOS)
            sheet.paste(im, (x + (CELL - im.width) // 2, y + (CELL - im.height) // 2))
        pen.text((x + CELL // 2, y + CELL + LABEL // 2), it["cell"], "black", font, anchor="mm")
    data = io.BytesIO()
    sheet.save(data, "JPEG", quality=88)
    return data.getvalue()


def clear(db) -> None:
    """Take the old pages away first: they may show something that has been blocked since."""
    for old in (gfdb.GF_DATA / "sheets").glob("sheet-*.jpg"):
        old.unlink()
    (gfdb.GF_DATA / "sheets/index.tsv").unlink(missing_ok=True)
    db.execute("UPDATE candidates SET sheet=NULL, sheet_cell=NULL WHERE clip_id IS NULL")


def build(db) -> list[str]:
    out = gfdb.GF_DATA / "sheets"
    clear(db)
    while todo := items(db):
        pages = [todo[i:i + COLS * ROWS] for i in range(0, len(todo), COLS * ROWS)]
        drawn = [draw(p) for p in pages]
        names = [f"sheet-{n:03d}.jpg" for n in range(1, len(pages) + 1)]
        db.execute("BEGIN IMMEDIATE")
        try:
            if items(db) != todo:  # a decision, flag or pick changed while drawing: draw again
                db.execute("ROLLBACK")
                continue
            out.mkdir(exist_ok=True)
            for name, data in zip(names, drawn):
                (out / name).write_bytes(data)
            db.executemany("UPDATE candidates SET sheet=?, sheet_cell=? WHERE media_id=? AND clip_id IS NULL",
                           [(name, it["cell"], it["id"]) for name, page in zip(names, pages) for it in page])
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            for name in names:
                (out / name).unlink(missing_ok=True)
            raise
        return names
    raise SystemExit("candidates has no still to show; run `score.py select` first")


def orientation(proxy) -> str:
    """Of the proxy, because that is upright; sizes in media may not be."""
    with Image.open(proxy) as im:
        w, h = im.size
    return "square" if abs(w - h) <= 0.02 * max(w, h) else "landscape" if w > h else "portrait"


def write_index(db) -> int:
    """One line per cell. No path, date, place or file name of a photo goes in."""
    lines = ["sheet\tcell\tmedia_id\tkind\torientation\tfamily\tface_share"]
    pool = {r["id"]: r for r in score.load_pool(db)[0]}
    for sheet, cell, mid, kind, proxy in db.execute(
            """SELECT c.sheet, c.sheet_cell, m.id, m.kind, m.proxy_path FROM candidates c JOIN media m ON m.id=c.media_id
               WHERE c.clip_id IS NULL AND c.sheet IS NOT NULL ORDER BY c.sheet, c.age_month, c.rank"""):
        shape = orientation(gfdb.GF_DATA / proxy)
        r = pool[mid]
        family = "yes" if any(p in r["company"] for p in score.PARENTS) else "no"
        share = f"{r['box'][2] * r['box'][3]:.4f}" if r["box"] else ""
        lines.append(f"{sheet}\t{cell}\t{mid}\t{kind}\t{shape}\t{family}\t{share}")
    (gfdb.GF_DATA / "sheets/index.tsv").write_text("\n".join(lines) + "\n")
    return len(lines) - 1


def main() -> None:
    db = score.open_db()
    names = build(db)
    print(f"{len(names)} sheets written, {write_index(db)} cells in index.tsv")


if __name__ == "__main__":
    sys.exit(main())
