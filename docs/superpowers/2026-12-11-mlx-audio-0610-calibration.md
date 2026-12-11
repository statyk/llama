# Qwen 1.7B bf16 runaway-guard re-check on mlx-audio 0.6.10 (2026-12-11)

Measurement only; no code/constants/config changed. Data: `docs/superpowers/2026-12-11-mlx-audio-0610-calibration-data.json` (rescored). Clips, the pre-rescore copy and the rescore stdout: `~/tts-bakeoff/round2/calib-0610/` (scratch). Compared against `2026-10-12-mlx-audio-calibration.md`.

## Setup
| item | value |
|---|---|
| date | render 00:34:46-~00:43, transcribe to 00:48, rescore 00:48 (EST) |
| host | M4 Mac mini 16 GB, load avg ~2.0, production server paused; 0.6.10 server pid 16089 footprint 4.8 GB (peak 14 GB) |
| server | mlx-audio 0.6.10 (~/.mlx-audio/venv-0.6.10), http://127.0.0.1:8001 |
| TTS model | mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16, unseeded, server defaults |
| STT | mlx-community/whisper-large-v3-turbo-asr-fp16 only; no Voxtral |
| text source | station root dj_notes: 3719 manifests, 1359 with dj_notes, 3474 texts, 41400 sentences (October: 258 manifests, 376 texts, 3904 sentences) |
| units | 50 sentences + 3 segments (510/920/1195 chars), 53 total (October 63 incl. 10 Voxtral) |

## Commands
run 1: scripts/mlx_audio_calibrate.py --url http://127.0.0.1:8001 --stt-model <whisper> --server-pid 16089 --clips-dir <clips> --out <data>
rescore: same + --reuse --rescore --max-s-per-char 0.09 (stdout in rescore-stdout.txt)

## Results

Re-checked independently (root, 2026-12-11 00:55): `guard_problem` with the current `CALIBRATED_MODELS` entry over all 53 units: 0 failures; sentence s/char max 0.0887, min 0.0392. **Decision: constants unchanged; production moved to 0.6.10.** The script's optional min_s_per_char 0.04 -> 0.03 and the verify.py MISS_FRACTION re-derivation were not adopted (no too-short clip heard; the MISS jump traces to German names in one unit).

# calib handback

VERDICT: YES (holds, with thin headroom noted). On 0.6.10 the October Qwen constants (max 0.09 / floor 2.0, cap_floor 5.0, min 0.04) pass all 53 Qwen units, no runaway, no false rejection. Durations run ~8% longer per char than October and one short unit sits 7% above the min bound.

Runs: render 00:34:46-~00:43 (544 s summed wall, October 1025 s), transcribe done 00:48, rescore 00:48. rc 0, no errors, no interruptions.

Guard failures (current CALIBRATED_MODELS, max_tokens_for per unit):
- 0.6.10: 0 of 53 (50 sentence + 3 segment). 0 loops, all render_status ok. Max wall 58 s.
- October: 0 of 53 Qwen units (10 Voxtral excluded; no guard for those). Same.
- No capped/runaway clip in 0.6.10 (the 102 s/75 char bake-off event did not reproduce in 53 renders).

s/char (sentence, n=50; October | 0.6.10):
- median 0.0552 | 0.0595; p90 0.0646 | 0.0716; p99 0.0840 | 0.0887; max 0.0840 | 0.0887 (unit 8, phil_ex, 64 ch, 5.68 s); min 0.0447 | 0.0392 (unit 39, billgraham2, 151 ch, 5.92 s).
- segments (n=3): October 0.0536-0.0557 (698/999/1200 ch); 0.6.10 0.0507-0.0577 (510/920/1195 ch), median 0.0549 | 0.0549.
Headroom: worst unit vs max limit = 0.735 of limit (Oct 0.712), i.e. still under the 0.8 rule. Worst vs min bound = 1.07x (Oct 1.25x; rule wants 1.25x): unit 39 (151 ch, min bound 5.55 s, got 5.92 s) and unit 47 (194 ch, 8.40 s) are the near-misses.

