# Copyright (c) 2026 Brian Butte. All rights reserved.

"""Best-effort web research for company information.

Uses public, no-key endpoints:
  * DuckDuckGo HTML for general web search.
  * Wikipedia REST API for business summaries.
  * Direct HTML scraping as a last resort.

Results are inherently fuzzy. All values may be ``None``; the user should
verify and edit anything important.
"""
from __future__ import annotations

import re
import time
from typing import Any, Optional, Dict, List, Tuple
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import logger

log = logger.get_logger("researcher")


# Domains we never want to treat as the "official" company website.
JOB_BOARDS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "monster.com",
    "ziprecruiter.com", "simplyhired.com", "careerbuilder.com",
    "dice.com", "jobvite.com", "lever.co", "greenhouse.io",
    "workday.com", "myworkdayjobs.com", "taleo.net", "icims.com",
    "smartrecruiters.com", "bamboohr.com", "ashbyhq.com",
    "wellfound.com", "angel.co", "builtin.com",
}
NON_COMPANY_DOMAINS = JOB_BOARDS | {
    "wikipedia.org", "wikidata.org", "youtube.com", "facebook.com",
    "twitter.com", "x.com", "reddit.com", "crunchbase.com", "bloomberg.com",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

REQUEST_TIMEOUT = 15
POLITE_DELAY = 0.5  # seconds between web requests


def _logged_get(url: str, **kwargs) -> requests.Response:
    """Wrapper around requests.get that mirrors the call into wire.log.

    Used everywhere in this module so a single grep over wire.log shows
    every outbound request the scrape backend made during research.
    """
    logger.wire_log(
        "HTTP REQUEST",
        method="GET",
        url=url,
        headers=kwargs.get("headers"),
    )
    try:
        r = requests.get(url, **kwargs)
    except Exception as exc:
        logger.wire_log("HTTP ERROR", url=url, error=str(exc))
        raise
    # Truncate the response body in the wire log -- a search results
    # page can easily be hundreds of KB and we want the file to remain
    # navigable, not a memory dump.
    body = r.text or ""
    truncated = body[:4000]
    if len(body) > len(truncated):
        truncated += f"\n... [truncated {len(body) - len(truncated)} more chars]"
    logger.wire_log(
        "HTTP RESPONSE",
        url=url,
        status=r.status_code,
        bytes=len(body),
        body=truncated,
    )
    return r


def _domain(url: str) -> str:
    return urlparse(url).netloc.lower().lstrip(".").removeprefix("www.")


def ddg_search(query: str, max_results: int = 10) -> List[Tuple[str, str]]:
    """Return a list of ``(url, title)`` from DuckDuckGo's HTML endpoint.

    DDG aggressively bot-detects the requests library -- when it does,
    the response is a 200 OK page that contains an ``anomaly-modal``
    div asking the human to confirm they aren't a bot. Without
    detecting this we silently parse zero results for every query and
    the user has no idea why everything's empty. Detect it and emit a
    clear wire-log entry so the failure is at least diagnosable.
    """
    try:
        url = f"https://html.duckduckgo.com/html/?q={quote(query)}"
        r = _logged_get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if r.status_code != 200:
            logger.wire_log(
                "DDG ERROR",
                query=query,
                status=r.status_code,
                detail="non-200 response",
            )
            return []
        text = r.text or ""
        # The challenge page contains both of these strings reliably;
        # check both so we don't false-positive on a page that just
        # happens to mention "bots" in a result snippet.
        if "anomaly-modal" in text and "bots use DuckDuckGo" in text:
            logger.wire_log(
                "DDG BLOCKED",
                query=query,
                detail=(
                    "DuckDuckGo served a bot-challenge page instead of "
                    "search results. The scrape backend cannot work "
                    "around this -- enable the LLM backend in Settings "
                    "to bypass DuckDuckGo entirely."
                ),
            )
            return []
        soup = BeautifulSoup(text, "html.parser")
        results: List[Tuple[str, str]] = []
        for a in soup.select("a.result__a"):
            href = a.get("href", "")
            title = a.get_text(strip=True)
            if href.startswith("http"):
                results.append((href, title))
                if len(results) >= max_results:
                    break
        if not results:
            logger.wire_log(
                "DDG EMPTY",
                query=query,
                detail=(
                    "DDG returned a 200 page with no parseable results "
                    "and no challenge marker. The page layout may have "
                    "changed."
                ),
            )
        return results
    except Exception as exc:
        logger.wire_log("DDG EXCEPTION", query=query, error=str(exc))
        return []


def find_company_website(company: str) -> Optional[str]:
    """Pick the most likely canonical company URL from a search.

    Tries every ``&``/``and`` variant of the company name -- "Smith &
    Co" and "Smith and Co" both get searched, and the first sensible
    domain that comes back wins.
    """
    for variant in expand_company_name_variants(company):
        results = ddg_search(f"{variant} official website")
        for url, _ in results:
            d = _domain(url)
            if not d:
                continue
            if any(bad in d for bad in NON_COMPANY_DOMAINS):
                continue
            return f"https://{d}"
    return None


def find_job_posting(
    company: str, job_title: Optional[str]
) -> Optional[Tuple[str, Optional[str]]]:
    """Best-effort job posting (URL, captured text).

    Returns ``None`` when no posting can be found.  The text portion may
    itself be ``None`` if we found a URL but couldn't extract its body
    (e.g. the page is JS-only or 403's our user-agent).

    Postings on dedicated job boards (LinkedIn, Indeed, Greenhouse,
    Lever, Workday, etc.) are explicitly preferred -- LinkedIn most
    strongly. Each query is run for every ``&``/``and`` variant of the
    company name so we catch postings filed under either spelling.
    """
    if not job_title:
        return None

    company_variants = expand_company_name_variants(company)
    if not company_variants:
        return None

    # Build the query templates once. ``{c}`` is substituted with each
    # variant. LinkedIn-only queries come first because LinkedIn is the
    # strongly-preferred source.
    query_templates = [
        '"{c}" "{t}" site:linkedin.com/jobs',
        '"{c}" "{t}" site:linkedin.com',
        '"{c}" "{t}" (site:linkedin.com OR site:indeed.com '
        'OR site:greenhouse.io OR site:lever.co OR site:ashbyhq.com '
        'OR site:smartrecruiters.com OR site:myworkdayjobs.com)',
        '"{c}" "{t}" linkedin OR indeed OR greenhouse',
        '"{c}" "{t}" careers',
        '"{c}" "{t}" job',
        '{c} {t} careers',
        '{c} {t} job posting',
    ]

    # Cross-product (template × variant). Variants for the same template
    # are kept adjacent so an early variant hit on a high-priority
    # template doesn't get lost under a later variant of a worse template.
    queries: List[str] = []
    for tpl in query_templates:
        for variant in company_variants:
            queries.append(tpl.format(c=variant, t=job_title))

    company_lower = company.lower()
    title_words = [
        w.lower() for w in re.findall(r"\w+", job_title) if len(w) > 2
    ]

    candidates: List[Tuple[int, str, str]] = []  # (score, url, title)
    seen_urls: set[str] = set()

    # We deliberately *don't* break on the first query that yields any
    # candidate the way the old code did. With LinkedIn given a +30
    # head-start in scoring, exhausting a couple of queries makes a
    # LinkedIn URL much more likely to surface even when DDG ranks an
    # aggregator higher.
    for query in queries:
        for url, title in ddg_search(query, max_results=10):
            if url in seen_urls:
                continue
            seen_urls.add(url)
            score = _score_job_posting(url, title, company_lower, title_words)
            if score > 0:
                candidates.append((score, url, title))
        # Stop early once we have a confident LinkedIn result so we
        # don't spam DDG with unnecessary queries -- LinkedIn /jobs/view
        # scores >= 30, anything else < 30, so this is a safe cutoff.
        if any(c[0] >= 30 for c in candidates):
            break

    if not candidates:
        return None

    candidates.sort(key=lambda c: -c[0])
    best_url = candidates[0][1]
    text = fetch_posting_text(best_url)
    return (best_url, text)


# Job-board domains we *prefer* when looking for postings.  Listed in
# rough order of how machine-readable their pages are -- LinkedIn first
# because the typical user already lives there.
PREFERRED_BOARDS = (
    # LinkedIn is treated as the strongly-preferred source. Other boards
    # are kept as a safety net for companies that don't post to LinkedIn,
    # but their score never beats a real LinkedIn /jobs/view/ URL.
    "linkedin.com",
    "indeed.com",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "workday.com",
    "jobvite.com",
    "icims.com",
    "wellfound.com",
    "glassdoor.com",
    "ziprecruiter.com",
    "monster.com",
    "builtin.com",
    "dice.com",
)


def expand_company_name_variants(name: str) -> List[str]:
    """Return the user-typed name plus an ``&``/``and`` swapped variant.

    Companies with ``&`` and ``and`` in their names are inconsistent on
    job boards -- some list "Smith & Co", others list "Smith and Co",
    sometimes both. We try both forms when searching so a hit on
    either surface gets seen. Only whole-word "and" is normalized so
    we don't damage names like "Anderson" or "Sandbox".
    """
    name = (name or "").strip()
    if not name:
        return []
    variants = [name]
    if "&" in name:
        # Replace each ampersand with " and " (collapsing extra
        # whitespace) and add as a separate variant.
        alt = re.sub(r"\s*&\s*", " and ", name)
        alt = re.sub(r"\s+", " ", alt).strip()
        if alt and alt != name:
            variants.append(alt)
    # Match " and " with whitespace boundaries so "Anderson" survives.
    if re.search(r"\b[Aa]nd\b", name):
        alt = re.sub(r"\s+[Aa]nd\s+", " & ", name)
        alt = re.sub(r"\s+", " ", alt).strip()
        if alt and alt not in variants:
            variants.append(alt)
    return variants


def _score_job_posting(
    url: str, title: str, company_lower: str, title_words: List[str]
) -> int:
    """Heuristic scoring for a search result against (company, title).

    Higher is better.  Zero (or negative) means "skip".

    LinkedIn is given a deliberately large head-start: a real LinkedIn
    /jobs/view URL outscores any other board by enough that ties on
    secondary criteria (title-word matches, company-in-URL bonuses)
    cannot lift another board ahead. This matches the user's stated
    preference for LinkedIn as the canonical posting source.
    """
    domain = _domain(url)
    if not domain:
        return 0

    score = 0
    title_lower = title.lower()
    path_lower = url.lower()

    # Strong preference: the result is on a known job board. LinkedIn
    # posting URLs follow the /jobs/view/<id> pattern; recognising it
    # explicitly avoids picking up profile or company pages by mistake.
    # The LinkedIn bonus (+30) is roughly twice every secondary signal
    # combined, so any LinkedIn /jobs/view URL with a sensible title
    # match wins against any non-LinkedIn alternative.
    if "linkedin.com" in domain and "/jobs/view" in path_lower:
        score += 30
    elif "linkedin.com" in domain and "/jobs/" in path_lower:
        score += 22
    elif any(board in domain for board in PREFERRED_BOARDS):
        score += 10
        # Boards generally publish postings under /jobs/, /job/, /careers/.
        if any(seg in path_lower for seg in ("/jobs/", "/job/", "/careers", "/listing")):
            score += 3

    # Company's own careers site (e.g. careers.acme.com) -- still useful,
    # ranked just below the job-board canonical posting.
    if (
        company_lower
        and company_lower.replace(" ", "") in domain.replace("-", "")
    ):
        score += 6
        if any(seg in path_lower for seg in ("/careers", "/career", "/jobs/", "/job/")):
            score += 3

    # Boost when the result title mentions the company.
    if company_lower and company_lower in title_lower:
        score += 3

    # Match individual words from the job title in the result title.
    matched = sum(1 for w in title_words if w in title_lower)
    score += matched

    # Penalise obvious non-postings.  Profile pages, news articles, the
    # company's "about" page -- none of these are what we're after.
    if any(seg in path_lower for seg in ("/in/", "/about", "/company/", "/news/")):
        if "/jobs/" not in path_lower and "/job/" not in path_lower:
            score -= 5

    return score


def fetch_posting_text(url: str, max_chars: int = 8000) -> Optional[str]:
    """Fetch a job-posting URL and return readable plain text.

    Returns ``None`` when the page is unreachable or contains no useful
    text.  Truncated to ``max_chars`` so a single row in the database
    doesn't explode (postings can be very long).

    For LinkedIn URLs this just returns the visible posting text;
    structured extraction (About-the-job body, people contacts) lives
    in :func:`fetch_linkedin_job_details` and runs separately when a
    cookie is available.
    """
    if not url:
        return None
    try:
        r = _logged_get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "html.parser")
        # Drop script / style / nav / footer noise so the text is readable.
        for tag in soup(["script", "style", "noscript", "nav",
                         "header", "footer", "form", "aside"]):
            tag.decompose()
        # Prefer common posting containers; fall back to <main> or <body>.
        node = (
            soup.select_one("article")
            or soup.select_one("main")
            or soup.select_one("[role=main]")
            or soup.body
        )
        if node is None:
            return None
        text = node.get_text(separator="\n", strip=True)
        # Collapse 3+ blank lines into one for readability.
        cleaned: List[str] = []
        blank_run = 0
        for line in text.splitlines():
            stripped = line.strip()
            if stripped:
                cleaned.append(stripped)
                blank_run = 0
            else:
                blank_run += 1
                if blank_run < 2:
                    cleaned.append("")
        result = "\n".join(cleaned).strip()
        if len(result) < 80:
            return None
        return result[:max_chars]
    except Exception:
        return None


