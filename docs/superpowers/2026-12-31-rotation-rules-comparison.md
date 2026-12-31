# Rotation rules: before and after

Eight weeks from the end of the live plan of 2026-12-31, on a copy of hugo's plan, airing
history, epoch and clock, seed 0. Spec: `specs/2026-12-31-rotation-rules-design.md`.

- **A:** code at `69d5f7f6` with the live clock.
- **B:** this branch with `exclude_adjacent = true` on `early-variety` and `afternoon-variety`.
- **Voiced:** the 1,940 shows airable today. **All delivered:** 4,124 shows, as if the pending ones
  were voiced, with profiles from `emcee status --json`.

| | Voiced A | Voiced B | All A | All B |
|---|---|---|---|---|
| Shows | 608 | 611 | 678 | 682 |
| Artist back within 18 h (not Grateful Dead) | 17 | **0** | 11 | **0** |
| Shows from a neighboring block's profile | 20 | **0** | 21 | **0** |
| Variety blocks repeating a profile, of 169 | 11 | **0** | 19 | **0** |
| Missed block starts | 0 | 0 | 0 | 0 |
| Fill minutes | 0 | 0 | 0 | 0 |
| Repeats of aired shows | 257 | 256 | 119 | 113 |
| One live planning step, median | 0.04 s | 0.04 s | 0.10 s | 0.11 s |

No repeat came back in under 45 days in any run (worked out from the saved results, not printed by the script).

Planning times above are with concert breaks off. The final review also timed single steps, old against new: with
concert breaks on, 0.058 s and 0.062 s; on the implicit all-day clock, used only when no clock file loads, 0.79 s
and 1.21 s, or 1.48 s and 2.34 s with concert breaks (all on the Mac; hugo may be slower).

Never-aired shows left after the eight weeks:

| Profile | Voiced A | Voiced B | All A | All B |
|---|---|---|---|---|
| americana | 33 | 30 | 232 | 236 |
| bluegrass | 67 | 68 | 237 | 230 |
| dead | 83 | 86 | 220 | 219 |
| dead-family | 13 | 13 | 196 | 197 |
| dead-tribute | 23 | 23 | 261 | 259 |
| funk | 32 | 30 | 121 | 118 |
| garcia | 30 | 29 | 95 | 90 |
| indie | 12 | 17 | 184 | 189 |
| jam | 241 | 236 | 284 | 282 |
| jazz | 55 | 53 | 71 | 71 |
| livetronica | - | - | 304 | 300 |
| phish | 76 | 77 | 148 | 147 |
| southern | 62 | 61 | 324 | 329 |

## Against the spec's expectations

All hold: adjacent-profile shows at 0, artist returns and repeated profiles down (to 0), missed starts
no worse, planning time unchanged. Repeats did not rise. No 16:30 profile runs down noticeably faster,
and bluegrass gains nothing measurable from leaving Early Variety.

Run over December's real airings (to 12-30), the counter gives the spec's figures: 152 variety shows, 90
blocks, 22 adjacent-profile shows, 14 blocks repeating a profile. It counts 13 returns across midnight; the
spec's 14 included one planned for 12-31.

## Found on the way: why shows repeat while new ones wait

Not caused or changed by these rules. The figures in this section are one-off analyses of the saved results and an
in-memory change to `rules.AIRED_CEILING`, with no command in the repo. In "All B", 113 of 682 shows are repeats although every profile has
never-aired shows left.

- 68 are on-this-day picks: the weight (+3.0) applies to a show already aired too.
- Most of the rest come from landing. A show rested 45 days or more scores 0.9 against 1.0 for a never-aired one,
  so it loses 0.1, while landing at the edge of the next block's window costs up to 0.5. A rested show
  that lands closer to the nominal time wins. With the 0.9 lowered to 0.4 in memory, repeats fell from 113 to 71
  (all delivered) and from 256 to 137 (voiced), still with no missed start.

## Commands

    H=~/.llama-harness/rotation-rules; C=packages/transmitter/scripts/compare_rotation.py
    git archive 69d5f7f6 packages/transmitter/src | tar -x -C $H/old
    # A: PYTHONPATH=$H/old/packages/transmitter/src, --clock $H/inputs/ws/clock.toml
    # B: no PYTHONPATH, --clock $H/inputs/clock-b.toml
    ./.venv/bin/python $C project --library eligible|delivered --root /Volumes/lma-radio/delivered \
        --workspace $H/inputs/ws --clock ... --profiles $H/inputs/emcee-status.json --cache-dir $H --out ...
    ./.venv/bin/python $C check --aired $H/inputs/aired-2026-12-30.jsonl --since 2026-12-01 \
        --clock $H/inputs/ws/clock.toml --profiles ... --root ... --cache-dir $H

Interstitials are left out of every run (a few seconds a break). Tests: the four packages' suites pass on the
Mac, and the scheduler, clock, history, pipeline and service tests also on Python 3.11.15.
`scripts/test-in-debian12.sh` was not run: Docker was not running.
