#!/usr/bin/env python3
"""Benchmark ASR candidates on Dan's own recorded dictations.

The choice of recognizer is made here, on 200 real clips from the Wispr Flow
export, not on a leaderboard. Each candidate is scored on word error rate,
recall of the domain terms that actually matter, latency, VRAM, how long a cold
reload costs, and how often it emits garbage.

    uv run python scripts/bench_asr.py
    uv run python scripts/bench_asr.py --candidates whisper,whisper-hotwords
    uv run python scripts/bench_asr.py --limit 20        # a quick pass
    uv run --with "onnx-asr[gpu,hub]" python scripts/bench_asr.py --candidates parakeet-v3

The second corpus is your own corrections bank (Fix last dictation), scored on
the hold-out split that finetune_whisper.py never trains on. --model takes a
size name or a CTranslate2 folder, so a tuned model is benchmarked the same way:

    uv run python scripts/bench_asr.py --corpus corrections
    uv run python scripts/bench_asr.py --corpus corrections --model large-v3-turbo \\
        --model ~/.whisper_dictate/models/personal-2026-11-01

Stdlib + numpy; the candidates themselves are imported lazily, so a missing
torch only costs you that candidate.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import statistics
import time
import wave
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from finetune_whisper import CORRECTIONS, TRAINING, is_holdout

EXPORT = Path(r"C:\Users\Dan Williams\wispr-flow-export")
DEFAULT_MODEL = "large-v3-turbo"
SAMPLE_RATE = 16000

# Whisper encodes hotwords into its prompt context and truncates at
# max_length // 2 (~220 tokens). Budget in chars, ~4 chars/token.
HOTWORD_CHAR_BUDGET = 800

WORD = re.compile(r"[a-z0-9']+")


# ----------------------------------------------------------------------------
# Corpus
# ----------------------------------------------------------------------------
@dataclass
class Clip:
    path: Path
    reference: str
    seconds: float


def read_wav(path: Path) -> np.ndarray:
    """16 kHz mono int16 on disk -> float32 in [-1, 1], which is what both
    backends want."""
    with wave.open(str(path), "rb") as fh:
        frames = fh.readframes(fh.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def normalize(text: str) -> list[str]:
    """Lowercase, drop punctuation. Scoring formatting differences would measure
    the formatter, not the recognizer."""
    return WORD.findall((text or "").lower())


def reference_for(row: dict) -> str | None:
    """What the clip should have said.

    editedText is the user's own correction and so the better reference - but it
    sometimes contains unrelated typing that happened after the paste. A low
    token-sequence similarity to formattedText means the edit was no longer about
    this dictation, so fall back.
    """
    formatted = (row.get("formattedText") or "").strip()
    edited = (row.get("editedText") or "").strip()
    if not formatted and not edited:
        return None
    if edited and formatted:
        if SequenceMatcher(None, normalize(formatted), normalize(edited)).ratio() >= 0.5:
            return edited
        return formatted
    return edited or formatted


def load_clips(
    export: Path, limit: int | None = None, corpus: str = "wispr", split: str = "holdout"
) -> list[Clip]:
    """The Wispr export, or the corrections bank where the reference is the
    hand correction and `split` keeps only the clips training never sees."""
    if corpus == "corrections":
        source, audio_dir = CORRECTIONS, TRAINING
    else:
        source, audio_dir = export / "history.jsonl", export / "audio"
    clips: list[Clip] = []
    if not source.exists():
        return clips
    with source.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            name = row.get("audio_file")
            if not name:
                continue
            if corpus == "corrections" and split == "holdout" and not is_holdout(name):
                continue
            path = audio_dir / Path(name).name
            if not path.exists():
                continue
            reference = row.get("corrected") if corpus == "corrections" else reference_for(row)
            if not reference:
                continue
            with wave.open(str(path), "rb") as wf:
                seconds = wf.getnframes() / wf.getframerate()
            clips.append(Clip(path=path, reference=reference, seconds=seconds))
            if limit and len(clips) >= limit:
                break
    return clips


def load_terms(export: Path, corpus: str = "wispr") -> list[str]:
    """Every mined domain term, or for the corrections corpus the glossary's
    replacements: the vocabulary Dan actually maintains.

    This is the scoring vocabulary, and it stays fixed however much of it a
    candidate is actually given - otherwise shrinking the hotword budget would
    shrink the denominator and flatter the result.
    """
    if corpus == "corrections":
        from whisper_dictate.glossary import GlossaryManager

        return [rule.replacement for rule in GlossaryManager.load().rules]
    path = export / "mined" / "hotwords.txt"
    if not path.exists():
        return []
    return [t.strip() for t in path.read_text(encoding="utf-8").split(",") if t.strip()]


def load_hotwords(export: Path, budget: int = HOTWORD_CHAR_BUDGET) -> str:
    """The prefix of the term list that fits in Whisper's prompt context."""
    terms = load_terms(export)
    out: list[str] = []
    used = 0
    for term in terms:
        if used + len(term) + 2 > budget:
            break
        out.append(term)
        used += len(term) + 2
    return ", ".join(out)


