"""Rank the videos by how likely they show the child, from index.db alone. Writes p_video_plan.

  video_plan.py          rebuild the plan and print the report tables

A re-run after more stills were matched, or after a role changed, only changes the order of what is left to scan.
"""
import bisect
from collections import defaultdict
from datetime import datetime

import gfdb
from gapfill import case_twins, write

SCHEMA = """
CREATE TABLE IF NOT EXISTS p_video_plan (
  media_id INTEGER PRIMARY KEY, priority INTEGER NOT NULL,  -- 1 best .. 4; 9 = do not scan
  scan_rank INTEGER,                                        -- 1 = scan first; NULL for priority 9
  reason TEXT NOT NULL, nearest_s INTEGER,                  -- seconds to the nearest child still
  near_stills INTEGER, day_stills INTEGER);                 -- child stills within 10 minutes / on the same day
"""
NEAR_S, HOUR_S, CHILD_DAY = 600, 3600, 10
CHILD_STILLS = """SELECT DISTINCT m.id, m.taken_at FROM media m JOIN faces f ON f.media_id=m.id
  JOIN group_decisions g ON g.group_id=f.group_id AND g.role='child' WHERE m.kind<>'video'"""


def seconds(taken_at: str) -> float:
    return (datetime.fromisoformat(taken_at[:19]) - datetime(2000, 1, 1)).total_seconds()


def judge(nearest, near, day) -> tuple[int, str]:
    if nearest <= NEAR_S:
        return 1, "child still within 10 min"
    if nearest <= HOUR_S:
        return 2, "child still within 1 h"
    if day >= CHILD_DAY:
        return 2, f"{CHILD_DAY}+ child stills that day"
    if day:
        return 3, "1-9 child stills that day"
    return 4, "no child still that day"


def build(db) -> None:
    stills = [t for _, t in db.execute(CHILD_STILLS)]
    if not stills:
        raise SystemExit("no still shows the child: are the group roles set?")
    times, days = sorted(map(seconds, stills)), defaultdict(int)
    for t in stills:
        days[t[:10]] += 1
    born = (db.execute("SELECT value FROM meta WHERE key='child_birthday'").fetchone() or [min(stills)[:10]])[0]
    unsafe, copies, rows = case_twins(db), defaultdict(list), []
    for mid, path, taken, dur, size in db.execute(
            "SELECT id, path, taken_at, duration_s, bytes FROM media WHERE kind='video' ORDER BY id"):
        t = seconds(taken)
        i = bisect.bisect(times, t)
        nearest = int(min(abs(t - x) for x in times[max(0, i - 1):i + 1]))
        near = bisect.bisect_right(times, t + NEAR_S) - bisect.bisect_left(times, t - NEAR_S)
        day = days.get(taken[:10], 0)
        priority, reason = judge(nearest, near, day)
        if taken[:10] < born:
            priority, reason = 9, "before the birthday"
        elif path in unsafe:
            priority, reason = 9, "letter-case twin"
        elif dur is not None and dur < 3:
            priority, reason = 9, "shorter than 3 s"
        elif path.rsplit("/", 1)[1].startswith("ScreenRecording"):
            priority, reason = 4, "screen recording"
        rows.append([mid, priority, None, reason, nearest, near, day, taken[:7]])
        if priority < 9 and size and dur:
            copies[size, dur].append(rows[-1])
    for same in copies.values():  # same length and same size to the byte: keep the one with the best evidence
        for r in sorted(same, key=lambda r: (r[1], r[4], r[0]))[1:]:
            r[1], r[3] = 9, "copy of another video"
    # Inside a priority every month gets its best video first, then its second best, and so on.
    turn = defaultdict(int)
    order = []
    for r in sorted((r for r in rows if r[1] < 9), key=lambda r: (r[1], -r[5], r[4], r[0])):
        turn[r[1], r[7]] += 1
        order.append((r[1], turn[r[1], r[7]], r[7], r))
    for n, (*_, r) in enumerate(sorted(order, key=lambda o: o[:3]), 1):
        r[2] = n
    write(db, [("DELETE FROM p_video_plan WHERE media_id>=?", [(0,)]),
               ("INSERT INTO p_video_plan VALUES (?,?,?,?,?,?,?)", [r[:7] for r in rows])])


def table(head, rows) -> None:
    print("\n| " + " | ".join(head) + " |\n|" + "---|" * len(head))
    for r in rows:
        print("| " + " | ".join("" if v is None else str(v) for v in r) + " |")


def report(db) -> None:
    years = [y for y, in db.execute("SELECT DISTINCT substr(taken_at,1,4) FROM media WHERE kind='video' ORDER BY 1")]
    each = ", ".join(f"sum(substr(m.taken_at,1,4)='{y}')" for y in years)
    base = """count(*), round(sum(m.duration_s)/3600,1), round(sum(m.bytes)/1e9,1), sum(p.day_stills=0), sum(m.duration_s IS NULL)
              FROM p_video_plan p JOIN media m ON m.id=p.media_id"""
    head = [*years, "videos", "hours", "GB", "no child still that day", "no duration"]
    table(["priority", *head], db.execute(f"SELECT p.priority, {each}, {base} GROUP BY 1").fetchall()
          + db.execute(f"SELECT 'total', {each}, {base}").fetchall())
    table(["priority", "reason", *head], db.execute(f"SELECT p.priority, p.reason, {each}, {base} GROUP BY 1,2").fetchall())
    table(["priority", "months covered"], db.execute("""SELECT p.priority, count(DISTINCT substr(m.taken_at,1,7))
          FROM p_video_plan p JOIN media m ON m.id=p.media_id GROUP BY 1""").fetchall())


def main() -> None:
    db = gfdb.connect()
    db.executescript(SCHEMA)
    build(db)
    report(db)


if __name__ == "__main__":
    main()