def get_wikipedia_summary(company: str) -> Optional[str]:
    """Fetch a short summary from the English Wikipedia REST API."""
    try:
        url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(company)}"
        r = _logged_get(
            url,
            headers={"User-Agent": "JobApplicationTracker/1.0"},
            timeout=REQUEST_TIMEOUT,
        )
        if r.status_code != 200:
            return None
        data = r.json()
        # "disambiguation" pages aren't useful.
        if data.get("type") == "disambiguation":
            return None
        extract = data.get("extract") or ""
        if len(extract) < 50:
            return None
        return extract
    except Exception:
        return None


def get_website_summary(url: str) -> Optional[str]:
    """Pull a short description from meta tags or the first paragraph."""
    if not url:
        return None
    try:
        r = _logged_get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "html.parser")
        for selector in [
            ("meta", {"name": "description"}),
            ("meta", {"property": "og:description"}),
            ("meta", {"name": "twitter:description"}),
        ]:
            tag = soup.find(*selector)
            if tag and tag.get("content"):
                content = tag["content"].strip()
                if len(content) > 40:
                    return content[:1000]
        # Fall back to the first non-trivial <p>.
        for p in soup.find_all("p"):
            text = p.get_text(strip=True)
            if len(text) > 80:
                return text[:1000]
    except Exception:
        pass
    return None


