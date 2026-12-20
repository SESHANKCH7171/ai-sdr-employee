"""API quota tracker, SearchWaterfallClient, Apollo client, and Mesh cost circuit breaker."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlparse

import dns.resolver
import httpx

from .config import DAILY_QUOTA_CAPS, MODEL_PRICING_PER_1M, get_settings
from .database import get_all_daily_usage, get_daily_usage, increment_api_usage

BLOCKED_SEARCH_DOMAINS = {
    "youtube.com",
    "youtu.be",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "pinterest.com",
    "twitter.com",
    "x.com",
}


class MissionBudgetExceeded(RuntimeError):
    """Raised cleanly when a mission reaches MAX_MISSION_COST_USD."""


def estimate_mesh_cost(
    model: str,
    prompt_chars: int,
    completion_chars: int,
    usage: Any = None,
) -> float:
    """Estimate Mesh API call cost in USD using usage metadata or character fallback."""
    prompt_tokens = getattr(usage, "prompt_tokens", None) if usage is not None else None
    completion_tokens = getattr(usage, "completion_tokens", None) if usage is not None else None

    if not prompt_tokens:
        prompt_tokens = max(1, prompt_chars // 4)
    if not completion_tokens:
        completion_tokens = max(1, completion_chars // 4)

    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model, (0.20, 0.80))
    return (prompt_tokens / 1_000_000) * in_rate + (completion_tokens / 1_000_000) * out_rate


class MissionCostTracker:
    """Tracks cumulative USD spend across async tasks in a single mission."""

    def __init__(self, max_cost_usd: float) -> None:
        self.max_cost_usd = max_cost_usd
        self.total_cost_usd = 0.0
        self._lock = asyncio.Lock()

    async def check_budget(self) -> None:
        async with self._lock:
            if self.total_cost_usd >= self.max_cost_usd:
                raise MissionBudgetExceeded(
                    f"Mission cost ${self.total_cost_usd:.4f} reached cap ${self.max_cost_usd:.2f}"
                )

    async def record_cost(self, provider: str, cost_usd: float) -> float:
        async with self._lock:
            self.total_cost_usd += cost_usd
            increment_api_usage(provider, calls=1, cost_usd=cost_usd)
            return self.total_cost_usd


def can_use_provider(provider: str) -> tuple[bool, int, int]:
    """Return (allowed, used_today, daily_cap) from SQLite."""
    cap = DAILY_QUOTA_CAPS.get(provider, 100)
    used = get_daily_usage(provider)["calls_count"]
    return used < cap, used, cap


def get_quota_summary() -> dict[str, Any]:
    """Return daily quota usage and remaining budget across providers."""
    usage = get_all_daily_usage()
    providers: dict[str, dict[str, Any]] = {}
    for provider, cap in DAILY_QUOTA_CAPS.items():
        used = usage.get(provider, {}).get("calls_count", 0)
        providers[provider] = {
            "used": used,
            "cap": cap,
            "remaining": max(0, cap - used),
        }
    mesh_today_usd = sum(
        info.get("estimated_cost_usd", 0.0)
        for name, info in usage.items()
        if name.startswith("mesh_")
    )
    return {
        "providers": providers,
        "mesh_today_usd": round(mesh_today_usd, 6),
    }


def _is_blocked_domain(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower().removeprefix("www.")
        return any(host == d or host.endswith(f".{d}") for d in BLOCKED_SEARCH_DOMAINS)
    except Exception:
        return False


class SearchWaterfallClient:
    """Enforces daily SQLite caps and shifts Tavily -> Serper -> SerpAPI -> Direct Scrape."""

    async def search(self, query: str, max_results: int = 4) -> tuple[list[dict[str, str]], str]:
        settings = get_settings()

        async with httpx.AsyncClient(timeout=15.0) as client:
            # 1. Tavily (max 30/day)
            allowed_tavily, _, _ = can_use_provider("tavily")
            if settings.tavily_api_key and allowed_tavily:
                try:
                    resp = await client.post(
                        "https://api.tavily.com/search",
                        json={
                            "api_key": settings.tavily_api_key,
                            "query": query,
                            "search_depth": "basic",
                            "max_results": max_results,
                        },
                    )
                    if resp.status_code == 200:
                        increment_api_usage("tavily", calls=1, cost_usd=0.0)
                        items = [
                            {
                                "title": r.get("title", ""),
                                "url": r.get("url", ""),
                                "snippet": (r.get("content") or "")[:600],
                            }
                            for r in resp.json().get("results", [])
                            if r.get("url") and not _is_blocked_domain(r["url"])
                        ]
                        if items:
                            return items, "tavily"
                except Exception:
                    pass

            # 2. Serper (max 75/day)
            allowed_serper, _, _ = can_use_provider("serper")
            if settings.serper_api_key and allowed_serper:
                try:
                    resp = await client.post(
                        "https://google.serper.dev/search",
                        headers={
                            "X-API-KEY": settings.serper_api_key,
                            "Content-Type": "application/json",
                        },
                        json={"q": query, "num": max_results},
                    )
                    if resp.status_code == 200:
                        increment_api_usage("serper", calls=1, cost_usd=0.0)
                        items = [
                            {
                                "title": r.get("title", ""),
                                "url": r.get("link", ""),
                                "snippet": (r.get("snippet") or "")[:600],
                            }
                            for r in resp.json().get("organic", [])
                            if r.get("link") and not _is_blocked_domain(r["link"])
                        ]
                        if items:
                            return items, "serper"
                except Exception:
                    pass

            # 3. SerpAPI (max 3/day)
            allowed_serpapi, _, _ = can_use_provider("serpapi")
            if settings.serpapi_api_key and allowed_serpapi:
                try:
                    resp = await client.get(
                        "https://serpapi.com/search.json",
                        params={
                            "q": query,
                            "api_key": settings.serpapi_api_key,
                            "num": max_results,
                        },
                    )
                    if resp.status_code == 200:
                        increment_api_usage("serpapi", calls=1, cost_usd=0.0)
                        items = [
                            {
                                "title": r.get("title", ""),
                                "url": r.get("link", ""),
                                "snippet": (r.get("snippet") or "")[:600],
                            }
                            for r in resp.json().get("organic_results", [])
                            if r.get("link") and not _is_blocked_domain(r["link"])
                        ]
                        if items:
                            return items, "serpapi"
                except Exception:
                    pass

        return [], "direct_scrape_only"


async def verify_email_mx(email: str) -> str:
    """Verify domain MX records asynchronously at $0 cost."""
    if not email or "@" not in email:
        return "undeliverable"
    domain = email.split("@", 1)[1].strip().lower()
    if not domain:
        return "undeliverable"

    def _resolve() -> str:
        try:
            answers = dns.resolver.resolve(domain, "MX", lifetime=5.0)
            return "deliverable" if len(answers) > 0 else "undeliverable"
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return "undeliverable"
        except Exception:
            return "catch_all"

    return await asyncio.to_thread(_resolve)


async def apollo_search_decision_maker(
    domain: str,
    titles: list[str] | None = None,
) -> dict[str, str] | None:
    """Best-effort 0-credit Apollo people search; returns None cleanly if plan-restricted (403/402)."""
    settings = get_settings()
    if not settings.apollo_api_key or not domain:
        return None

    target_titles = titles or ["Founder", "Co-Founder", "CEO", "VP Sales", "Head of Growth"]
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://api.apollo.io/v1/mixed_people/search",
                headers={
                    "Content-Type": "application/json",
                    "Cache-Control": "no-cache",
                    "X-Api-Key": settings.apollo_api_key,
                },
                json={
                    "q_organization_domains": domain,
                    "person_titles": target_titles,
                    "page": 1,
                    "per_page": 3,
                },
            )
            if resp.status_code != 200:
                return None
            people = resp.json().get("people") or []
            for p in people:
                first = (p.get("first_name") or "").strip()
                last = (p.get("last_name") or "").strip()
                # Skip obfuscated names like "J***"
                if first and last and "*" not in last:
                    return {
                        "first_name": first,
                        "last_name": last,
                        "full_name": f"{first} {last}".strip(),
                        "title": (p.get("title") or "").strip(),
                        "linkedin_url": (p.get("linkedin_url") or "").strip(),
                    }
    except Exception:
        return None
    return None


async def apollo_match_email(
    full_name: str,
    domain: str = "",
    company_name: str = "",
    linkedin_url: str = "",
) -> dict[str, Any]:
    """Call Apollo /v1/people/match strictly within the 10/day SQLite cap."""
    settings = get_settings()
    if not settings.apollo_api_key:
        return {"email": "", "status": "unavailable", "error": "APOLLO_API_KEY is not configured"}

    allowed, used, cap = can_use_provider("apollo_match")
    if not allowed:
        return {
            "email": "",
            "status": "quota_exceeded",
            "error": f"Daily Apollo cap reached ({used}/{cap}). Try again tomorrow UTC.",
        }

    increment_api_usage("apollo_match", calls=1, cost_usd=0.0)
    payload: dict[str, Any] = {"name": full_name}
    if domain:
        payload["domain"] = domain
    if company_name:
        payload["organization_name"] = company_name
    if linkedin_url:
        payload["linkedin_url"] = linkedin_url

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://api.apollo.io/v1/people/match",
                headers={
                    "Content-Type": "application/json",
                    "Cache-Control": "no-cache",
                    "X-Api-Key": settings.apollo_api_key,
                },
                json=payload,
            )
            if resp.status_code != 200:
                return {
                    "email": "",
                    "status": "error",
                    "error": f"Apollo HTTP {resp.status_code}: {resp.text[:200]}",
                }
            person = resp.json().get("person") or {}
            email = (person.get("email") or "").strip().lower()
            if not email:
                return {"email": "", "status": "not_found", "error": "No email returned by Apollo"}
            mx_status = await verify_email_mx(email)
            return {
                "email": email,
                "status": mx_status,
                "contact_name": (person.get("name") or full_name).strip(),
                "error": "",
            }
    except Exception as exc:
        return {"email": "", "status": "error", "error": str(exc)}


async def getprospect_find_email(
    full_name: str,
    domain: str = "",
    company_name: str = "",
) -> dict[str, Any]:
    """Fallback to GetProspect API v2 (/v2/email/find) within daily SQLite cap."""
    settings = get_settings()
    if not settings.getprospect_api_key:
        return {"email": "", "status": "unavailable", "error": "GETPROSPECT_API_KEY is not configured"}

    parts = full_name.strip().split()
    if len(parts) < 2:
        return {"email": "", "status": "error", "error": "First and last name required for GetProspect"}

    allowed, used, cap = can_use_provider("getprospect")
    if not allowed:
        return {
            "email": "",
            "status": "quota_exceeded",
            "error": f"Daily GetProspect cap reached ({used}/{cap}).",
        }

    increment_api_usage("getprospect", calls=1, cost_usd=0.0)
    data_obj: dict[str, str] = {
        "first_name": parts[0],
        "last_name": " ".join(parts[1:]),
    }
    if domain:
        data_obj["domain"] = domain
    elif company_name:
        data_obj["company"] = company_name

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://api.getprospect.com/v2/email/find",
                headers={
                    "Content-Type": "application/json",
                    "x-api-key": settings.getprospect_api_key,
                },
                json={"data": data_obj},
            )
            if resp.status_code != 200:
                return {
                    "email": "",
                    "status": "error",
                    "error": f"GetProspect HTTP {resp.status_code}: {resp.text[:200]}",
                }
            body = resp.json()
            item = body.get("data") or body
            email = (item.get("email") or "").strip().lower()
            if not email:
                return {"email": "", "status": "not_found", "error": "No email returned by GetProspect"}
            mx_status = await verify_email_mx(email)
            return {
                "email": email,
                "status": mx_status,
                "contact_name": full_name,
                "error": "",
            }
    except Exception as exc:
        return {"email": "", "status": "error", "error": str(exc)}