# ----------------------------------------------------------------------------
# Scoring
# ----------------------------------------------------------------------------
def word_error_rate(reference: list[str], hypothesis: list[str]) -> tuple[int, int]:
    """Levenshtein distance over words. Returns (errors, reference length)."""
    previous = list(range(len(hypothesis) + 1))
    for i, r in enumerate(reference, start=1):
        current = [i]
        for j, h in enumerate(hypothesis, start=1):
            current.append(
                min(
                    previous[j] + 1,  # deletion
                    current[j - 1] + 1,  # insertion
                    previous[j - 1] + (r != h),  # substitution
                )
            )
        previous = current
    return previous[-1], len(reference)


def is_garbage(text: str) -> bool:
    """Empty output, or a 4-gram repeated four times or more - the shape a
    looping recognizer produces."""
    words = normalize(text)
    if not words:
        return True
    if len(words) < 16:
        return False
    counts: dict[tuple[str, ...], int] = {}
    for i in range(len(words) - 3):
        gram = tuple(words[i : i + 4])
        counts[gram] = counts.get(gram, 0) + 1
        if counts[gram] >= 4:
            return True
    return False


def term_recall(terms: list[str], reference: str, hypothesis: str) -> tuple[int, int]:
    """Of the domain terms present in the reference, how many survive into the
    hypothesis. Returns (found, expected)."""
    ref, hyp = " ".join(normalize(reference)), " ".join(normalize(hypothesis))
    found = expected = 0
    for term in terms:
        needle = " ".join(normalize(term))
        if not needle or needle not in ref:
            continue
        expected += 1
        found += needle in hyp
    return found, expected


# ----------------------------------------------------------------------------
# Candidates
# ----------------------------------------------------------------------------
@dataclass
class Result:
    name: str
    errors: int = 0
    ref_words: int = 0
    terms_found: int = 0
    terms_expected: int = 0
    garbage: int = 0
    latencies: list[float] = field(default_factory=list)
    peak_vram_gb: float = 0.0
    cold_seconds: float = 0.0
    rows: list[dict] = field(default_factory=list)
    failed: str | None = None
    errored: list[str] = field(default_factory=list)

    @property
    def wer(self) -> float:
        return 100.0 * self.errors / self.ref_words if self.ref_words else float("nan")

    @property
    def recall(self) -> float:
        return (
            100.0 * self.terms_found / self.terms_expected if self.terms_expected else float("nan")
        )

    def percentile(self, p: float) -> float:
        if not self.latencies:
            return float("nan")
        ordered = sorted(self.latencies)
        index = min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))
        return ordered[index]