def research_company(company: str, job_title: Optional[str]) -> Dict[str, Optional[str]]:
    """Look up website, summary, and job posting for one application.

    Returns a dict containing ``company_website``, ``company_summary``,
    ``job_posting_url``, and ``job_posting_text`` -- any/all of which
    may be ``None`` if the corresponding lookup failed.
    """
    log.info("Researching company=%r, job_title=%r", company, job_title)
    website = find_company_website(company)
    log.debug("Website lookup -> %s", website)
    time.sleep(POLITE_DELAY)

    summary = get_wikipedia_summary(company)
    log.debug("Wikipedia summary -> %s",
              "found (%d chars)" % len(summary) if summary else "none")
    if not summary and website:
        time.sleep(POLITE_DELAY)
        summary = get_website_summary(website)
        log.debug("Website meta summary -> %s",
                  "found (%d chars)" % len(summary) if summary else "none")

    time.sleep(POLITE_DELAY)
    posting = find_job_posting(company, job_title)
    if posting is None:
        job_url, job_text = None, None
    else:
        job_url, job_text = posting
    log.debug(
        "Job posting -> url=%s text=%s",
        job_url,
        f"{len(job_text)} chars" if job_text else "none",
    )

    return {
        "company_website": website,
        "company_summary": summary,
        "job_posting_url": job_url,
        "job_posting_text": job_text,
    }