Same text set? No. Zero overlap in sentences and segments: the script samples the station's dj_notes, which grew from 376 to 3474 texts since October. So the comparison is distributional, not paired. Voice mix is the same plan (phil_ex + 4 clones).

Recommended constants (script, 0.6.10) vs current:
- derived: cap_floor 5.0, max_floor 2.0, max_s_per_char 0.085 (cap_s_per_char 0.085), min_s_per_char 0.03, min_slack 0.5, cap_margin 1.0. October derived 0.08 / min 0.04. Current: 0.09 / 0.09 / min 0.04.
- With --max-s-per-char 0.09 the script's adopted guard = current except min_s_per_char 0.03 (current 0.04). guard_checks clean_failures: [] on the adopted guard.
- Current 0.09/2.0/5.0 does not false-reject any normal 0.6.10 unit and misses no flagged one. Current min 0.04 passes all units but with only ~7% slack (rule asks 25%); the script would lower it to 0.03. Optional, not required: min only catches too-short clips, nothing heard was short.
- The script's known-runaway checks (qwen3tts-0.6b cut clips, chatterbox) are still caught by the adopted guard (they print "capped runaway" / over long limit), same as October.

Flagged for operator listen (3, none defect by default, all mechanical): 
- 8 sentence phil_ex "...starting off with Long Way." 5.68 s, 1.51x voice median s/char, recall 1.0: /Users/shawn/tts-bakeoff/round2/calib-0610/clips/008-sentence-phil_ex.wav
- 10 sentence phil_ex "Grünspan sits on Große Freiheit..." recall 0.667 (ASR on German names): .../clips/010-sentence-phil_ex.wav
- 19 sentence kurt1 "Next come I Am the Moon, and Kebbi Williams..." recall 0.778 ("come on the moon"): .../clips/019-sentence-kurt1.wav

Verification thresholds (verify.py currently MISS_FLOOR 2, MISS_FRACTION 0.15, EXTRA_FLOOR 4, EXTRA_FRACTION 0.25): 0.6.10 derived 2 / 0.50 / 4 / 0.25 (Whisper, all and mlx-only), with "ceilings_exceeded: MISS_FRACTION 0.5 > 0.4". October's Whisper derivation was 2 / 0.15 / 4 / 0.25 (identical to current). The jump in MISS_FRACTION is driven by the new sample's German/rare-name sentences (unit 10) plus ASR misses, not by TTS defects; clean_failures [] and defects_passing [] at the derived values. Flag for the operator: the thresholds derivation is sample-sensitive; current 0.15 would fail unit 10 (recall 0.67) if it is judged clean, so the listen on units 10/19 decides it. I changed nothing.

Server log (~/.mlx-audio/server-0610.log, read-only): during my window only 200s/204s and tqdm progress. One pre-existing 500 on /v1/audio/speech (port 58954, before my run): Higgs v3 codec load fails, "TypeError: data type 'bfloat16' not understood" then "ModuleNotFoundError: No module named 'torch'" (the known Higgs codec issue, unrelated to Qwen). Transformers warnings about qwen3_tts model type and Whisper tokenizer clean_up_tokenization_spaces, harmless. Calibration's initial unload of Whisper/Qwen returned 404 (nothing loaded), as expected.

Deviations: none from the brief. --artefacts omitted as instructed. I copied the pre-rescore data to calibration-data-0610.run1.json (extra file in the calib-0610 dir). Foreground sleeps over 180 s are auto-backgrounded by the harness, so polling used shorter chunks.

Files: /Users/shawn/tts-bakeoff/round2/calib-0610/{notes.md,calibration-data-0610.json,calibration-data-0610.run1.json,rescore-stdout.txt,clips/}; log $D/calib/calib.log.