class WhisperCandidate:
    """faster-whisper, optionally biased with mined hotwords."""

    def __init__(self, model_name: str = "large-v3-turbo", hotwords: str | None = None):
        self.model_name = model_name
        self.hotwords = hotwords
        self.model = None

    def load(self) -> None:
        from whisper_dictate.config import set_cuda_paths

        set_cuda_paths()
        from whisper_dictate import transcription

        self.model = transcription.load_model(self.model_name, "cuda", "float16")

    def transcribe(self, audio: np.ndarray) -> str:
        from whisper_dictate import transcription

        return transcription.transcribe_audio(
            self.model, audio, language="en", hotwords=self.hotwords
        )

    def unload(self) -> None:
        self.model = None


class OracleHotwordsCandidate(WhisperCandidate):
    """The best case for hotwords read off the screen: each clip gets the domain
    terms its reference really contains, plus ten it does not, standing in for
    on-screen words nobody says. Real screen words can only do worse."""

    DISTRACTORS = 10

    def __init__(self, model_name: str, terms: list[str]):
        super().__init__(model_name=model_name)
        self.terms = terms

    def prepare(self, clip: Clip) -> None:
        # The same substring test term_recall scores by, so the oracle is exact.
        ref = " ".join(normalize(clip.reference))
        present, absent = [], []
        for term in self.terms:
            needle = " ".join(normalize(term))
            if needle:
                (present if needle in ref else absent).append(term)
        # Seeded by clip, so every run gives a clip the same distractors.
        rng = random.Random(clip.path.name)
        chosen = present + rng.sample(absent, min(self.DISTRACTORS, len(absent)))
        rng.shuffle(chosen)
        self.hotwords = ", ".join(chosen) or None


class CohereCandidate:
    """CohereLabs/cohere-transcribe-03-2026. No vocabulary biasing API."""

    MODEL_ID = "CohereLabs/cohere-transcribe-03-2026"

    def __init__(self) -> None:
        self.model = None
        self.processor = None

    def load(self) -> None:
        import torch
        from transformers import AutoProcessor, CohereAsrForConditionalGeneration

        self.processor = AutoProcessor.from_pretrained(self.MODEL_ID)
        self.model = (
            CohereAsrForConditionalGeneration.from_pretrained(self.MODEL_ID, dtype=torch.bfloat16)
            .to("cuda")
            .eval()
        )

    def transcribe(self, audio: np.ndarray) -> str:
        import torch

        inputs = self.processor(audio, "en", sampling_rate=SAMPLE_RATE, return_tensors="pt")

        def place(value):
            if not hasattr(value, "to"):
                return value
            # Float features must match the model dtype; token ids must stay integral.
            return (
                value.to("cuda", torch.bfloat16) if value.is_floating_point() else value.to("cuda")
            )

        inputs = {k: place(v) for k, v in inputs.items()}
        with torch.inference_mode():
            ids = self.model.generate(**inputs, max_new_tokens=448)
        return self.processor.batch_decode(ids, skip_special_tokens=True)[0].strip()

    def unload(self) -> None:
        self.model = self.processor = None


class Cohere2Candidate(CohereCandidate):
    """Cohere Transcribe 2.0 (2B) or Nano (450M). No vocabulary biasing API.
    "clean" drops fillers, as Whisper does; "verbatim" is the model's default."""

    def __init__(self, model_id: str, mode: str) -> None:
        super().__init__()
        self.model_id, self.mode = model_id, mode

    def load(self) -> None:
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

        self.processor = AutoProcessor.from_pretrained(self.model_id)
        self.model = (
            AutoModelForSpeechSeq2Seq.from_pretrained(self.model_id, dtype=torch.bfloat16)
            .to("cuda")
            .eval()
        )

    def transcribe(self, audio: np.ndarray) -> str:
        import torch

        inputs = self.processor.apply_transcription_request(
            audio, language="en", transcript_mode=self.mode
        ).to(self.model.device, dtype=self.model.dtype)
        with torch.inference_mode():
            ids = self.model.generate(**inputs, max_new_tokens=448)
        # Clips over 35 s are split by the processor; the chunk index rejoins them.
        return self.processor.decode(
            ids, skip_special_tokens=True, audio_chunk_index=inputs["audio_chunk_index"]
        )[0].strip()