# ============================================================
# LinkedIn-aware extraction (authenticated)
# ============================================================
#
# These helpers fetch a LinkedIn job page using the user's session
# cookie. The cookie is configured in Settings (it never leaves the
# user's machine via API requests -- it's only sent to linkedin.com).
# Without a cookie LinkedIn serves a guest preview that contains
# almost no structured content; with a valid ``li_at`` cookie the
# full posting body and people-you-can-reach-out-to widget are
# rendered server-side in the HTML, so a static fetch is sufficient
# (no JavaScript / no Selenium needed).
#
# These functions fail silently and return ``None`` for missing data
# rather than raising -- LinkedIn changes its markup frequently and
# we don't want a small layout tweak on their side to break the
# whole research flow.

def is_linkedin_job_url(url: str) -> bool:
    """True if ``url`` looks like a LinkedIn job posting URL."""
    if not url:
        return False
    domain = _domain(url)
    return bool(domain and "linkedin.com" in domain
                and "/jobs/view" in url.lower())


def _linkedin_session(li_at_cookie: str) -> requests.Session:
    """Build a requests.Session pre-loaded with the LinkedIn cookie.

    The cookie is scoped to ``.linkedin.com`` so it's only sent to
    LinkedIn -- we never leak it to other domains even if a redirect
    chain bounces us off-site.
    """
    s = requests.Session()
    s.headers.update(HEADERS)
    if li_at_cookie:
        s.cookies.set(
            "li_at",
            li_at_cookie.strip(),
            domain=".linkedin.com",
            path="/",
        )
    return s


