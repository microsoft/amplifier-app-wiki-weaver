"""Thin API wrappers: Anthropic (answering model), OpenAI and Gemini (judges).

Each call returns the raw response or text plus a usage dict and cost in USD. Retries on
rate limits, overload and transient server errors. Judge calls retry in `_judge_call`, which counts
every retry (429, timeout, server error) and, after a 429, pauses all new calls to that provider.
"""

from __future__ import annotations

import copy
import os
import random
import re
import threading
import time
from collections import Counter
from typing import Any

from . import common
from .common import content_len

_lock = threading.Lock()
_clients: dict[str, Any] = {}
# Seconds per judge call. A call still running after this is cut and retried.
JUDGE_TIMEOUT_S = {"openai": 60, "gemini": 60}


def _client(kind: str) -> Any:
    with _lock:
        if kind not in _clients:
            if kind == "anthropic":
                import anthropic

                _clients[kind] = anthropic.Anthropic(max_retries=6, timeout=600)
            elif kind == "openai":
                import openai

                # SDK retries off: _judge_call retries, so every 429 and timeout is seen, counted and backed off
                _clients[kind] = openai.OpenAI(max_retries=0, timeout=JUDGE_TIMEOUT_S["openai"])
            elif kind == "gemini":
                from google import genai
                from google.genai import types

                # The SDK does not retry; _judge_call does.
                _clients[kind] = genai.Client(
                    api_key=os.environ["GOOGLE_API_KEY"],
                    http_options=types.HttpOptions(
                        timeout=JUDGE_TIMEOUT_S["gemini"] * 1000,  # milliseconds
                    ),
                )
        return _clients[kind]


def cost_usd(model: str, u: dict) -> float:
    p = common.PRICES.get(model)
    if not p:
        return 0.0
    return (
        u.get("input", 0) * p["in"]
        + u.get("output", 0) * p["out"]
        + u.get("cache_read", 0) * p["cache_read"]
        + u.get("cache_write", 0) * p["cache_write"]
    ) / 1_000_000


def add_usage(total: dict, u: dict) -> dict:
    for k, v in u.items():
        if isinstance(v, (int, float)):
            total[k] = total.get(k, 0) + v
    return total


def _retry(fn, what: str, attempts: int = 6):
    delay = 4.0
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # SDKs already retry; this covers what slips through
            msg = str(exc).lower()
            transient = any(
                s in msg
                for s in (
                    "overloaded",
                    "rate",
                    "429",
                    "500",
                    "502",
                    "503",
                    "504",
                    "timeout",
                    "timed out",
                    "connection",
                    "unavailable",
                    "internal",
                    "resource_exhausted",
                )
            )
            if i == attempts - 1 or not transient:
                raise
            time.sleep(delay + random.random() * 2)
            delay = min(delay * 2, 90)
    raise RuntimeError(f"{what}: retries exhausted")


# ---------------------------------------------------------------- Anthropic


def _with_cache_marker(messages: list[dict]) -> list[dict]:
    """Copy of messages with a cache breakpoint on the last block of the last message."""
    msgs = copy.deepcopy(messages)
    if not msgs:
        return msgs
    last = msgs[-1]
    content = last["content"]
    if isinstance(content, str):
        last["content"] = [
            {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
        ]
    elif isinstance(content, list) and content:
        content[-1] = dict(content[-1])
        content[-1]["cache_control"] = {"type": "ephemeral"}
    return msgs


def claude(
    messages: list[dict],
    *,
    system: str | None = None,
    tools: list[dict] | None = None,
    tool_choice: dict | None = None,
    max_tokens: int = 8_000,
    model: str | None = None,
):
    """One Messages call with the suite's answering model. `thinking` is sent only when the suite sets
    it (models.answer.thinking): models differ in the form they accept. Temperature is not sent."""
    model = model or common.ANSWER_MODEL
    params: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": _with_cache_marker(messages),
    }
    if common.THINKING and model == common.ANSWER_MODEL:
        params["thinking"] = common.THINKING
    if system:
        params["system"] = [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]
    if tools:
        params["tools"] = tools
    if tool_choice:
        params["tool_choice"] = tool_choice
    t0 = time.time()
    resp = _retry(lambda: _client("anthropic").messages.create(**params), "anthropic")
    u = resp.usage
    usage = {
        "calls": 1,
        "input": u.input_tokens or 0,
        "output": u.output_tokens or 0,
        "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
    }
    usage["cost_usd"] = cost_usd(model, usage)
    usage["seconds"] = time.time() - t0
    return resp, usage


