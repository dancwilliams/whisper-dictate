# Cohere Transcribe 2.0 and Nano against Whisper, 2026-12-24

Whisper is large-v3-turbo. Cohere ran in `clean` mode (fillers dropped) unless marked
verbatim. `whisper-hotwords` got the 400-character static list. CI is the 95% paired
bootstrap interval, over clips, of the WER difference from plain Whisper; an interval
that spans 0 is a tie. Recall is before / after the glossary.

## Wispr Flow export: 198 clips, 41.0 minutes

| candidate | WER % | CI | domain recall (of 113) | garbage |
|---|---|---|---|---|
| whisper | 7.1 | | 98 / 103 | 0 |
| whisper-hotwords | 6.5 | -1.20 to -0.08 | 103 / 105 | 1 |
| cohere-2 | 6.9 | -0.85 to +0.41 | 99 / 104 | 0 |
| cohere-2-nano | 7.0 | -0.77 to +0.54 | 98 / 102 | 0 |
| cohere-2-verbatim | 8.1 | +0.33 to +1.68 | 99 / 104 | 0 |
| cohere-2-nano-verbatim | 8.2 | +0.39 to +1.81 | 98 / 102 | 0 |

## Corrections bank: all 104 clips, 23.4 minutes

| candidate | WER % | CI | domain recall (of 33) | garbage |
|---|---|---|---|---|
| whisper | 6.0 | | 4 / 15 | 0 |
| whisper-hotwords | 5.8 | -0.78 to +0.41 | 10 / 15 | 0 |
| cohere-2 | 5.7 | -1.15 to +0.69 | 10 / 17 | 0 |
| cohere-2-nano | 6.7 | -0.15 to +1.64 | 7 / 11 | 0 |
| cohere-2-verbatim | 6.2 | -0.67 to +1.16 | 10 / 17 | 0 |
| cohere-2-nano-verbatim | 7.1 | +0.19 to +1.98 | 7 / 12 | 0 |

## Speed: first 40 Wispr clips, one model at a time

| candidate | p50 s | p90 s | cold s | VRAM GB |
|---|---|---|---|---|
| whisper | 0.21 | 0.46 | 1.9 | 2.32 |
| cohere-2 | 0.23 | 0.46 | 5.5 | 5.06 |
| cohere-2-nano | 0.13 | 0.27 | 3.6 | 1.41 |

## Caveats

- Accuracy runs shared the GPU, so their latencies were discarded.
- The hotword list was mined from the Wispr export, which flatters it on that corpus.
- Corrections-bank references started as Whisper output, which favors Whisper there.
- Whisper was 8.7 WER with 2 garbage clips in November, before f651ec9 dropped loops.
- Run under the lockfile's transformers 5.27.1; 2.0 needs 5.27.0 or later.
- The intervals and after-glossary recall came from a throwaway script, not `bench_asr.py`.