class ParakeetCandidate:
    """NVIDIA Parakeet TDT 0.6B through onnx-asr, which needs no NeMo build. Not a
    project dependency: run with `uv run --with "onnx-asr[gpu,hub]"`. No hotwords."""

    def __init__(self, version: str) -> None:
        self.model_id = f"nemo-parakeet-tdt-0.6b-{version}"
        self.model = None

    def load(self) -> None:
        # onnxruntime-gpu 1.32 wants CUDA 13 and cuDNN 9; the ml group's torch ships both.
        import onnx_asr
        import torch  # noqa: F401

        self.model = onnx_asr.load_model(
            self.model_id, providers=["CUDAExecutionProvider", "CPUExecutionProvider"]
        )
        # onnxruntime falls back to CPU without raising; say which one ran.
        print(f"  providers: {self.model.asr._encoder.get_providers()}")

    def transcribe(self, audio: np.ndarray) -> str:
        return self.model.recognize(audio, sample_rate=SAMPLE_RATE)

    def unload(self) -> None:
        self.model = None


def build(
    name: str, hotwords: str, model: str = DEFAULT_MODEL, terms: list[str] | None = None
) -> object:
    if name == "cohere":
        return CohereCandidate()
    if name in ("cohere-2", "cohere-2-nano", "cohere-2-verbatim", "cohere-2-nano-verbatim"):
        size = "2.0-nano" if "nano" in name else "2.0"
        mode = "verbatim" if name.endswith("verbatim") else "clean"
        return Cohere2Candidate(f"CohereLabs/cohere-transcribe-{size}", mode)
    if name in ("parakeet-v2", "parakeet-v3"):
        return ParakeetCandidate(name.removeprefix("parakeet-"))
    if name == "whisper":
        return WhisperCandidate(model_name=model)
    if name == "whisper-hotwords":
        return WhisperCandidate(model_name=model, hotwords=hotwords)
    if name == "whisper-oracle-hotwords":
        return OracleHotwordsCandidate(model, terms or [])
    raise SystemExit(f"unknown candidate: {name}")


# ----------------------------------------------------------------------------
# Running
# ----------------------------------------------------------------------------
def free_vram_bytes() -> int:
    """Device-level free VRAM. torch.max_memory_allocated only sees torch's own
    allocations, and ctranslate2 allocates outside it, so ask the device."""
    try:
        import torch

        if torch.cuda.is_available():
            free, _total = torch.cuda.mem_get_info()
            return int(free)
    except (ImportError, RuntimeError):
        pass
    return 0


