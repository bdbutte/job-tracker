# Copyright (c) 2026 Brian Butte. All rights reserved.

"""LLM-driven research alternative.

When the user has configured a provider + API key in Settings, this
module is used in place of (or in addition to) the scrape-based
``researcher`` to fill in company website, summary, and a job-posting
URL plus any captured posting text.

The LLM is asked to return strict JSON; we parse it carefully and treat
any malformed response as a failure rather than guessing.

Two providers are supported out of the box:

* ``anthropic`` -- talks to ``api.anthropic.com/v1/messages``.
* ``openai``    -- talks to ``api.openai.com/v1/chat/completions``.

Each provider exposes the same ``research(company, job_title) -> dict``
contract so callers don't care which is configured.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, Optional

import requests

import logger

log = logger.get_logger("llm_researcher")


# ============================================================
# Public model registry
# ============================================================

#: Display label -> (provider id, default model id).  Used to populate
#: the dropdown in the Settings tab. Built from ``_PROVIDER_CONFIG``
#: at import time so adding a new provider only needs an entry there.
#: The fully-defined list lives in this module rather than being
#: rebuilt every call so the order is stable.
def _build_provider_options():
    out = []
    for provider, cfg in _PROVIDER_CONFIG.items():
        for model in cfg["models"]:
            out.append((f"{cfg['label']} — {model}", provider, model))
    return out


# Populated immediately after _PROVIDER_CONFIG is defined further down.
PROVIDER_OPTIONS = []


def get_provider_label(provider: str, model: str) -> str:
    """Return the human-friendly label for a configured provider/model."""
    for label, p, m in PROVIDER_OPTIONS:
        if p == provider and m == model:
            return label
    return f"{provider} / {model}"


# ============================================================
# Prompt
# ============================================================

_SYSTEM_PROMPT = (
    "You are a research assistant that helps a job applicant gather "
    "background on companies and job postings. Use the web_search tool "
    "to find current information -- do not rely on training data alone, "
    "since job postings and even company websites change. Search for "
    "the company name, then for the specific job posting if a role was "
    "given. After searching, respond with strict JSON only -- no prose "
    "before or after the JSON. If the web_search tool is not available "
    "(for example, your organization has not enabled it), still return "
    "JSON, with null for fields you cannot verify."
)


_JD_TRUNCATE_CHARS = 8000  # ~2000 tokens; far more than any sane JD


def _build_user_prompt(
    company: str,
    job_title: Optional[str],
    job_description: Optional[str] = None,
) -> str:
    """Build the question we ask the model.

    When ``job_description`` is provided, the prompt instructs the
    model to treat the JD body as the *primary* identifying signal
    for which company we mean -- JDs typically mention the real
    company name, parent organization, sister brands, or specific
    product names that resolve ambiguity ("Apex" could be a hundred
    companies; the JD body usually says which one). The model is
    also told to use the JD to find the company website, since JDs
    often contain it directly. Without a JD we fall back to the
    older "search the company name" behaviour.
    """
    parts = [
        f'Research the company "{company}".',
    ]
    # When the company name contains either "&" or whole-word "and",
    # tell the model to try both forms. Job boards are inconsistent
    # ("Smith & Co" vs "Smith and Co") and we don't want a single
    # missed character to mean a missed posting.
    name_variants_hint = _company_name_variants_hint(company)
    if name_variants_hint:
        parts.append(name_variants_hint)

    # If we have a JD body, fold it in early and tell the model to
    # use it as the source of truth for which company this is. The
    # JD often disambiguates names and contains the website outright.
    jd_clean = (job_description or "").strip()
    if jd_clean:
        # Truncate very long JDs so a pathological posting doesn't
        # blow up token costs. The first ~8000 chars carry the
        # company-identifying content almost always (the long tail
        # is usually benefits, EEO disclaimers, application
        # instructions).
        truncated = len(jd_clean) > _JD_TRUNCATE_CHARS
        jd_for_prompt = jd_clean[:_JD_TRUNCATE_CHARS]
        suffix = "\n[...truncated...]" if truncated else ""
        parts.append(
            "The applicant has provided the job description below. "
            "Treat it as the primary signal for which company this "
            "is -- the JD body typically names the real company, "
            "parent organisation, sister brands, or specific "
            "products, which is more reliable than the company name "
            "alone. **Use the JD to find the company's official "
            "website** (often mentioned directly in the body, or "
            "deducible from product names and brand references), "
            "and base your company summary on what the JD reveals "
            "about what the company actually does. Cross-check via "
            "web_search to confirm the website URL and to fill in "
            "context the JD doesn't cover, but do not contradict "
            "the JD without strong evidence.\n\n"
            "--- JOB DESCRIPTION ---\n"
            f"{jd_for_prompt}{suffix}\n"
            "--- END JOB DESCRIPTION ---"
        )

    if job_title:
        parts.append(
            f'The applicant is applying for the role "{job_title}". '
            "Use web_search to find a current public posting for that "
            "role at that company. **Strongly prefer LinkedIn** "
            "(linkedin.com/jobs/view/<id>) over any other source -- "
            "the user's downstream tooling can extract richer "
            "information from LinkedIn URLs than from anywhere else. "
            "If LinkedIn doesn't have the posting, fall back to "
            "Indeed, Greenhouse, Lever, Ashby, SmartRecruiters, or "
            "Workday in roughly that order. Avoid re-aggregators "
            "(ZipRecruiter, Glassdoor job listings, Dice) when an "
            "original board has the same posting."
        )
    else:
        parts.append(
            "Use web_search to find a current public job posting page "
            "from this company. **Strongly prefer LinkedIn** over any "
            "other source. If LinkedIn doesn't have a posting, fall "
            "back to Indeed, Greenhouse, Lever, Ashby, "
            "SmartRecruiters, or Workday in roughly that order."
        )
    parts.append(
        "Return JSON with these exact keys -- use null for any value "
        "you don't know after searching:\n"
        '{\n'
        '  "company_website": "https://...",\n'
        '  "company_summary": "Two to four sentences about what the '
        'company does, who they serve, and any notable facts. Plain '
        'text, no markdown.",\n'
        '  "job_posting_url": "https://... (prefer LinkedIn)",\n'
        '  "job_posting_text": "The body of the posting under the '
        '\'About the job\' heading on LinkedIn -- or the equivalent '
        'main posting body on other boards. Plain text, no '
        'markdown. If you have not actually seen the body, return '
        'null. Do not invent posting text."\n'
        '}\n'
        "Do not invent URLs. Only return values you confirmed via "
        "web_search results"
        + (
            " or that are present in the JOB DESCRIPTION block above."
            if jd_clean else "."
        )
    )
    return "\n\n".join(parts)


def _company_name_variants_hint(company: str) -> str:
    """Return a short instruction telling the model to try ``&``/``and``
    swapped versions of the company name, or empty if no swap applies.
    """
    if not company:
        return ""
    if "&" in company:
        alt = re.sub(r"\s*&\s*", " and ", company)
        alt = re.sub(r"\s+", " ", alt).strip()
        if alt and alt != company:
            return (
                f'Note: try searching for both "{company}" and '
                f'"{alt}" -- companies with "&" in their names are '
                "often filed on job boards under either form."
            )
    if re.search(r"\b[Aa]nd\b", company):
        alt = re.sub(r"\s+[Aa]nd\s+", " & ", company)
        alt = re.sub(r"\s+", " ", alt).strip()
        if alt and alt != company:
            return (
                f'Note: try searching for both "{company}" and '
                f'"{alt}" -- companies with "and" in their names are '
                "often filed on job boards under either form."
            )
    return ""


# ============================================================
# Provider implementations
# ============================================================

class _LLMError(RuntimeError):
    """Generic, non-recoverable LLM failure (auth, bad model, parse fail)."""
    pass


class _LLMRateLimitError(_LLMError):
    """Marks an HTTP 429 from the provider.

    Distinguished from generic ``_LLMError`` so the dispatcher can
    decide *not* to fall back to the (inferior, frequently
    bot-blocked) scrape backend on a transient rate-limit failure --
    we'd rather wait it out than swap to a worse data source.
    """
    pass


# Public aliases so other modules (the dispatcher) can catch these
# without reaching into the underscore-prefixed names.
LLMError = _LLMError
LLMRateLimitError = _LLMRateLimitError


def _parse_anthropic_retry_after(headers, body: str) -> float:
    """Pick a reasonable wait time before retrying after a 429.

    Anthropic returns ``retry-after`` as a header on most rate-limit
    responses. We honour that when present, otherwise fall back to a
    fixed default that comfortably covers the 1-minute token-bucket
    window the org-tier rate limits use.
    """
    ra = headers.get("retry-after") if headers else None
    try:
        if ra:
            return max(1.0, float(ra))
    except (TypeError, ValueError):
        pass
    return 30.0


def _call_anthropic_once(
    api_key: str, model: str, prompt: str, timeout: int
):
    """Single shot of the Anthropic API. Raises on non-200.

    Returned tuple is ``(response_object, parsed_json)`` so the caller
    can inspect headers (for retry-after) without re-parsing.
    """
    if not api_key:
        raise _LLMError("Anthropic API key is empty")
    url = "https://api.anthropic.com/v1/messages"
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 4096,
        "system": _SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": prompt}],
        # web_search_20250305 works on every Claude 3.7+/4.x model the
        # app exposes. ``max_uses`` capped at 3 because each search
        # returns several results with encrypted_content blocks that
        # count toward the *next* turn's input tokens; on Haiku 4.5's
        # 50k input-tokens-per-minute org limit we burn that budget
        # very quickly with max_uses=5.
        "tools": [
            {
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 3,
            }
        ],
    }
    log.debug("Anthropic request: model=%s (with web_search)", model)
    safe_headers = {**headers, "x-api-key": "<redacted>"}
    logger.wire_log(
        "LLM REQUEST",
        provider="anthropic",
        url=url,
        headers=safe_headers,
        payload=payload,
    )
    effective_timeout = max(timeout, 90)
    try:
        r = requests.post(
            url, headers=headers, json=payload, timeout=effective_timeout
        )
    except Exception as exc:
        logger.wire_log("LLM ERROR", provider="anthropic", error=str(exc))
        raise _LLMError(f"Network error talking to Anthropic: {exc}") from exc
    body = r.text or ""
    logger.wire_log(
        "LLM RESPONSE",
        provider="anthropic",
        status=r.status_code,
        body=body,
    )
    return r, body


def _call_anthropic(
    api_key: str, model: str, prompt: str, timeout: int
) -> str:
    """Send a single completion request to Anthropic. Returns the text.

    Includes the server-side ``web_search`` tool so the model can look
    up current information. Costs ~$10 per 1,000 searches plus tokens,
    and requires the user's organization admin to enable web search
    in the Anthropic Console.

    Retries automatically on HTTP 429 (rate limit) up to two times,
    honouring the ``retry-after`` header. After the final retry,
    raises :class:`_LLMRateLimitError` so the dispatcher can choose to
    propagate the failure rather than degrading to a scrape backend.
    """
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        r, body = _call_anthropic_once(api_key, model, prompt, timeout)
        if r.status_code == 200:
            data = r.json()
            blocks = data.get("content") or []
            _log_web_search_activity(blocks)
            text_parts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
            return "\n".join(text_parts).strip()

        if r.status_code == 429:
            wait = _parse_anthropic_retry_after(r.headers, body)
            log.warning(
                "Anthropic rate-limited (attempt %d/%d). Sleeping %.1fs "
                "before retry.",
                attempt, max_attempts, wait,
            )
            logger.wire_log(
                "LLM RATE LIMIT",
                provider="anthropic",
                attempt=attempt,
                max_attempts=max_attempts,
                wait_seconds=wait,
            )
            if attempt >= max_attempts:
                raise _LLMRateLimitError(
                    f"Anthropic rate limit hit {max_attempts} times in a "
                    "row. The free/default tier on Haiku 4.5 caps input "
                    "at 50,000 tokens per minute, and each web_search "
                    "iteration burns ~30k–45k tokens. Wait a minute and "
                    "click Research Companies again, or reduce "
                    "max_uses, or upgrade your tier."
                )
            time.sleep(wait)
            continue

        snippet = body[:500]
        if "web_search" in snippet.lower() or "tool" in snippet.lower():
            raise _LLMError(
                f"Anthropic HTTP {r.status_code}: {snippet}\n\n"
                "Web search may not be enabled for your organization. "
                "Open https://console.anthropic.com and have an admin "
                "enable web search under your organization settings."
            )
        raise _LLMError(f"Anthropic HTTP {r.status_code}: {snippet}")

    # Unreachable -- the loop either returns or raises.
    raise _LLMError("Unexpected fall-through in Anthropic call")


def _log_web_search_activity(blocks: list) -> None:
    """Emit a compact wire-log summary of web_search tool activity."""
    queries = []
    results = []
    for b in blocks:
        t = b.get("type")
        if t == "server_tool_use" and b.get("name") == "web_search":
            q = (b.get("input") or {}).get("query")
            if q:
                queries.append(q)
        elif t == "web_search_tool_result":
            inner = b.get("content") or []
            # Per docs, inner is a list of {url, title} or an error object.
            if isinstance(inner, list):
                for item in inner:
                    if isinstance(item, dict) and item.get("type") == "web_search_result":
                        url = item.get("url")
                        title = item.get("title")
                        if url:
                            results.append(f"{title or '?'} :: {url}")
            elif isinstance(inner, dict) and inner.get("type") == "web_search_tool_result_error":
                results.append(f"ERROR: {inner.get('error_code')}")
    if queries or results:
        logger.wire_log(
            "LLM WEB SEARCH",
            provider="anthropic",
            queries="\n".join(queries) if queries else None,
            results="\n".join(results) if results else None,
        )


# ============================================================
# Provider registry
# ============================================================
#
# Most of the new providers we support speak the OpenAI chat-
# completions protocol. The differences are the endpoint URL,
# sometimes a custom header (OpenRouter conventionally sends
# ``HTTP-Referer``), and the set of model names. Anthropic and
# Google Gemini are the two that need their own request shape;
# everything else routes through ``_call_openai_compatible``.

# Each entry: provider key -> dict with:
#   "label":        human-readable name for UI dropdowns
#   "endpoint":     full URL for chat-completions (None for non-OpenAI shape)
#   "extra_headers": dict of fixed headers to add to every request
#   "models":       list of model id strings to expose in the dropdown
#
# Models lists are pragmatic defaults: the names known to be available
# at the time of writing. Users can paste a custom model id via the
# Settings field if their provider supports something not listed.
_PROVIDER_CONFIG = {
    # -----------------------------------------------------------------
    # Anthropic (Claude)
    #
    # Model ordering: newest / highest-capability first within each
    # tier (Opus, Sonnet, Haiku). Verified against the public model
    # status page. Models with a publicly-announced retirement date
    # within ~30 days are dropped here even if they still technically
    # work, so users picking a model today don't get a broken setup
    # next month. Last verified: 2026-05-13.
    # -----------------------------------------------------------------
    "anthropic": {
        "label": "Anthropic (Claude)",
        "endpoint": None,                  # uses dedicated path
        "extra_headers": {},
        "models": [
            # All Active; claude-opus-4-20250514 and
            # claude-sonnet-4-20250514 are deprecated with a
            # June 15, 2026 retirement and have been removed.
            "claude-opus-4-7",
            "claude-opus-4-6",
            "claude-opus-4-5-20251101",
            "claude-opus-4-1-20250805",
            "claude-sonnet-4-6",
            "claude-sonnet-4-5-20250929",
            "claude-haiku-4-5-20251001",
        ],
    },

    # -----------------------------------------------------------------
    # OpenAI
    #
    # GPT-5 generation models for chat completions. We deliberately
    # skip:
    #   * o-series reasoning models (o1, o3, etc.) -- they use a
    #     different message structure (no system prompt) that our
    #     OpenAI-compatible call would mangle.
    #   * Audio / vision / image-generation / video-generation models.
    #   * GPT-5 Pro variants -- those are Responses-API only.
    #   * GPT-4 family (4o, 4.1, 4-turbo) -- retired from ChatGPT
    #     Feb 13, 2026. API access is still working as of May 2026
    #     but OpenAI's pattern is that consumer retirements precede
    #     API deprecation; dropping these now avoids users picking
    #     a model that's likely to retire within months.
    # Last verified: 2026-05-13.
    # -----------------------------------------------------------------
    "openai": {
        "label": "OpenAI",
        "endpoint": "https://api.openai.com/v1/chat/completions",
        "extra_headers": {},
        "models": [
            # GPT-5.5 (current flagship; April 23, 2026)
            "gpt-5.5",
            # GPT-5.4 (December 2025)
            "gpt-5.4",
            "gpt-5.4-mini",
            "gpt-5.4-nano",
            # GPT-5 base (still active)
            "gpt-5",
            "gpt-5-mini",
            "gpt-5-nano",
        ],
    },

    # -----------------------------------------------------------------
    # Google Gemini
    #
    # Chat-capable Gemini text models. Image / video / audio /
    # robotics / TTS / embedding variants are skipped because they
    # don't fit the chat-completions pattern this app uses.
    #
    # Gemini moves fast on model IDs:
    #   * Gemini 3 Pro Preview (gemini-3-pro-preview) was SHUT DOWN
    #     on March 9, 2026 -- removed from this list.
    #   * Gemini 3.x line is currently mostly Preview-status with
    #     only gemini-3.1-flash-lite at Stable.
    #   * Gemini 2.0 family (gemini-2.0-flash, gemini-2.0-flash-lite)
    #     was deprecated and is no longer available to new projects,
    #     which is what triggered this whole revisit -- a user
    #     with a saved llm_keys entry pointing at gemini-2.0-flash
    #     was seeing the warning. Excluded here.
    # Last verified against ai.google.dev: 2026-05-13.
    # -----------------------------------------------------------------
    "gemini": {
        "label": "Google Gemini",
        "endpoint": None,                  # uses dedicated path
        "extra_headers": {},
        "models": [
            # Gemini 3.x (preview except where noted)
            "gemini-3.1-pro-preview",
            "gemini-3.1-flash-lite",           # Stable
            "gemini-3.1-flash-lite-preview",   # Preview update of the stable
            "gemini-3-flash-preview",
            # Gemini 2.5 (current generally-available)
            "gemini-2.5-pro",
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
        ],
    },

    # -----------------------------------------------------------------
    # xAI (Grok)
    #
    # OpenAI-compatible at api.x.ai/v1. xAI sent a mass-retirement
    # email on May 6, 2026: eight models (grok-4-1-fast-reasoning,
    # grok-4-1-fast-non-reasoning, grok-4-fast-reasoning,
    # grok-4-fast-non-reasoning, grok-4-0709, grok-code-fast-1,
    # grok-3, grok-imagine-image-pro) shut down May 15, 2026. The
    # surviving lineup is grok-4.3 (current flagship; $1.25/$2.50
    # per Mtok; 1M context; three reasoning_effort levels) plus
    # grok-4.20 / grok-4.20-non-reasoning.
    # Last verified: 2026-05-13.
    # -----------------------------------------------------------------
    "xai": {
        "label": "xAI (Grok)",
        "endpoint": "https://api.x.ai/v1/chat/completions",
        "extra_headers": {},
        "models": [
            "grok-4.3",
            "grok-4.20",
            "grok-4.20-non-reasoning",
        ],
    },

    # -----------------------------------------------------------------
    # OpenRouter
    #
    # OpenRouter aggregates hundreds of models. Listing every one
    # would be unmanageable and constantly stale, so the curated set
    # below covers a representative spread of the major providers
    # and price points. Users who want a specific OpenRouter-only
    # model (e.g. a Mistral or Llama variant we haven't listed) can
    # paste it via the "(custom)" entry in Settings.
    # -----------------------------------------------------------------
    "openrouter": {
        "label": "OpenRouter",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        # OpenRouter recommends an HTTP-Referer header so they can
        # attribute traffic. They accept anything; we send a generic
        # local-app referer rather than pretending to be a website.
        "extra_headers": {
            "HTTP-Referer": "https://github.com/anthropics/job-tracker",
            "X-Title": "Job Application Tracker",
        },
        "models": [
            # Anthropic via OpenRouter
            "anthropic/claude-opus-4.7",
            "anthropic/claude-sonnet-4.6",
            "anthropic/claude-haiku-4.5",
            # OpenAI via OpenRouter
            "openai/gpt-5.5",
            "openai/gpt-5.4",
            "openai/gpt-5.4-mini",
            "openai/gpt-5",
            "openai/gpt-5-mini",
            # Google via OpenRouter (3.1 Pro is preview-only upstream)
            "google/gemini-3.1-pro-preview",
            "google/gemini-3.1-flash-lite",
            "google/gemini-2.5-pro",
            "google/gemini-2.5-flash",
            # xAI via OpenRouter (post-May-15 lineup only)
            "x-ai/grok-4.3",
            "x-ai/grok-4.20",
            # DeepSeek via OpenRouter
            "deepseek/deepseek-v4-pro",
            "deepseek/deepseek-v4-flash",
            # Open-weight: Meta Llama, Mistral
            "meta-llama/llama-3.3-70b-instruct",
            "mistralai/mistral-large",
            "mistralai/mistral-medium",
            "mistralai/mixtral-8x22b-instruct",
            # Qwen via OpenRouter
            "qwen/qwen3-max",
            "qwen/qwen3.5-plus",
        ],
    },

    # -----------------------------------------------------------------
    # Qwen (Alibaba DashScope)
    #
    # Singapore endpoint; mainland-China users would point at
    # dashscope.aliyuncs.com (no -intl suffix), but international
    # is the right default for English-locale users.
    #
    # Qwen has dozens of dated snapshots and specialised variants
    # (VL, OCR, ASR, Omni, Math, Coder). We include only the
    # general-purpose chat models. Vision and OCR variants would
    # need a different request shape than what _call_openai_compatible
    # sends; including them would silently break.
    # -----------------------------------------------------------------
    "qwen": {
        "label": "Qwen (Alibaba DashScope)",
        "endpoint": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
        "extra_headers": {},
        "models": [
            # Qwen3.5 / Qwen3 flagship line
            "qwen3-max",
            "qwen3-max-preview",
            "qwen3.5-plus",
            "qwen3.5-flash",
            "qwen-max",
            "qwen-max-latest",
            "qwen-plus",
            "qwen-plus-latest",
            "qwen-flash",
            "qwen-turbo",
            "qwen-turbo-latest",
            # Qwen3 open-weight sizes (also hosted on DashScope)
            "qwen3-235b-a22b-instruct-2507",
            "qwen3-235b-a22b-thinking-2507",
            "qwen3-30b-a3b-instruct-2507",
            "qwen3-30b-a3b-thinking-2507",
            "qwen3-32b",
            "qwen3-14b",
            "qwen3-8b",
            # Coder variants (chat-completions compatible)
            "qwen3-coder-plus",
            "qwen3-coder-flash",
        ],
    },

    # -----------------------------------------------------------------
    # Perplexity
    #
    # All Sonar models include real-time web search by default --
    # that's the differentiator. Use these for company research where
    # current information matters; for everything else they're more
    # expensive than a plain LLM call without comparable benefits.
    # -----------------------------------------------------------------
    "perplexity": {
        "label": "Perplexity",
        "endpoint": "https://api.perplexity.ai/chat/completions",
        "extra_headers": {},
        "models": [
            "sonar-pro",
            "sonar-pro-search",          # multi-step agentic mode (Oct 2025)
            "sonar",
            "sonar-reasoning-pro",
            "sonar-reasoning",
            "sonar-deep-research",
        ],
    },

    # -----------------------------------------------------------------
    # DeepSeek
    #
    # OpenAI-compatible at api.deepseek.com. Two active models in V4:
    # pro (1.6T total / 49B active, frontier-tier) and flash (284B /
    # 13B, fast & cheap). The legacy deepseek-chat / deepseek-reasoner
    # names retire 2026-07-24; for now they still work as aliases for
    # V4-flash non-thinking / V4-flash thinking respectively. Including
    # them so users with old configs aren't surprised.
    # -----------------------------------------------------------------
    "deepseek": {
        "label": "DeepSeek",
        "endpoint": "https://api.deepseek.com/chat/completions",
        "extra_headers": {},
        "models": [
            "deepseek-v4-pro",
            "deepseek-v4-flash",
            # Legacy aliases (retire 2026-07-24).
            "deepseek-chat",
            "deepseek-reasoner",
        ],
    },
}


def get_provider_models(provider: str) -> list:
    """Return the list of model IDs known for a provider, or empty list."""
    cfg = _PROVIDER_CONFIG.get(provider)
    return list(cfg["models"]) if cfg else []


def list_providers() -> list:
    """Return [(key, label), ...] in display order."""
    return [(k, v["label"]) for k, v in _PROVIDER_CONFIG.items()]


# Populate PROVIDER_OPTIONS now that _PROVIDER_CONFIG exists. The
# placeholder ``[]`` at the top of the file is replaced here so the
# Settings dropdown sees the full list of provider/model combinations.
PROVIDER_OPTIONS = _build_provider_options()


def _call_openai_compatible(
    provider: str,
    api_key: str,
    model: str,
    prompt: str,
    timeout: int,
    *,
    system_prompt: str = None,
    response_format_json: bool = True,
    max_tokens: int = None,
) -> str:
    """Send a chat-completions request to any OpenAI-compatible provider.

    ``provider`` must be a key in ``_PROVIDER_CONFIG`` whose
    ``endpoint`` is non-None. Used for openai, xai, openrouter, qwen,
    and perplexity. Raises ``_LLMRateLimitError`` on 429 (no internal
    retry -- the caller decides whether to back off), ``_LLMError``
    on any other non-200.

    The system prompt defaults to the research-style ``_SYSTEM_PROMPT``;
    pass an explicit ``system_prompt`` for the title/company extraction
    path. ``response_format_json`` is best-effort -- many providers
    silently ignore it but it doesn't hurt to ask.
    """
    cfg = _PROVIDER_CONFIG.get(provider)
    if not cfg or not cfg.get("endpoint"):
        raise _LLMError(f"Provider {provider!r} is not OpenAI-compatible")
    if not api_key:
        raise _LLMError(f"{cfg['label']} API key is empty")

    url = cfg["endpoint"]
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    headers.update(cfg.get("extra_headers", {}))

    payload = {
        "model": model,
        "messages": [
            {"role": "system",
             "content": system_prompt if system_prompt else _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    if response_format_json:
        payload["response_format"] = {"type": "json_object"}
    if max_tokens:
        payload["max_tokens"] = max_tokens

    log.debug("%s request: model=%s url=%s", provider, model, url)
    safe_headers = {**headers, "Authorization": "<redacted>"}
    logger.wire_log(
        "LLM REQUEST",
        provider=provider,
        url=url,
        headers=safe_headers,
        payload=payload,
    )
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    except Exception as exc:
        logger.wire_log("LLM ERROR", provider=provider, error=str(exc))
        raise _LLMError(f"Network error talking to {cfg['label']}: {exc}") from exc
    body = r.text or ""
    logger.wire_log(
        "LLM RESPONSE",
        provider=provider, status=r.status_code, body=body,
    )
    if r.status_code == 429:
        raise _LLMRateLimitError(
            f"{cfg['label']} rate-limited (HTTP 429). Wait a minute "
            "and try again, or pick a different provider in Settings."
        )
    if r.status_code != 200:
        snippet = body[:300]
        # Some providers return "model not found" errors when the user
        # has typed a model name that's no longer current. Surface a
        # cleaner message for that case.
        if "model" in snippet.lower() and (
            "not found" in snippet.lower() or "does not exist" in snippet.lower()
        ):
            raise _LLMError(
                f"{cfg['label']} doesn't recognise model {model!r}. "
                f"Check the model name in Settings.\n\n{snippet}"
            )
        raise _LLMError(f"{cfg['label']} HTTP {r.status_code}: {snippet}")
    data = r.json()
    choices = data.get("choices") or []
    if not choices:
        raise _LLMError(f"{cfg['label']} response had no choices")
    return (choices[0].get("message") or {}).get("content", "").strip()


def _call_gemini(
    api_key: str,
    model: str,
    prompt: str,
    timeout: int,
    *,
    system_prompt: str = None,
    max_tokens: int = None,
) -> str:
    """Send a request to Google Gemini's generative-language API.

    Gemini has its own request shape, distinct from OpenAI. The model
    name goes in the URL path; the system prompt goes in a separate
    ``systemInstruction`` field; messages are ``contents`` with
    ``parts``. The auth key is passed as a header (preferred) so it
    doesn't show up in URL access logs.
    """
    if not api_key:
        raise _LLMError("Gemini API key is empty")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    payload = {
        "contents": [
            {"role": "user", "parts": [{"text": prompt}]},
        ],
        "systemInstruction": {
            "parts": [
                {"text": system_prompt if system_prompt else _SYSTEM_PROMPT}
            ],
        },
        "generationConfig": {"temperature": 0.2},
    }
    if max_tokens:
        payload["generationConfig"]["maxOutputTokens"] = max_tokens

    log.debug("Gemini request: model=%s", model)
    safe_headers = {**headers, "x-goog-api-key": "<redacted>"}
    logger.wire_log(
        "LLM REQUEST",
        provider="gemini", url=url,
        headers=safe_headers, payload=payload,
    )
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    except Exception as exc:
        logger.wire_log("LLM ERROR", provider="gemini", error=str(exc))
        raise _LLMError(f"Network error talking to Gemini: {exc}") from exc
    body = r.text or ""
    logger.wire_log(
        "LLM RESPONSE",
        provider="gemini", status=r.status_code, body=body,
    )
    if r.status_code == 429:
        raise _LLMRateLimitError(
            "Gemini rate-limited (HTTP 429). Wait a minute, "
            "or pick a different provider in Settings."
        )
    if r.status_code != 200:
        snippet = body[:300]
        raise _LLMError(f"Gemini HTTP {r.status_code}: {snippet}")
    data = r.json()
    # Gemini's response shape: candidates[].content.parts[].text
    candidates = data.get("candidates") or []
    if not candidates:
        # Sometimes Gemini blocks a response and returns no candidates
        # (with a "promptFeedback" block explaining why). Surface that
        # rather than just "empty response".
        feedback = data.get("promptFeedback") or {}
        if feedback:
            raise _LLMError(f"Gemini returned no candidates: {feedback}")
        raise _LLMError("Gemini returned no candidates")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "\n".join(p.get("text", "") for p in parts).strip()
    if not text:
        raise _LLMError("Gemini returned an empty response")
    return text


def _call_openai(
    api_key: str, model: str, prompt: str, timeout: int
) -> str:
    """Backwards-compatible OpenAI helper.

    Kept as a thin wrapper around ``_call_openai_compatible`` so old
    code that imports the symbol still works. New code should call
    the generic helper directly with a provider key.
    """
    return _call_openai_compatible(
        "openai", api_key, model, prompt, timeout,
    )


# ============================================================
# JSON parsing
# ============================================================

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _extract_json_blob(text: str) -> Optional[Dict[str, Any]]:
    """Pull a JSON object out of a model response.

    Models occasionally wrap output in ```json ... ``` fences or add a
    sentence of preamble despite instructions. With web_search enabled
    the model often writes "I'll search for X..." before the JSON, and
    intermediate text may itself contain ``{...}`` snippets from search
    results. To cope, we:

      1. Strip any markdown fences and try the whole thing.
      2. Walk balanced ``{...}`` blocks from right to left and return
         the last one that parses -- the JSON answer is always last.
      3. Fall back to first-``{`` / last-``}`` slice as a last resort.
    """
    if not text:
        return None
    candidate = _FENCE_RE.sub("", text).strip()
    try:
        return json.loads(candidate)
    except Exception:
        pass

    # Walk balanced brace blocks from the right. Track nesting depth so
    # we don't get confused by braces inside string literals or nested
    # objects.
    blocks = []
    depth = 0
    start = -1
    in_string = False
    escape = False
    for i, ch in enumerate(candidate):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    blocks.append((start, i + 1))
                    start = -1

    # Try blocks from last to first; the model's final answer is at
    # the end of the response.
    for s, e in reversed(blocks):
        try:
            obj = json.loads(candidate[s:e])
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue

    # Last-ditch: outermost-brace slice.
    s = candidate.find("{")
    e = candidate.rfind("}")
    if s != -1 and e > s:
        try:
            return json.loads(candidate[s:e + 1])
        except Exception:
            return None
    return None


# ============================================================
# Public API
# ============================================================

def research_company(
    provider: str,
    api_key: str,
    model: str,
    company: str,
    job_title: Optional[str],
    job_description: Optional[str] = None,
    timeout: int = 60,
) -> Dict[str, Optional[str]]:
    """Use an LLM to fill in the same shape as researcher.research_company.

    Always returns a dict with the four expected keys; values may be
    ``None`` when the model declined to answer.

    When ``job_description`` is provided, it gets folded into the
    user prompt so the model can use the JD body to disambiguate
    the company (parent organisations, sister brands, named
    products) and find the company website. Optional -- when absent,
    the model researches from the company name alone, as before.

    Raises :class:`_LLMError` (a subclass of :class:`RuntimeError`) when
    the API call itself fails or the response cannot be parsed at all.
    Callers in the UI should catch ``Exception`` and surface a friendly
    message.
    """
    prompt = _build_user_prompt(company, job_title, job_description)
    log.info(
        "LLM research: provider=%s model=%s company=%r title=%r jd=%s",
        provider, model, company, job_title,
        f"{len(job_description)} chars" if job_description else "none",
    )

    if provider == "anthropic":
        raw = _call_anthropic(api_key, model, prompt, timeout)
    elif provider == "gemini":
        raw = _call_gemini(api_key, model, prompt, timeout)
    elif provider in _PROVIDER_CONFIG:
        # Everything else (openai, xai, openrouter, qwen, perplexity)
        # speaks the OpenAI chat-completions protocol.
        raw = _call_openai_compatible(
            provider, api_key, model, prompt, timeout
        )
    else:
        raise _LLMError(f"Unknown LLM provider: {provider!r}")

    parsed = _extract_json_blob(raw)
    if parsed is None:
        log.warning("LLM returned unparseable response (%d chars)", len(raw))
        raise _LLMError(
            "Could not parse the model's response as JSON. "
            "Check debug.log for the raw text."
        )

    def _clean(value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return str(value)

    result = {
        "company_website": _clean(parsed.get("company_website")),
        "company_summary": _clean(parsed.get("company_summary")),
        "job_posting_url": _clean(parsed.get("job_posting_url")),
        "job_posting_text": _clean(parsed.get("job_posting_text")),
    }
    log.debug(
        "LLM result: website=%s posting=%s summary=%s text=%s",
        bool(result["company_website"]),
        bool(result["job_posting_url"]),
        f"{len(result['company_summary'])} chars" if result["company_summary"] else "none",
        f"{len(result['job_posting_text'])} chars" if result["job_posting_text"] else "none",
    )
    return result


def test_credentials(provider: str, api_key: str, model: str) -> str:
    """Issue a tiny request to verify the key works.

    Returns a short success message when the call succeeds, raises
    otherwise. Used by the "Test Connection" button in Settings.

    Each provider gets a tiny "say OK" prompt -- enough to verify
    auth and that the model name is recognised, without actually
    burning any meaningful token budget.
    """
    log.info("Testing LLM credentials: provider=%s model=%s", provider, model)
    probe = 'Reply with JSON: {"ok": true}'
    if provider == "anthropic":
        result = _call_anthropic(
            api_key, model,
            'Reply with the single word OK and nothing else.',
            timeout=20,
        )
    elif provider == "gemini":
        result = _call_gemini(
            api_key, model, probe, timeout=20,
            system_prompt="You reply with terse JSON only.",
            max_tokens=64,
        )
    elif provider in _PROVIDER_CONFIG:
        result = _call_openai_compatible(
            provider, api_key, model, probe, timeout=20,
            system_prompt="You reply with terse JSON only.",
            response_format_json=True, max_tokens=64,
        )
    else:
        raise _LLMError(f"Unknown LLM provider: {provider!r}")
    snippet = (result or "").strip()
    if not snippet:
        raise _LLMError("Empty response from the API")
    return f"Connected. Sample response: {snippet[:80]}"


# ============================================================
# Title / company extraction from a pasted job description
# ============================================================

_EXTRACT_SYSTEM_PROMPT = """\
You extract two specific fields from job-related text: the job title
and the company name. Reply ONLY with a JSON object and nothing else.
The JSON has exactly these keys: "job_title", "company". If you can't
determine a value, set it to null. Don't include explanations,
commentary, or markdown code fences -- just the JSON.
"""


def extract_title_and_company(
    provider: str,
    api_key: str,
    model: str,
    description: str,
    url: str = "",
    timeout: int = 30,
) -> Dict[str, Optional[str]]:
    """Pull (job_title, company) out of a pasted job description.

    Returns ``{"job_title": str|None, "company": str|None}``. Both
    keys are always present in the result; either value may be ``None``
    when the model couldn't determine that field.

    Raises ``_LLMRateLimitError`` on a 429 (the caller should propagate
    rather than silently degrade); ``_LLMError`` on any other failure
    (auth, parse, network).
    """
    description = (description or "").strip()
    url = (url or "").strip()
    if not description and not url:
        return {"job_title": None, "company": None}

    parts = ["Extract the job title and company from the text below."]
    if url:
        parts.append(f"Job posting URL: {url}")
    if description:
        # Cap the description we send to avoid blowing the context
        # window for very long postings -- the title and company are
        # almost always at the top of the doc, so a few thousand
        # characters is plenty.
        parts.append("Job description:")
        parts.append(description[:6000])
    prompt = "\n\n".join(parts)

    if provider == "anthropic":
        # Reuse the chat infra but with a different system prompt.
        # We also disable web_search for this call -- it's a pure
        # extraction task on text the user already provided, so a
        # search would just waste tokens and risk a rate limit.
        url_endpoint = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": 256,
            "system": _EXTRACT_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": prompt}],
        }
        logger.wire_log(
            "LLM EXTRACT REQUEST",
            provider="anthropic",
            url=url_endpoint,
            payload=payload,
        )
        try:
            r = requests.post(
                url_endpoint, headers=headers, json=payload, timeout=timeout
            )
        except Exception as exc:
            raise _LLMError(f"Network error talking to Anthropic: {exc}") from exc
        body = r.text or ""
        logger.wire_log(
            "LLM EXTRACT RESPONSE",
            provider="anthropic", status=r.status_code, body=body,
        )
        if r.status_code == 429:
            raise _LLMRateLimitError("Rate limited during title/company extraction")
        if r.status_code != 200:
            raise _LLMError(f"Anthropic HTTP {r.status_code}: {body[:300]}")
        data = r.json()
        blocks = data.get("content") or []
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    elif provider == "gemini":
        text = _call_gemini(
            api_key, model, prompt, timeout,
            system_prompt=_EXTRACT_SYSTEM_PROMPT, max_tokens=256,
        )
    elif provider in _PROVIDER_CONFIG:
        # All other providers use the OpenAI-compatible helper. The
        # response_format=json_object hint is best-effort across
        # providers; we still parse defensively below.
        text = _call_openai_compatible(
            provider, api_key, model, prompt, timeout,
            system_prompt=_EXTRACT_SYSTEM_PROMPT,
            response_format_json=True,
            max_tokens=256,
        )
    else:
        raise _LLMError(f"Unknown LLM provider: {provider!r}")

    parsed = _extract_json_blob(text)
    if not isinstance(parsed, dict):
        raise _LLMError(
            f"Could not parse extraction response as JSON: {text[:200]!r}"
        )
    title = parsed.get("job_title")
    company = parsed.get("company")
    # Sanitize: strip whitespace, treat empty/falsy/explicitly-null as None.
    def _clean(v):
        if v is None:
            return None
        s = str(v).strip()
        return s or None
    return {"job_title": _clean(title), "company": _clean(company)}


# ============================================================
# Interview guide generation
# ============================================================

_INTERVIEW_SYSTEM_PROMPT = """\
You are a senior interviewer preparing a focused, practical interview
guide for a candidate's upcoming interview. The user will give you:

  * a custom instruction prompt describing the interview style they
    want (technical-deep-dive, behavioural, system-design, etc.)
  * the candidate's CV
  * the candidate's cover letter
  * a "fit assessment" the candidate has written
  * the company name, job title, and original job posting text