def _extract_about_the_job(soup: BeautifulSoup) -> Optional[str]:
    """Return the body text of LinkedIn's "About the job" section.

    LinkedIn renames classes frequently (it's seen
    ``show-more-less-html__markup``, ``jobs-description__container``,
    ``jobs-box__html-content`` and others depending on the layout
    variant served), so we look up by the literal heading text
    instead. Falls back to the largest visible text block if no
    heading is found.
    """
    # 1. Heading-text approach: find the H2/H3 that says "About the job"
    #    and collect all following sibling content until the next heading.
    heading = None
    for tag in soup.find_all(["h1", "h2", "h3"]):
        if tag.get_text(strip=True).lower().startswith("about the job"):
            heading = tag
            break
    if heading is not None:
        # Walk forward through siblings -- collect text until the next
        # heading at the same level or shallower.
        body_parts: List[str] = []
        for sib in heading.find_all_next():
            # Stop when we hit the next major heading -- that marks the
            # end of "About the job".
            if sib.name in {"h1", "h2", "h3"} and sib is not heading:
                break
            # Skip nested tags whose text is already captured by their
            # parent paragraph -- collecting only block-level text keeps
            # us from triple-counting words.
            if sib.name in {"p", "li", "div", "br"}:
                text = sib.get_text(separator=" ", strip=True)
                if text:
                    body_parts.append(text)
        if body_parts:
            joined = "\n".join(_dedupe_keep_order(body_parts))
            return joined.strip() or None

    # 2. Class-name fallbacks. These cover the layouts we've seen most
    #    often. Pick the longest one since LinkedIn sometimes renders
    #    multiple wrappers.
    selectors = (
        "div.jobs-description__container",
        "div.jobs-box__html-content",
        "section.show-more-less-html",
        "section.show-more-less-html__markup",
        "div.show-more-less-html__markup",
        "div.description__text",
    )
    candidates: List[str] = []
    for sel in selectors:
        for node in soup.select(sel):
            text = node.get_text(separator="\n", strip=True)
            if text:
                candidates.append(text)
    if candidates:
        return max(candidates, key=len).strip() or None

    return None


def _dedupe_keep_order(items: List[str]) -> List[str]:
    """De-duplicate adjacent identical items, preserving order."""
    out: List[str] = []
    last = None
    for x in items:
        if x != last:
            out.append(x)
            last = x
    return out