def run_candidate(
    name: str,
    clips: list[Clip],
    terms: list[str],
    hotwords: str,
    model: str = DEFAULT_MODEL,
    label: str | None = None,
) -> Result:
    """Score one candidate. `label` names the row in the table; it defaults to
    the candidate name, and a model comparison passes the model's name instead."""
    result = Result(name=label or name)
    candidate = build(name, hotwords, model, terms)
    prepare = getattr(candidate, "prepare", None)

    try:
        import torch

        torch.cuda.reset_peak_memory_stats()
    except (ImportError, RuntimeError):
        pass

    baseline_free = free_vram_bytes()
    cold_start = time.monotonic()
    try:
        candidate.load()
    except Exception as e:  # a candidate that cannot load is reported, not fatal
        result.failed = f"{type(e).__name__}: {e}"
        return result

    for index, clip in enumerate(clips):
        audio = read_wav(clip.path)
        if prepare:
            prepare(clip)
        started = time.monotonic()
        try:
            text = candidate.transcribe(audio)
        except Exception as e:
            # One clip a candidate cannot handle is a data point, not a reason to
            # lose the other 197. It counts as garbage, which is what the user gets.
            result.errored.append(f"{clip.path.name}: {type(e).__name__}: {e}")
            text = ""
        elapsed = time.monotonic() - started
        if index == 0:
            # Cold reload cost: a fresh load through to the first result. 35.5%
            # of dictations start cold at a 5-minute idle TTL.
            result.cold_seconds = time.monotonic() - cold_start

        result.latencies.append(elapsed)
        errors, ref_len = word_error_rate(normalize(clip.reference), normalize(text))
        result.errors += errors
        result.ref_words += ref_len
        found, expected = term_recall(terms, clip.reference, text)
        result.terms_found += found
        result.terms_expected += expected
        garbage = is_garbage(text)
        result.garbage += garbage
        result.rows.append(
            {
                "candidate": result.name,
                "clip": clip.path.name,
                "seconds": round(clip.seconds, 2),
                "latency": round(elapsed, 3),
                "wer": round(100.0 * errors / ref_len, 1) if ref_len else "",
                "garbage": int(garbage),
                "reference": clip.reference,
                "hypothesis": text,
            }
        )
        if (index + 1) % 25 == 0 or index + 1 == len(clips):
            print(f"  {index + 1}/{len(clips)} clips", flush=True)

    # Device-level delta: whatever this candidate is holding while resident.
    # Other GPU tenants moving during the run show up here too.
    result.peak_vram_gb = max(0, baseline_free - free_vram_bytes()) / 1e9
    candidate.unload()
    return result


def describe(corpus: str, split: str) -> str:
    if corpus == "corrections":
        which = "hold-out split" if split == "holdout" else "every clip"
        return f"the corrections bank ({which})"
    return "the Wispr Flow export"