def text_of(resp) -> str:
    return "\n\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()


def fit_length(
    messages: list[dict],
    final: str,
    usage: dict,
    *,
    system: str,
    tools: list[dict] | None = None,
    attempts: int = 2,
) -> tuple[str, str, int]:
    """Ask for a shorter answer while it is over the suite's limit (at most `attempts` times).

    `messages` must end with the assistant turn that holds `final`. Returns (final, first, rewrites).
    """
    limit = common.ANSWER_CHARS
    target = int(limit * 0.92)
    first = final
    n = 0
    while content_len(final) > limit and n < attempts:
        n += 1
        ask = {
            "role": "user",
            "content": f"Your answer is {content_len(final):,} characters, not counting the file names in "
            f"citations; the limit is {limit:,}. Rewrite it in at most {target:,} characters, keeping the "
            "citations and the most important facts.",
        }
        msgs = [*messages, ask]
        resp, u = claude(
            msgs,
            system=system,
            tools=tools,
            tool_choice={"type": "none"} if tools else None,
            max_tokens=4_000,
        )
        add_usage(usage, u)
        new = text_of(resp)
        if not new:
            break
        messages = [*msgs, {"role": "assistant", "content": new}]
        final = new
    return final, first, n


# ---------------------------------------------------------------- judges

# Retries per provider since the process started, and the last error retried (read by judge.JudgePools for
# its progress lines and the run's stats).
JUDGE_RETRIES: dict[str, Counter] = {"openai": Counter(), "gemini": Counter()}
_last_retry_error: dict[str, str] = {}
_pause_until: dict[str, float] = {"openai": 0.0, "gemini": 0.0}


def _failure_kind(exc: Exception) -> str | None:
    """Retryable judge-call failures: 'rate_limited' (429, resource exhausted), 'timeouts', 'server' (5xx,
    overloaded) and 'connection'. None when a retry cannot help (bad request, auth)."""
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    msg = f"{type(exc).__name__} {exc}".lower()
    if code == 429 or any(
        s in msg
        for s in ("429", "rate limit", "ratelimit", "resource_exhausted", "resource exhausted")
    ):
        return "rate_limited"
    if code == 504 or any(s in msg for s in ("timeout", "timed out", "deadline")):
        return "timeouts"
    if (isinstance(code, int) and code >= 500) or any(
        s in msg for s in ("overloaded", "unavailable", "internal", "500", "502", "503", "504")
    ):
        return "server"
    if any(
        s in msg for s in ("connect", "remoteprotocol", "readerror", "writeerror", "reset by peer")
    ):
        return "connection"
    return None


def _retry_after(exc: Exception) -> float:
    """Seconds the server asks us to wait, from a Retry-After header or a Gemini retryDelay; 0 if none."""
    headers = getattr(getattr(exc, "response", None), "headers", None)
    try:
        if headers is not None and headers.get("retry-after"):
            return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    m = re.search(r"retrydelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", str(exc), re.IGNORECASE)
    return float(m.group(1)) if m else 0.0


def _wait_for_pause(provider: str) -> None:
    waited = False
    while True:
        with _lock:
            left = _pause_until[provider] - time.time()
        if left <= 0:
            break
        waited = True
        time.sleep(min(left, 2.0))
    if waited:  # spread the restart so a full pool does not hit the endpoint in one burst
        time.sleep(random.random())


