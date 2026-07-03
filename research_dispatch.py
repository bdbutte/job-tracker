# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Unified dispatcher that picks between LLM and scrape research.

Centralising the decision in one place keeps the workers and any
future callers tiny.  Settings live in the ``settings`` table; when
``research_use_llm`` is ``"1"`` and a provider/key are configured, the
LLM path is used.  Anything else falls back to the scrape path.
"""
from __future__ import annotations

from typing import Dict, Optional

import db
import llm_researcher
import logger
import researcher

log = logger.get_logger("research_dispatch")


# ============================================================
# Settings helpers
# ============================================================

def is_llm_enabled() -> bool:
    """True when at least one use case has a key assigned.

    Replaces the old ``research_use_llm`` toggle: instead of a global
    on/off switch, the LLM is "enabled" exactly when the user has
    pointed at least one of the use-case dropdowns at a library entry.
    """
    for uc_key, _, _ in db.LLM_USE_CASES:
        if db.get_llm_key_for_use_case(uc_key) is not None:
            return True
    return False


def get_llm_credentials_for(use_case: str) -> Optional[Dict[str, str]]:
    """Return ``{provider, model, api_key, name}`` for a use case, or None.

    The name is included so callers can put it in log messages
    ("Researching with key=Personal Anthropic"). Returns ``None`` when
    the use case isn't assigned to any library entry.
    """
    entry = db.get_llm_key_for_use_case(use_case)
    if not entry:
        return None
    return {
        "provider": entry["provider"],
        "model": entry["model"],
        "api_key": entry["api_key"],
        "name": entry["name"],
    }


def is_llm_configured_for(use_case: str) -> bool:
    """True when the named use case has a key assigned with all fields."""
    creds = get_llm_credentials_for(use_case)
    if not creds:
        return False
    return bool(
        (creds.get("provider") or "").strip()
        and (creds.get("model") or "").strip()
        and (creds.get("api_key") or "").strip()
    )


# -----------------------------------------------------------------
# Backwards-compatibility shims.
#
# A handful of call sites (and tests) still ask for "the" LLM provider
# / model / key without specifying a use case. Those calls now resolve
# to the "research" use case, since that was the original sole user
# of these settings. New code should use ``get_llm_credentials_for``
# directly so the dependency is explicit.
# -----------------------------------------------------------------

def is_llm_configured() -> bool:
    """Legacy: True when the research use case has a key assigned."""
    return is_llm_configured_for("research")


def get_llm_provider() -> str:
    creds = get_llm_credentials_for("research")
    return (creds or {}).get("provider", "") or ""


def get_llm_model() -> str:
    creds = get_llm_credentials_for("research")
    return (creds or {}).get("model", "") or ""


def get_llm_api_key() -> str:
    creds = get_llm_credentials_for("research")
    return (creds or {}).get("api_key", "") or ""


# ============================================================
# LinkedIn cookie
# ============================================================
#
# When the user pastes their ``li_at`` session cookie in Settings, the
# dispatcher calls our LinkedIn-aware fetcher after the LLM produces
# a LinkedIn job URL. The cookie unlocks two things the unauthenticated
# Anthropic web_search can't see: the full "About the job" body and
# the "People you can reach out to" widget.
#
# The cookie is stored in plain text in the settings table, the same
# way the API key is. It's only sent to linkedin.com (the requests
# Session sets a domain-scoped cookie). It still represents the
# user's logged-in LinkedIn session, though, so the Settings UI flags
# it as sensitive.

LINKEDIN_COOKIE_KEY = "linkedin_li_at_cookie"


def get_linkedin_cookie() -> str:
    """Return the stored ``li_at`` cookie value, or empty string."""
    return db.get_setting(LINKEDIN_COOKIE_KEY, "") or ""


def set_linkedin_cookie(cookie: str) -> None:
    db.set_setting(LINKEDIN_COOKIE_KEY, (cookie or "").strip())


# ============================================================
# Dispatch
# ============================================================

def _maybe_enrich_with_linkedin(
    result: Dict[str, Optional[str]],
) -> Dict[str, Optional[str]]:
    """If ``result`` has a LinkedIn job URL, fetch it with our cookie.

    The fetch enriches the result with:
      * ``job_posting_text`` — the body under "About the job", which
        is more reliable than whatever the upstream backend captured.
        Only overwrites when the existing value is empty/short, so a
        good scrape from Indeed isn't silently replaced.
      * ``people_contacts`` — list of {"name", "profile_url"} from the
        "People you can reach out to" widget. Only present on
        authenticated fetches.

    No-ops on non-LinkedIn URLs and on missing cookies. Failures are
    logged and swallowed -- enrichment is best-effort, never a reason
    to fail the whole research call.
    """
    url = result.get("job_posting_url")
    if not url or not researcher.is_linkedin_job_url(url):
        return result
    cookie = get_linkedin_cookie()
    if not cookie:
        log.debug(
            "LinkedIn URL but no cookie configured; skipping enrichment"
        )
        return result
    try:
        details = researcher.fetch_linkedin_job_details(url, cookie)
    except Exception:
        log.exception("LinkedIn enrichment failed")
        return result
    if not details:
        return result
    about = details.get("about_the_job")
    contacts = details.get("people_contacts") or []
    # Tag every fresh contact as ``source: linkedin`` so the DB merge
    # layer can keep the user's manually-added contacts when these
    # come back. The actual merge happens in db.update_research --
    # we just deliver the freshly-fetched LinkedIn rows here.
    for c in contacts:
        if isinstance(c, dict) and "source" not in c:
            c["source"] = "linkedin"
    enriched = dict(result)
    # Prefer LinkedIn's "About the job" when we have it, but only
    # overwrite if it's noticeably longer than what we already have
    # (so a 4000-char Greenhouse capture isn't replaced by a 200-char
    # LinkedIn fragment from a malformed page).
    existing_text = result.get("job_posting_text") or ""
    if about and len(about) > max(200, len(existing_text)):
        enriched["job_posting_text"] = about
    enriched["people_contacts"] = contacts
    log.info(
        "LinkedIn enrichment: %s about=%s, contacts=%d",
        url,
        f"{len(about)} chars" if about else "none",
        len(contacts),
    )
    return enriched


def research_company(
    company: str,
    job_title: Optional[str],
    job_description: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """Dispatch to the configured backend.

    Returns the same shape as ``researcher.research_company`` no matter
    which backend ran, so callers can be backend-agnostic. May add a
    ``people_contacts`` key when LinkedIn enrichment runs.

    ``job_description`` is optional. When the LLM backend is in use
    and the JD is present, the model gets it as context for finding
    the company website and writing a more accurate summary. The
    scrape backend ignores it -- it's a search-engine path with no
    way to feed in extra text.

    Fallback behaviour: on a non-rate-limit LLM failure we fall back
    to the scrape path so the user still gets *something*. On a rate
    limit (HTTP 429) we deliberately do **not** fall back -- the user
    paid for the LLM, and silently degrading to DuckDuckGo (which is
    frequently bot-blocked, so returns nothing) is worse than just
    raising. The bulk worker treats per-company exceptions as
    "returned no data" and the row stays in the retry pool.
    """
    creds = get_llm_credentials_for("research")
    if creds:
        provider = creds["provider"]
        model = creds["model"]
        try:
            log.info(
                "Dispatching to LLM (%s / %s, key=%s, jd=%s)",
                provider, model, creds["name"],
                f"{len(job_description)} chars" if job_description else "none",
            )
            result = llm_researcher.research_company(
                provider,
                creds["api_key"],
                model,
                company,
                job_title,
                job_description=job_description,
            )
            return _maybe_enrich_with_linkedin(result)
        except llm_researcher.LLMRateLimitError as exc:
            # Rate limit is transient -- propagate so the worker logs
            # it as "no data" and retries on the next click. Falling
            # through to the bot-blocked scrape backend just hides
            # the real cause.
            log.warning("LLM rate-limited; not falling back: %s", exc)
            raise
        except Exception:
            log.exception(
                "LLM research failed; falling back to scrape research"
            )
            # Fall through to scrape path so the user always gets *something*.

    log.info("Dispatching to scrape researcher")
    # Scrape researcher doesn't take a JD -- it searches DuckDuckGo for
    # the company name. We accept the parameter and silently ignore it
    # so callers can pass it unconditionally.
    result = researcher.research_company(company, job_title)
    return _maybe_enrich_with_linkedin(result)
