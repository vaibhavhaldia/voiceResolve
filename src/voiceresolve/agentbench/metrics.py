"""Multilingual transcript errors and single-utterance endpoint measurements."""

from dataclasses import asdict, dataclass
import math
import unicodedata


NORMALIZATION = "nfc-casefold-punctuation-space-unicode-decimal-v1"


def normalize_transcript(text: str) -> str:
    normalized = unicodedata.normalize("NFC", text.casefold())
    characters = []
    for char in normalized:
        if char.isspace() or unicodedata.category(char).startswith("P"):
            characters.append(" ")
        elif char in {"\u200c", "\u200d", "\ufeff"}:
            continue
        elif char.isdecimal():
            characters.append(str(unicodedata.decimal(char)))
        else:
            characters.append(char)
    return " ".join("".join(characters).split())


@dataclass(frozen=True)
class Edits:
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0
    reference_units: int = 0

    @property
    def rate(self) -> float | None:
        return ((self.substitutions + self.deletions + self.insertions) / self.reference_units
                if self.reference_units else None)

    def __add__(self, other: "Edits") -> "Edits":
        return Edits(self.substitutions + other.substitutions, self.deletions + other.deletions,
                     self.insertions + other.insertions, self.reference_units + other.reference_units)

    def report(self) -> dict:
        return {**asdict(self), "rate": self.rate}


def edit_counts(reference, hypothesis) -> Edits:
    # Two rows suffice. Track counts alongside cost for a deterministic minimum-edit alignment.
    previous = [(0, 0, index) for index in range(len(hypothesis) + 1)]
    for index, ref in enumerate(reference, 1):
        current = [(0, index, 0)]
        for column, hyp in enumerate(hypothesis, 1):
            sub, deletion, ins = previous[column - 1]
            if ref == hyp:
                current.append((sub, deletion, ins))
            else:
                ds, dd, di = previous[column]
                cs, cd, ci = current[-1]
                current.append(min(((sub + 1, deletion, ins), (ds, dd + 1, di),
                                    (cs, cd, ci + 1)), key=sum))
        previous = current
    return Edits(*previous[-1], len(reference))


def transcript_metrics(reference: str, hypothesis: str) -> dict:
    ref = normalize_transcript(reference)
    hyp = normalize_transcript(hypothesis)
    return {
        "normalized_reference": ref,
        "normalized_hypothesis": hyp,
        "wer": edit_counts(ref.split(), hyp.split()).report(),
        "cer": edit_counts(ref.replace(" ", ""), hyp.replace(" ", "")).report(),
    }


def validate_interval(interval, duration_ms: float) -> tuple[float, ...] | None:
    """None denotes missing annotation; an empty interval denotes known silence."""
    if interval is None:
        return None
    if not isinstance(interval, (list, tuple)):
        raise ValueError("speech_interval_ms must be null, [] or [start, end]")
    if not interval:
        return ()
    if (len(interval) != 2 or any(type(value) not in (int, float) or not math.isfinite(value)
                                  for value in interval)
            or not 0 <= interval[0] < interval[1] <= duration_ms):
        raise ValueError("speech_interval_ms must satisfy 0 <= start < end <= audio duration")
    return tuple(interval)


def ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def vad_metrics(duration_ms: float, reference, *, start_ms: float | None = None,
                end_ms: float | None = None, endpoint_ms: float | None = None,
                reason: str | None = None) -> dict:
    reference = validate_interval(reference, duration_ms)
    detected = start_ms is not None and end_ms is not None
    result = {
        "reference_interval_ms": reference, "detected": detected,
        "speech_start_ms": start_ms, "speech_end_ms": end_ms, "endpoint_ms": endpoint_ms,
        "endpoint_reason": reason,
        "observed_hangover_ms": endpoint_ms - end_ms if endpoint_ms is not None and end_ms is not None else None,
        "speech_start_error_ms": None, "speech_end_error_ms": None, "endpoint_delay_ms": None,
        "overlap": None,
    }
    if reference is None:
        return result
    # Compare utterance extents on the source timeline. Codec padding belongs outside the clip.
    predicted_start = min(duration_ms, start_ms) if detected else 0
    predicted_end = min(duration_ms, end_ms) if detected else 0
    predicted = max(0, predicted_end - predicted_start)
    ref_start, ref_end = reference if reference else (0, 0)
    tp = max(0, min(predicted_end, ref_end) - max(predicted_start, ref_start))
    fp = predicted - tp
    fn = ref_end - ref_start - tp
    result["overlap"] = {
        "tp_ms": tp, "fp_ms": fp, "fn_ms": fn,
        "tn_ms": duration_ms - tp - fp - fn,
        "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }
    if reference and detected:
        result.update(speech_start_error_ms=start_ms - ref_start,
                      speech_end_error_ms=end_ms - ref_end,
                      endpoint_delay_ms=endpoint_ms - ref_end if endpoint_ms is not None else None)
    return result


def aggregate_metrics(turns: list[dict]) -> dict:
    transcript = [turn["transcript_metrics"] for turn in turns if turn.get("transcript_metrics") is not None]
    vad = [turn["vad_metrics"] for turn in turns if turn.get("vad_metrics") is not None]
    overlaps = [item["overlap"] for item in vad if item["overlap"] is not None]
    totals = {}
    for name in ("wer", "cer"):
        counts = Edits()
        for item in transcript:
            counts += Edits(**{field: item[name][field] for field in Edits.__dataclass_fields__})
        totals[name] = counts.report()
    annotated = [item for item in vad if item["reference_interval_ms"] is not None]
    detection = {
        "tp": sum(bool(item["reference_interval_ms"]) and item["detected"] for item in annotated),
        "fp": sum(not item["reference_interval_ms"] and item["detected"] for item in annotated),
        "fn": sum(bool(item["reference_interval_ms"]) and not item["detected"] for item in annotated),
        "tn": sum(not item["reference_interval_ms"] and not item["detected"] for item in annotated),
    }
    overlap = {key: sum(item[key] for item in overlaps) for key in ("tp_ms", "fp_ms", "fn_ms", "tn_ms")}
    tp, fp, fn = (overlap[key] for key in ("tp_ms", "fp_ms", "fn_ms"))
    overlap.update(precision=ratio(tp, tp + fp), recall=ratio(tp, tp + fn),
                   f1=ratio(2 * tp, 2 * tp + fp + fn))
    timing = {}
    for key in ("observed_hangover_ms", "speech_start_error_ms", "speech_end_error_ms", "endpoint_delay_ms"):
        values = [item[key] for item in vad if item[key] is not None]
        timing[key] = {"samples": len(values), "mean": sum(values) / len(values) if values else None,
                       "mean_absolute": sum(abs(value) for value in values) / len(values) if values else None}
    return {
        "turns": len(turns), "transcript_samples": len(transcript), **totals,
        "vad_samples": len(vad), "vad_annotated_samples": len(overlaps),
        "vad_detected": sum(item["detected"] for item in vad),
        "vad_overlap": overlap if overlaps else None,
        "vad_detection": detection if annotated else None, "timing": timing,
    }
