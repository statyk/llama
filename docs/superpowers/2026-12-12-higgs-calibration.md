# Higgs Audio v3 4B 8-bit runaway-guard calibration (2026-12-12)

Measured constants for `HIGGS_AUDIO_V3_4B_8BIT` in `packages/emcee/src/emcee/tts/registry.py`, replacing the provisional ones. Data: `docs/superpowers/2026-12-12-higgs-calibration-data-defaults.json` (shipped) and `docs/superpowers/2026-12-12-higgs-calibration-data-reference.json` (recorded). Clips stay in `~/tts-bakeoff/round2/calib-higgs/clips-{defaults,reference}/` (scratch, not committed). Method as in `2026-10-12-mlx-audio-calibration.md` and `2026-12-11-mlx-audio-0610-calibration.md`.

## Setup
| item | value |
|---|---|
| date | 2026-12-12; production paused 17:05:53 EST, restored 17:35:34 EST |
| server | mlx-audio 0.6.10 (`~/.mlx-audio/venv-0.6.10`), http://127.0.0.1:8000 (launchd `com.lma-radio.mlx-audio`); kickstarted 17:34:45 for memory check B (pid 75931 -> 34471) |
| model folder | `~/.mlx-audio/models/higgs-audio-v3-4b-8bit` (4.4 GB), copied from `~/tts-bakeoff/round2/models/higgs-v3-4b-8bit` (file sizes identical) |
| STT | `mlx-community/whisper-large-v3-turbo-asr-fp16` only |
| units | per run: 50 sentences + 3 unchunked phil_ex segments (510 / 920 / 1195-1200 chars); texts sampled from the station dj_notes (a different sample per run) |
| driver | `~/tts-bakeoff/round2/calib-higgs/t15-driver.sh` (log `driver.log`) |

### Rebuilding the model folder
Convert `bosonai/higgs-audio-v3-tts-4b` with `mlx_audio.convert -q --q-bits 8 --q-group-size 64`. Then copy the 528 codec tensors from the bf16 `model.safetensors` into `codec.safetensors` and add them to the index. Without that, loading fails with `No safetensors with codec prefix 'tied.embedding.modality_embeddings.0.model.'`.

## Frame rate
Method: `--measure-frame-rate`, two requests with `max_tokens` 100 and 200 -> 3.72 s and 7.72 s, so frame_rate_hz = 100 / (7.72 - 3.72) = **25.0**. Identical on the freshly restarted server. Both data files record `frame_rate_hz` 25.0, matching the shipped value.