Produce a Word-document-style interview guide as Markdown. Use these
top-level sections (## headings), in this order:

  ## Overview
      Two or three sentences summarizing the role, the candidate's fit,
      and the angle of attack the user requested.
  ## Key questions
      A numbered list of 8-12 questions tailored to this candidate
      and role. Mix prepared and adaptive questions per the prompt.
  ## Areas to probe deeper
      A bulleted list of specific topics from the CV / cover letter /
      fit assessment that deserve follow-up. Reference concrete points
      so the interviewer knows where in the documents to look.
  ## Possible candidate concerns
      A bulleted list of concerns the interviewer should be ready to
      address, drawn from the candidate's documents.
  ## Talking points about the company
      A bulleted list of things to mention or be prepared to discuss
      about the company / role itself.

Use plain Markdown -- ##, ###, numbered lists, bullet lists. No code
fences. No commentary outside the structure above. Do not invent
information that isn't supported by the candidate's documents or the
job description.
"""


def generate_interview_guide(
    provider: str,
    api_key: str,
    model: str,
    user_prompt: str,
    cv_text: str,
    cover_letter_text: str,
    fit_assessment_text: str,
    company: str,
    job_title: str,
    job_posting_text: str,
    timeout: int = 120,
) -> str:
    """Ask the configured LLM to produce an interview guide.

    Returns the raw markdown body produced by the model. The caller
    is responsible for converting that to a .docx file.

    The prompt structure is:

      <system>: instructions for what shape the guide should take
      <user>:  user_prompt followed by a clearly-delimited context
               block containing each input document.

    Empty inputs (e.g. no CV scanned yet) are still passed in as
    sections with a "(none provided)" placeholder so the model knows
    they were considered and absent rather than forgotten.
    """
    if not (user_prompt or "").strip():
        raise _LLMError("Interview prompt is empty")

    def _section(label: str, text: Optional[str]) -> str:
        text = (text or "").strip()
        if not text:
            return f"--- {label} ---\n(none provided)"
        # Cap at ~12k chars per section so a very long CV doesn't blow
        # the context window; the model gets the meat from the start.
        if len(text) > 12000:
            text = text[:12000] + "\n\n[...truncated...]"
        return f"--- {label} ---\n{text}"

    context_parts = [
        f"Company: {company or '(unknown)'}",
        f"Job title: {job_title or '(unknown)'}",
        "",
        _section("Job posting", job_posting_text),
        "",
        _section("Candidate CV", cv_text),
        "",
        _section("Candidate cover letter", cover_letter_text),
        "",
        _section("Candidate fit assessment", fit_assessment_text),
    ]
    user_message = (
        user_prompt.strip()
        + "\n\n=== Context for this interview ===\n\n"
        + "\n".join(context_parts)
    )

    log.info(
        "Interview guide: provider=%s model=%s company=%r title=%r "
        "(cv=%d, cl=%d, fit=%d, jd=%d chars)",
        provider, model, company, job_title,
        len(cv_text or ""), len(cover_letter_text or ""),
        len(fit_assessment_text or ""), len(job_posting_text or ""),
    )

    if provider == "anthropic":
        # Dedicated Anthropic path. No web_search tool -- we already
        # have all the context we need; a search would just spend
        # tokens and risk a rate limit. Inlined rather than reusing
        # _call_anthropic_once because that function has a fixed
        # system prompt and tools list, and threading kwargs through
        # it would ripple into callers we don't want to touch.
        url_endpoint = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": 4096,
            "system": _INTERVIEW_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_message}],
        }
        logger.wire_log(
            "LLM INTERVIEW REQUEST",
            provider="anthropic", url=url_endpoint, payload=payload,
        )
        try:
            r = requests.post(
                url_endpoint, headers=headers, json=payload, timeout=timeout
            )
        except Exception as exc:
            raise _LLMError(f"Network error talking to Anthropic: {exc}") from exc
        body = r.text or ""
        logger.wire_log(
            "LLM INTERVIEW RESPONSE",
            provider="anthropic", status=r.status_code, body=body,
        )
        if r.status_code == 429:
            raise _LLMRateLimitError(
                "Anthropic rate-limited during interview-guide generation"
            )
        if r.status_code != 200:
            raise _LLMError(f"Anthropic HTTP {r.status_code}: {body[:300]}")
        data = r.json()
        blocks = data.get("content") or []
        text = "\n".join(
            b.get("text", "") for b in blocks if b.get("type") == "text"
        ).strip()
        if not text:
            raise _LLMError("Anthropic returned an empty interview guide")
        return text
    elif provider == "gemini":
        return _call_gemini(
            api_key, model, user_message, timeout,
            system_prompt=_INTERVIEW_SYSTEM_PROMPT,
            max_tokens=4096,
        )
    elif provider in _PROVIDER_CONFIG:
        # OpenAI-compatible. response_format=json_object would be
        # wrong here -- we want markdown, not JSON.
        return _call_openai_compatible(
            provider, api_key, model, user_message, timeout,
            system_prompt=_INTERVIEW_SYSTEM_PROMPT,
            response_format_json=False,
            max_tokens=4096,
        )
    raise _LLMError(f"Unknown LLM provider: {provider!r}")