def _extract_people_contacts(
    soup: BeautifulSoup,
) -> List[Dict[str, str]]:
    """Return ``[{'name': ..., 'profile_url': ...}, ...]`` from the
    "People you can reach out to" / "Meet the team" section.

    LinkedIn's job page renders the full list of contacts in the
    initial server response (the in-page "Show all" button is purely
    cosmetic -- it just toggles ``display:none`` on already-loaded
    DOM nodes). So a static authenticated fetch sees every name; we
    don't need a real browser to "click" anything.

    Returns an empty list when:
      * the section isn't on the page at all (most public roles),
      * the user is unauthenticated,
      * LinkedIn has changed the markup so much we can't find it.
    """
    # The heading text varies a bit ("People you can reach out to",
    # "Meet the team", "Connect with the team"). Match any of them
    # case-insensitively.
    heading_terms = (
        "people you can reach out to",
        "meet the team",
        "connect with the team",
    )

    container = None
    for tag in soup.find_all(["h2", "h3", "h4", "section", "div"]):
        txt = tag.get_text(separator=" ", strip=True).lower()
        if not txt:
            continue
        for term in heading_terms:
            if txt.startswith(term):
                # Climb to the nearest section/div that contains this
                # heading -- that's the container we want to scan.
                container = tag.find_parent(["section", "div"]) or tag
                break
        if container is not None:
            break
    if container is None:
        return []

    contacts: List[Dict[str, str]] = []
    seen_urls: set[str] = set()

    # Each person is rendered as an anchor pointing to /in/<slug>.
    # The accessible name is in the anchor text or in an aria-label.
    for a in container.find_all("a", href=True):
        href = a["href"]
        if "/in/" not in href:
            continue
        # Normalize to absolute and strip query strings/anchors so the
        # same person doesn't show up twice with different referrers.
        full = urljoin("https://www.linkedin.com/", href)
        clean = full.split("?", 1)[0].split("#", 1)[0]
        if clean in seen_urls:
            continue
        # Prefer aria-label or alt text, fall back to visible text.
        name = (
            (a.get("aria-label") or "").strip()
            or (a.get("title") or "").strip()
            or a.get_text(separator=" ", strip=True)
        )
        # Filter out generic anchors like "View profile"
        if not name or name.lower() in {
            "view profile", "see profile", "show all", "see more",
        }:
            continue
        contacts.append({"name": name, "profile_url": clean})
        seen_urls.add(clean)

    return contacts


def fetch_linkedin_job_details(
    url: str,
    li_at_cookie: Optional[str] = None,
    max_chars: int = 12000,
) -> Optional[Dict[str, Any]]:
    """Fetch a LinkedIn job page and extract structured fields.

    Returns ``None`` if the URL is not a LinkedIn job page or the fetch
    fails. Otherwise returns a dict::

        {
            "about_the_job": Optional[str],   # body text under heading
            "people_contacts": List[{"name", "profile_url"}],
        }

    When ``li_at_cookie`` is empty, this still attempts the fetch
    (LinkedIn serves a guest preview that contains the basic posting
    body), but the people-contacts list is almost always empty
    because that widget is logged-in-only.
    """
    if not is_linkedin_job_url(url):
        return None
    try:
        session = _linkedin_session(li_at_cookie or "")
        # Wire-log the request explicitly so the user can see the
        # cookie is being used (and confirm it's redacted).
        logger.wire_log(
            "LINKEDIN REQUEST",
            method="GET",
            url=url,
            authenticated=bool(li_at_cookie),
        )
        r = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        body = r.text or ""
        truncated = body[:4000]
        if len(body) > len(truncated):
            truncated += f"\n... [truncated {len(body) - len(truncated)} more chars]"
        logger.wire_log(
            "LINKEDIN RESPONSE",
            url=r.url,
            status=r.status_code,
            bytes=len(body),
            body=truncated,
        )
        if r.status_code != 200:
            return None
    except Exception as exc:
        logger.wire_log("LINKEDIN ERROR", url=url, error=str(exc))
        return None

    soup = BeautifulSoup(body, "html.parser")
    # LinkedIn-style anti-bot interstitial: detect by its body text
    # so we can produce a clearer wire-log entry instead of silently
    # parsing an empty doc.
    page_title = (soup.title.string or "").strip().lower() if soup.title else ""
    if "authwall" in r.url or "sign in" in page_title or "join now" in page_title:
        logger.wire_log(
            "LINKEDIN AUTHWALL",
            url=r.url,
            detail=(
                "LinkedIn served a sign-in wall instead of the job "
                "page. Check that the li_at cookie in Settings is "
                "current -- LinkedIn rotates session cookies "
                "regularly."
            ),
        )
        return None

    body_text = _extract_about_the_job(soup)
    if body_text and len(body_text) > max_chars:
        body_text = body_text[:max_chars]

    contacts = _extract_people_contacts(soup)

    return {
        "about_the_job": body_text,
        "people_contacts": contacts,
    }
