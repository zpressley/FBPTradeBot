# Minor league fantasy: analysis lab

Exploration for a minor league fantasy game that would run on the website outside the dynasty
league (Zach, 2026-12-13). Nothing here touches the dynasty league's data or database.

`pull_stats.py` reads the public MLB Stats API, which carries every affiliated minor league
(AAA, AA, High-A, Single-A) with the same live game data as the majors. It saves player lines to
`out/` as gzipped JSON lines; the workflow "MiLB stats pull" saves them to the `milb-data` branch
so the main branch stays small.