def table(
    results: list[Result], clips: list[Clip], corpus: str = "wispr", split: str = "holdout"
) -> str:
    total_audio = sum(c.seconds for c in clips)
    if corpus == "corrections":
        reference_note = [
            "WER is word-level edit distance over lowercased, unpunctuated text, against the",
            "hand correction made in Fix last dictation. Domain recall counts the glossary",
            "replacements that appear in a reference and survive into the hypothesis.",
        ]
    else:
        reference_note = [
            "WER is word-level edit distance over lowercased, unpunctuated text, against the",
            "user's own edit where it still resembles the dictation and the formatted text",
            "otherwise. Domain recall counts the mined hotword terms that appear in a",
            "reference and survive into the hypothesis.",
        ]
    lines = [
        f"# ASR benchmark, {time.strftime('%Y-%m-%d')}",
        "",
        f"{len(clips)} clips from {describe(corpus, split)}, "
        f"{total_audio / 60:.1f} minutes of speech "
        f"(median {statistics.median(c.seconds for c in clips):.1f}s).",
        "",
        "| candidate | WER % | domain recall % | p50 s | p90 s | cold s | VRAM GB | garbage |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        if r.failed:
            lines.append(f"| {r.name} | did not run: {r.failed} | | | | | | |")
            continue
        lines.append(
            f"| {r.name} | {r.wer:.1f} | {r.recall:.1f} | {r.percentile(0.5):.2f} | "
            f"{r.percentile(0.9):.2f} | {r.cold_seconds:.1f} | {r.peak_vram_gb:.2f} | "
            f"{r.garbage} |"
        )
    failures = [(r.name, r.errored) for r in results if r.errored]
    if failures:
        lines += ["", "## Clips a candidate could not transcribe", ""]
        for name, errors in failures:
            lines.append(f"**{name}** - {len(errors)} of {len(clips)}:")
            lines += [f"- `{e}`" for e in errors[:5]]
            if len(errors) > 5:
                lines.append(f"- ...and {len(errors) - 5} more")
            lines.append("")
    lines += [
        "",
        "Lower WER wins, unless another candidate is within 1.0 point *and* has better",
        "domain recall or a cold reload more than 3 s faster - a 5-minute idle TTL starts",
        "35.5% of dictations cold. Any candidate with garbage on more than 2 clips is out.",
        "",
        *reference_note,
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, default=EXPORT)
    parser.add_argument(
        "--corpus",
        choices=["wispr", "corrections"],
        default="wispr",
        help="the Wispr export, or your own corrections bank (one whisper run per --model)",
    )
    parser.add_argument(
        "--split",
        choices=["holdout", "all"],
        default="holdout",
        help="corrections corpus only: the clips training never sees, or every clip",
    )
    parser.add_argument(
        "--model",
        action="append",
        help="Whisper size name or CTranslate2 folder; repeatable (default large-v3-turbo)",
    )
    parser.add_argument(
        "--candidates",
        help="comma-separated; default cohere,whisper,whisper-hotwords on the Wispr export, "
        "and one plain whisper run per --model on the corrections bank",
    )
    parser.add_argument("--limit", type=int, default=None, help="use only the first N clips")
    parser.add_argument(
        "--hotword-chars",
        type=int,
        default=HOTWORD_CHAR_BUDGET,
        help="hotword budget; too large and a long clip has no decoding budget left",
    )
    parser.add_argument(
        "--out", type=Path, help="default research/asr-benchmark-<corpus>-<date>.md"
    )
    parser.add_argument("--csv", type=Path, help="default: beside --out")
    args = parser.parse_args()
    models = args.model or [DEFAULT_MODEL]
    # Dated so a quick pass never overwrites the recorded baseline.
    out = args.out or Path(f"research/asr-benchmark-{args.corpus}-{time.strftime('%Y-%m-%d')}.md")
    csv_path = args.csv or out.with_suffix(".csv")

    clips = load_clips(args.export, args.limit, args.corpus, args.split)
    if not clips:
        where = CORRECTIONS if args.corpus == "corrections" else args.export
        raise SystemExit(f"no clips found under {where}")
    hotwords = load_hotwords(args.export, args.hotword_chars)
    terms = load_terms(args.export, args.corpus)
    print(
        f"{len(clips)} clips from {describe(args.corpus, args.split)}, "
        f"{sum(c.seconds for c in clips) / 60:.1f} minutes of speech"
    )
    print(
        f"{len(terms)} domain terms scored; {len(hotwords)} chars of hotwords "
        f"given to the recognizer\n"
    )

    # Left to itself the corrections corpus compares models, so each row is named
    # after its model.
    if args.corpus == "corrections" and args.candidates is None:
        runs = [("whisper", model, Path(model).name) for model in models]
    else:
        names = args.candidates or "cohere,whisper,whisper-hotwords"
        candidates = [n.strip() for n in names.split(",") if n.strip()]
        runs = [
            (name, model, name if model == DEFAULT_MODEL else f"{name}:{Path(model).name}")
            for name in candidates
            for model in models
        ]

    results = []
    for name, model, label in runs:
        print(f"{label}...")
        result = run_candidate(name, clips, terms, hotwords, model, label)
        results.append(result)
        if result.failed:
            print(f"  did not run: {result.failed}")
        else:
            print(
                f"  WER {result.wer:.1f}%  recall {result.recall:.1f}%  "
                f"p50 {result.percentile(0.5):.2f}s  cold {result.cold_seconds:.1f}s  "
                f"VRAM {result.peak_vram_gb:.2f}GB  garbage {result.garbage}"
            )
            if result.errored:
                print(f"  {len(result.errored)} clips failed outright")

    report = table(results, clips, args.corpus, args.split)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report + "\n", encoding="utf-8")

    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = None
        for result in results:
            for row in result.rows:
                if writer is None:
                    writer = csv.DictWriter(fh, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)

    print()
    print(report)
    print(f"\n-> {out} and {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
