import re
import time
from collections.abc import Callable, Sequence

from pydantic import BaseModel, ValidationError

from herder.failures import capture_reply
from herder.limits import RateLimited
from herder.provider import HerderError, LLMProvider, ResearchNotSupported, TaskFailed

ProviderOrLadder = LLMProvider | Sequence[LLMProvider]

# Transport failures are a different class from bad replies and get their own
# retries. A backend can die mid-response for reasons that have nothing to do
# with the prompt - the observed case is `claude` exiting 1 with "API Error:
# Connection closed mid-response" after streaming an Opus reply for 3.5
# minutes. Retrying the identical prompt is the whole fix; without it a single
# network blip failed a show that was one stage from packaging.
TRANSPORT_ATTEMPTS = 3
TRANSPORT_BACKOFF_S = (2.0, 8.0)

_sleep = time.sleep  # indirection so tests don't actually wait


def _with_transport_retry(call, prompt: str, attempts: int = TRANSPORT_ATTEMPTS) -> str:
    """Call a provider, retrying transient backend failures verbatim.

    Deliberately does NOT escalate the ladder or amend the prompt: a dropped
    connection is not evidence the model needed to be smarter, and paying for
    a tier upgrade over a network blip is the wrong reflex. TaskFailed and
    ResearchNotSupported are definitive verdicts, not transport noise, so
    they propagate on the first raise. RateLimited joins them for a
    different reason: the window is empty, so a retry is not merely useless
    but spends two more calls against a budget that has none left, and the
    caller has a reset time it can wait for instead.
    """
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return call(prompt)
        except (TaskFailed, ResearchNotSupported, RateLimited):
            raise
        except HerderError as err:
            last = err
            if attempt + 1 < attempts:
                _sleep(TRANSPORT_BACKOFF_S[min(attempt, len(TRANSPORT_BACKOFF_S) - 1)])
    assert last is not None  # the loop only exits here after catching
    raise last


def _as_ladder(provider: ProviderOrLadder) -> list[LLMProvider]:
    if isinstance(provider, (list, tuple)):
        if not provider:
            raise ValueError("empty provider ladder")
        return list(provider)
    return [provider]


def render(template: str, **values) -> str:
    out = template
    for key, val in values.items():
        out = out.replace("{{" + key + "}}", str(val))
    missing = re.findall(r"\{\{(\w+)\}\}", out)
    if missing:
        raise ValueError(f"unfilled placeholders: {missing}")
    return out


def extract_json(text: str) -> str:
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        return m.group(1).strip()
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        return text.strip()
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    return text[start : end + 1] if end > start else text.strip()


def _parse_reply(schema: type[BaseModel], raw: str,
                 repair: Callable[[str], str | None] | None) -> BaseModel:
    """Validate a reply, trying `repair` on it once if it is invalid. A repair
    that does not validate either leaves the original error standing."""
    text = extract_json(raw)
    try:
        return schema.model_validate_json(text)
    except ValueError:
        fixed = repair(text) if repair is not None else None
        if fixed is not None:
            try:
                return schema.model_validate_json(fixed)
            except ValueError:
                pass
        raise


def run_json_task(
    provider: ProviderOrLadder,
    task: str,
    schema: type[BaseModel],
    *,
    template: str,
    retries: int = 2,
    repair: Callable[[str], str | None] | None = None,
    retry_hint: str = "",
    **inputs,
) -> BaseModel:
    """Run a schema-validated task, retrying an invalid reply with its error.

    `repair` maps an invalid reply's JSON text to a corrected one (None = no
    repair known); the result must still pass `schema`. `retry_hint` is a
    task-specific line added to every retry prompt.
    """
    ladder = _as_ladder(provider)
    prompt = render(template, **inputs)
    attempt_prompt = prompt
    raw = ""
    details: list[str] = []
    for attempt in range(retries + 1):
        try:
            raw = _with_transport_retry(ladder[min(attempt, len(ladder) - 1)].complete,
                                        attempt_prompt)
        except HerderError as err:
            if details:  # earlier replies were saved: name them on this failure too
                err.details = [*getattr(err, "details", []), *details]
            raise
        try:
            return _parse_reply(schema, raw, repair)
        except (ValidationError, ValueError) as err:
            saved = capture_reply(task, attempt + 1, err, raw)
            if saved is not None:
                details.append(f"rejected reply {attempt + 1}: {saved}")
            attempt_prompt = (
                prompt
                + f"\n\nYour previous response was invalid: {err}\n"
                + "Respond with ONLY valid JSON matching the requested schema."
                + (f"\n{retry_hint}" if retry_hint else "")
            )
    raise TaskFailed(f"LLM task {task!r} failed after {retries + 1} attempts", raw_output=raw,
                     details=details)


def run_research_task(
    provider: ProviderOrLadder,
    task: str,
    *,
    template: str,
    required_sections: Sequence[str] = (),
    retries: int = 2,
    **inputs,
) -> str:
    """Run a research task; when required_sections is given, reject replies
    that lack them (status narration, refusals, partial reports) and retry
    with feedback, escalating the ladder like run_json_task."""
    ladder = _as_ladder(provider)
    prompt = render(template, **inputs)
    attempt_prompt = prompt
    raw = ""
    for attempt in range(retries + 1):
        raw = _with_transport_retry(ladder[min(attempt, len(ladder) - 1)].research, attempt_prompt)
        missing = [s for s in required_sections if s.lower() not in raw.lower()]
        if not missing:
            return raw
        attempt_prompt = (
            prompt
            + "\n\nYour previous reply was not the report (missing sections: "
            + ", ".join(missing)
            + "). Do the research now, in this session, and reply with ONLY the"
            + " finished markdown report."
        )
    raise TaskFailed(f"LLM task {task!r} failed after {retries + 1} attempts", raw_output=raw)