def _judge_call(provider: str, fn, attempts: int = 8):
    """Run one judge API call, retrying transient failures. Back-off doubles from 2 s to 60 s with jitter (or
    the server's Retry-After, when longer). After a 429, every new call to that provider waits out the same
    pause, so a pool of 30-50 threads backs off together instead of re-triggering the limit.
    Returns (response, Counter of retries by kind)."""
    delay = 2.0
    retries: Counter = Counter()
    for i in range(attempts):
        _wait_for_pause(provider)
        try:
            return fn(), retries
        except Exception as exc:  # classified below; anything not transient is raised at once
            kind = _failure_kind(exc)
            if kind is None or i == attempts - 1:
                raise
            wait = max(delay, _retry_after(exc)) * (1 + 0.5 * random.random())
            retries[kind] += 1
            with _lock:
                JUDGE_RETRIES[provider][kind] += 1
                _last_retry_error[provider] = " ".join(f"{type(exc).__name__}: {exc}".split())[:160]
                if kind == "rate_limited":
                    _pause_until[provider] = max(_pause_until[provider], time.time() + wait)
            time.sleep(wait)
            delay = min(delay * 2, 60.0)
    raise RuntimeError(f"{provider}: retries exhausted")


def judge_retry_counts() -> dict[str, dict]:
    """Retries so far per provider and kind, with the last error retried (copied under the lock)."""
    with _lock:
        return {
            p: {
                **dict(c),
                **({"last_error": _last_retry_error[p]} if p in _last_retry_error else {}),
            }
            for p, c in JUDGE_RETRIES.items()
        }


def _retry_usage(retries: Counter) -> dict:
    return {
        "retries": sum(retries.values()),
        "rate_limited": retries["rate_limited"],
        "timeouts": retries["timeouts"],
    }


def openai_text(prompt: str, model: str, effort: str = "medium", max_output_tokens: int = 6_000):
    t0 = time.time()
    resp, retries = _judge_call(
        "openai",
        lambda: _client("openai").responses.create(
            model=model,
            input=prompt,
            max_output_tokens=max_output_tokens,
            reasoning={"effort": effort},
        ),
    )
    u = resp.usage
    cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
    reasoning = getattr(getattr(u, "output_tokens_details", None), "reasoning_tokens", 0) or 0
    usage = {
        "calls": 1,
        "input": (u.input_tokens or 0) - cached,
        "cache_read": cached,
        "output": u.output_tokens or 0,
        "reasoning": reasoning,
        **_retry_usage(retries),
    }
    usage["cost_usd"] = cost_usd(model, usage)
    usage["seconds"] = time.time() - t0
    return resp.output_text or "", usage, resp.status


def gemini_text(prompt: str, model: str, level: str = "medium", max_output_tokens: int = 8_192):
    from google.genai import types

    t0 = time.time()
    cfg = types.GenerateContentConfig(
        max_output_tokens=max_output_tokens,
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel(level.upper())),
    )
    resp, retries = _judge_call(
        "gemini",
        lambda: _client("gemini").models.generate_content(model=model, contents=prompt, config=cfg),
    )
    um = resp.usage_metadata
    prompt_t = (um.prompt_token_count or 0) if um else 0
    cached = (um.cached_content_token_count or 0) if um else 0
    cand = (um.candidates_token_count or 0) if um else 0
    thoughts = (um.thoughts_token_count or 0) if um else 0
    usage = {
        "calls": 1,
        "input": prompt_t - cached,
        "cache_read": cached,
        "output": cand + thoughts,
        "reasoning": thoughts,
        **_retry_usage(retries),
    }
    usage["cost_usd"] = cost_usd(model, usage)
    usage["seconds"] = time.time() - t0
    cands = resp.candidates or []
    finish = str(cands[0].finish_reason) if cands else None
    parts = (cands[0].content.parts or []) if cands and cands[0].content else []
    text = "".join(p.text for p in parts if p.text and not p.thought)
    return text, usage, finish


def claude_judge_text(prompt: str, model: str, max_output_tokens: int = 4_000):
    """An Anthropic judge. Prefer a judge from a different model family than the answering model."""
    resp, usage = claude(
        [{"role": "user", "content": prompt}], model=model, max_tokens=max_output_tokens
    )
    return text_of(resp), usage, resp.stop_reason
