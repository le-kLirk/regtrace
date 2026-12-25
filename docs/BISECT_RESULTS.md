# Triage and bisect results on the planted bugs

Made by `python -m planted.score_bisect` on 09 Dec 2026. Triage reruns each side 5 times; the bisector confirms the guilty commit 3 out of 3 times.
The answers come from planted/answers.json (docs/PLANTED_BUGS.md). The tools never see that file.

## Summary

| Measure | Result |
| --- | --- |
| Triage right (REAL, FLAKY or ENV_DRIFT) | 12/12 |
| Right guilty commit (real bugs) | 10/10 |
| Right author (real bugs) | 10/10 |
| Guilty commit confirmed 3/3 (real bugs) | 10/10 |
| Nobody blamed for flaky and environment bugs | 2/2 |
| Everything right | 12/12 |
| Average time per bug (triage plus bisect) | 20 s |
| Slowest bug | P07, 24 s |

## Each bug

| Bug | Expected | Triage | Right | Guilty commit (expected) | Found | Right | Author right | Confirmed | Skipped | Triage s | Bisect s | Total s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P01 | REAL | REAL | yes | 835d75db | 835d75db | yes | yes | yes | - | 13 | 10 | 23 |
| P02 | REAL | REAL | yes | 553519bc | 553519bc | yes | yes | yes | - | 10 | 9 | 19 |
| P03 | REAL | REAL | yes | b37b6af5 | b37b6af5 | yes | yes | yes | - | 10 | 9 | 18 |
| P04 | REAL | REAL | yes | 24502a80 | 24502a80 | yes | yes | yes | - | 11 | 8 | 19 |
| P05 | REAL | REAL | yes | 12f87be0 | 12f87be0 | yes | yes | yes | - | 10 | 10 | 20 |
| P06 | REAL | REAL | yes | d7279b24 | d7279b24 | yes | yes | yes | - | 13 | 11 | 24 |
| P07 | REAL | REAL | yes | e485b00f | e485b00f | yes | yes | yes | - | 13 | 11 | 24 |
| P08 | REAL | REAL | yes | 474f02f7 | 474f02f7 | yes | yes | yes | - | 14 | 9 | 23 |
| P09 | REAL | REAL | yes | 416a4355 | 416a4355 | yes | yes | yes | - | 11 | 11 | 22 |
| P10 | REAL | REAL | yes | b26b52d1 | b26b52d1 | yes | yes | yes | - | 12 | 10 | 22 |
| P11 | FLAKY | FLAKY | yes | none | none | yes | - | - | - | 13 | 0 | 13 |
| P12 | ENV_DRIFT | ENV_DRIFT | yes | none | none | yes | - | - | - | 14 | 0 | 14 |

## Commits that cannot be tested

- P04: commit 1652e34b cannot be installed. The bisector never had to test it, so it did not need to skip it.