## Operator listen (Shawn, 2026-12-12)
- defaults 024 (sentence phil_ex, 1.58x the voice's median s/char): fine, not a defect.
- defaults 052 (1195-char segment, 116.8 s): DEFECT. "Starts ok for the first 33s, then silence, gibberish, and more silence."
- reference 051 (920-char segment, 45.3 s, recall 0.80): DEFECT (truncation). "Mostly fine but seems to cut off mid-sentence at the end. Cadence also a bit awkward but that's not something a guard can catch."
- reference 052 (1200-char segment, 18.8 s, recall 0.24): DEFECT (truncation). "Sounds fine but cuts off abruptly, surely not 1200 chars."

The data files were re-derived after the listen with `--reuse --defects 52` (defaults) and `--reuse --defects 51,52` (reference).

## Constants

### At the defaults 0.7 / 0.95 / 40 (SHIPPED)
| constant | value |
|---|---|
| frame_rate_hz | 25.0 |
| cap_floor_s | 5.0 |
| cap_s_per_char | 0.10 |
| max_floor_s | 2.0 |
| max_s_per_char | 0.10 |
| min_s_per_char | 0.035 |
| min_slack_s | 0.5 |
| cap_margin_s | 1.0 |

Verification thresholds derived (whisper): MISS_FLOOR 2, MISS_FRACTION 0.3, EXTRA_FLOOR 4, EXTRA_FRACTION 0.25. No ceiling exceeded; guard clean_failures []; verify clean_failures []; defects_passing []. Sentence s/char (n=50): min 0.0410, median 0.0598, max 0.0931.

Not shipped: the verification thresholds in `verify.py` (lines 31-34) are global, currently 2 / 0.15 / 4 / 0.25 (MISS_FLOOR / MISS_FRACTION / EXTRA_FLOOR / EXTRA_FRACTION, set for Qwen), and this task leaves them unchanged. At MISS_FRACTION 0.15 Higgs verification is stricter than this derivation (0.3) and may false-reject clean takes; per-model thresholds are out of scope for this plan.

Before the operator classified unit 52 as a defect, the mechanical derivation was max_s_per_char 0.125 and MISS_FRACTION 0.7 (above the 0.4 ceiling), both driven by that one defective clip.

### At the reference 1.0 / 1.0 / 0 (RECORDED, not shipped)
| constant | value |
|---|---|
| frame_rate_hz | 25.0 |
| cap_floor_s | 5.0 |
| cap_s_per_char | 0.08 |
| max_floor_s | 2.0 |
| max_s_per_char | 0.08 |
| min_s_per_char | 0.035 |
| min_slack_s | 0.5 |
| cap_margin_s | 1.0 |

Thresholds: MISS_FLOOR 2, MISS_FRACTION 0.25, EXTRA_FLOOR 4, EXTRA_FRACTION 0.25. No ceiling exceeded; clean_failures []; defects_passing [51]. Sentence s/char (n=50): min 0.0416, median 0.0627, max 0.0790. These are ready to swap in together with the sampling default (the constants and the sampling are one calibrated point; do not move one without the other). Likewise its derived MISS_FRACTION 0.25 is not shipped: `verify.py` stays global at 0.15.

The script's known-runaway checks (qwen3tts-0.6b cut clip, chatterbox) are still caught at both settings.

### Findings
- Both long reference-setting segments truncated: unit 51 was cut mid-sentence at 45.3 s of 920 chars, unit 52 stopped at 18.8 s of 1200 chars.
- Unit 51 (a truncation, recall 0.80) PASSES both the derived guard and verification (defects_passing [51]): a too-short clip that the min_s_per_char bound and MISS_FRACTION 0.25 do not catch. Re-check this before any switch to 1.0/1.0/0.
- The shipped guard does NOT catch the one defect seen at the shipped setting: defaults unit 52 (1195 chars, 116.76 s; operator: "33 s ok, then silence, gibberish") has a token cap of 3113 tokens = 124.5 s and a long limit of 2.0 + 0.10 x 1195 = 121.5 s, so `guard_problem` returns None for it. Only verification catches it (recall 0.552), and verification is off by default, so a long-chunk collapse would air unless `[tts.verify]` is on; `defects_passing []` means the guard OR the thresholds fail it, not that the guard did.
- emcee chunks by paragraph by default, so whole 900-1200-char unchunked segments are the stress case, not the normal path.
- Shawn's remark on reference 051, an awkward cadence, is not something a guard can catch.

## Preflight cap check (`PREFLIGHT_MAX_TOKENS = 200`)
`PREFLIGHT_TEXT` = "Good evening, and welcome to the show." has `text_units` = 38. With the shipped constants the guard maximum is max_floor_s + max_s_per_char * 38 = 2.0 + 0.10 * 38 = 5.8 s, plus cap_margin_s 1.0 = 6.8 s. The cap is 200 / 25.0 = 8.0 s, which exceeds 6.8 s, so the check passes and no per-model preflight cap was added. (At the reference constants the maximum is 2.0 + 0.08 * 38 + 1.0 = 6.04 s, also under 8.0 s.) A test pins this.

## Memory (spec premise: Qwen ~12 GB peak generating; Higgs 8-bit ~9-9.5 GB peak)
| check | result |
|---|---|
| A: first Higgs generation after a Qwen session (pid 75931, Qwen resident then cleared) | poll peak phys_footprint 10.09 GB (10092544000 B); end 6273 MB |
| during the full calibration renders (same pid) | poll peak "12 GB" at both settings; the footprint prints whole GB at that size, so 11.5-12.5 GB. These runs include the 117 s defective segment |
| B: fresh server restart (pid 34471) | poll peak 8.48 GB (8482979840 B); end 5905 MB |
| B + STT: Higgs and whisper both loaded (`--stt-while-loaded`) | poll peak 8.63 GB overall (8628731904 B); STT phase peak 8.00 GB (8002732032 B); end 6564 MB |

Reading: a fresh server matches the premise (about 8.5 GB). After a Qwen session the same Higgs generation peaks about 1.6 GB higher (10.1 GB), and long unchunked renders reach about 12 GB. Higgs plus whisper fits (8.6 GB). The runbook's kickstart advice stands.

## Outside the calibrated points
A setting outside both calibrated points (0.7/0.95/40 and 1.0/1.0/0), a different model folder or quantization, or a different mlx-audio version: re-run the calibration check first.
