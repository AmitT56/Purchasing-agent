import os
import re
import time
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from tavily import TavilyClient


def _to_number(qty: Any) -> float:
    try:
        if qty is None:
            return 0.0
        return float(str(qty).strip())
    except Exception:
        return 0.0


def _extract_price_ils(text: str, item_name: str) -> tuple[float, float, str] | tuple[None, None, None]:
    """
    Best-effort extraction of ILS price from Tavily snippet text.

    Returns:
      (price, confidence_0_1, evidence_substring) or (None, None, None)

    Confidence is heuristic:
    - Currency symbol proximity and presence of "מחיר"/item name near the match.
    """
    if not text:
        return (None, None, None)

    t = " ".join(text.split())  # normalize whitespace
    price_candidates: list[tuple[float, float, str, int]] = []  # (price, conf, evidence, score_pos)

    # Capture either: ₪ <number> or <number> ₪
    patterns = [
        # ₪ 12.34 / ₪12.34 / ₪ 1,299.00 etc
        (r"(₪|ILS|NIS)\s*([0-9]{1,3}(?:[.,][0-9]{1,2})?|\d+(?:[.,]\d{1,2})?)", 0.9),
        # 12.34 ₪ / 1299 ₪ / 12,34 ₪
        (r"([0-9]{1,3}(?:[.,][0-9]{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(₪|ILS|NIS)", 0.8),
    ]

    def normalize_number(raw: str) -> float | None:
        raw = raw.strip()

        # Case 1: both ',' and '.' exist -> ',' thousands + '.' decimal.
        if "," in raw and "." in raw:
            raw = raw.replace(",", "")
        else:
            # Case 2: only ',' exists -> decide thousands vs decimal.
            if "," in raw and "." not in raw:
                # Thousands style: 1,234 or 12,345,678
                if re.match(r"^\d{1,3}(?:,\d{3})+$", raw):
                    raw = raw.replace(",", "")
                else:
                    # Decimal style: 12,34
                    raw = raw.replace(",", ".")
            # Case 3: only '.' exists -> decide thousands vs decimal.
            elif "." in raw and "," not in raw:
                if re.match(r"^\d{1,3}(?:\.\d{3})+$", raw):
                    raw = raw.replace(".", "")
                # else: decimal style already OK for float()

        try:
            return float(raw)
        except Exception:
            return None

    item_name_norm = (item_name or "").strip().lower()
    has_item_name = bool(item_name_norm) and item_name_norm in t.lower()
    has_price_keyword = "מחיר" in t.lower()

    # Heuristic guardrail: phones/electronics are almost never single-digit ILS prices.
    phone_keywords = (
        "iphone",
        "samsung",
        "galaxy",
        "xiaomi",
        "huawei",
        "oppo",
        "realme",
        "motorola",
        "nokia",
        "טלפון",
        "סמארטפון",
        "אייפון",
        "גלקסי",
        "שיאומי",
        "הואווי",
    )
    is_phone_query = any(k in item_name_norm for k in phone_keywords)
    min_price_floor = 300.0 if is_phone_query else float(os.getenv("TAVILY_MIN_PRICE_ILS", "0"))

    for pat, base_conf in patterns:
        for m in re.finditer(pat, t, flags=re.IGNORECASE):
            # Grab number group regardless of which side it is.
            raw_number = m.group(2) if len(m.groups()) >= 2 else None
            if raw_number is None:
                # pattern2 number is group1
                raw_number = m.group(1)

            price_val = normalize_number(raw_number)
            if price_val is None:
                continue

            # Use proximity heuristics: are price keywords or item name near the match?
            start = max(0, m.start() - 30)
            end = min(len(t), m.end() + 30)
            window = t[start:end].lower()
            conf = base_conf
            if "מחיר" in window:
                conf += 0.08
            if has_item_name:
                conf += 0.05
            if "₪" in window:
                conf += 0.05

            # Drop clearly-unreasonable prices for the category.
            if price_val < min_price_floor:
                continue

            if is_phone_query and price_val < 1000:
                # For typical phone pricing, numbers below 1000 are usually not the main price
                # unless they include thousands separators (rare).
                if ("," not in raw_number) and ("." not in raw_number):
                    continue

            conf = max(0.0, min(1.0, conf))
            evidence = t[m.start() : m.end()]
            price_candidates.append((price_val, conf, evidence, m.start()))

    # Fallback: strict currency adjacency can fail due to markup (e.g. ~~2,999~~),
    # so if we didn't find anything, score price-like numbers by local proximity.
    if not price_candidates:
        num_re = r"\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
        for m in re.finditer(num_re, t):
            raw_number = m.group(0)
            price_val = normalize_number(raw_number)
            if price_val is None:
                continue
            if price_val < min_price_floor:
                continue

            # Avoid mixing storage specs like "256GB" with prices for phone queries.
            if is_phone_query:
                lookahead = t[m.end() : m.end() + 5].lower()
                if "gb" in lookahead:
                    continue

            start = max(0, m.start() - 40)
            end = min(len(t), m.end() + 40)
            window = t[start:end].lower()

            conf = 0.2
            if "₪" in window:
                conf += 0.45
            if "מחיר" in window:
                conf += 0.25
            if item_name_norm and item_name_norm in window:
                conf += 0.15

            # Slight preference for thousands-separated numbers.
            if "," in raw_number or "." in raw_number:
                conf += 0.05

            conf = max(0.0, min(1.0, conf))
            evidence = t[m.start() : m.end()]
            price_candidates.append((price_val, conf, evidence, m.start()))

    if not price_candidates:
        return (None, None, None)

    # Prefer higher confidence, then earlier occurrence.
    price_candidates.sort(key=lambda x: (-x[1], x[3]))
    best_price, best_conf, best_evidence, _ = price_candidates[0]
    return (best_price, best_conf, best_evidence)


def _extract_availability(text: str) -> bool | None:
    if not text:
        return None

    t = text.lower()

    # Strong negative signals first.
    if any(k in t for k in ("אזל", "נגמר", "out of stock", "sold out", "לא במלאי", "אין במלאי")):
        return False
    if any(k in t for k in ("במלאי", "זמין", "in stock", "available", "יש במלאי")):
        return True

    return None


def _extract_lead_time_days(text: str) -> int | None:
    if not text:
        return None
    m = re.search(r"(\d{1,3})\s*(?:יום|ימים)", text, flags=re.IGNORECASE)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    m = re.search(r"in\s+(\d{1,3})\s+days", text, flags=re.IGNORECASE)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None


class StorePriceAgent:
    """
    Pricing agent based on Tavily web search.

    IMPORTANT: Tavily provides search snippets (not full scraped product pages),
    so price/availability are best-effort and may be approximate.
    """

    def __init__(self) -> None:
        load_dotenv()
        self.api_key = os.getenv("TAVILY_API_KEY")
        if not self.api_key:
            raise ValueError("TAVILY_API_KEY לא נמצא. ודא שיש קובץ .env עם TAVILY_API_KEY.")

        self.client = TavilyClient(api_key=self.api_key)
        self.max_results_per_item = int(os.getenv("TAVILY_MAX_RESULTS_PER_ITEM", "8"))
        self.search_depth = os.getenv("TAVILY_SEARCH_DEPTH", "basic")
        self.country = os.getenv("TAVILY_COUNTRY", "Israel")
        self.min_price_confidence = float(os.getenv("TAVILY_MIN_PRICE_CONFIDENCE", "0.65"))
        self.fx_cache_ttl_sec = int(os.getenv("FX_CACHE_TTL_SEC", "3600"))


_FX_CACHE: dict[str, Any] = {"ts": 0.0, "rates_ils_per": {}}


def _normalize_decimal(raw: str) -> str:
    # Remove thousands separators and normalize decimal separator to '.'
    raw = raw.strip()
    if "," in raw and "." in raw:
        raw = raw.replace(",", "")
    elif "," in raw and "." not in raw:
        # Decide thousands vs decimal
        if re.match(r"^\d{1,3}(?:,\d{3})+$", raw):
            raw = raw.replace(",", "")
        else:
            raw = raw.replace(",", ".")
    return raw


def _extract_fx_rate_ils_per(text: str, pair: str) -> float | None:
    """
    Extract ILS per unit for USD or EUR.
    pair: 'USD' or 'EUR'
    """
    if not text:
        return None
    t = text.lower()

    # 1 USD = 3.65 ILS  / 1 EUR = 4.00 ILS
    m = re.search(
        rf"1\s*{pair}\s*(?:equals|=|is)\s*([0-9][0-9.,]*)\s*(?:ils|₪|nis)",
        t,
        flags=re.IGNORECASE,
    )
    if m:
        try:
            return float(_normalize_decimal(m.group(1)))
        except Exception:
            return None

    # 3.65 ILS per USD
    m = re.search(
        rf"([0-9][0-9.,]*)\s*(?:ils|₪|nis)\s*(?:per|/)\s*{pair}",
        t,
        flags=re.IGNORECASE,
    )
    if m:
        try:
            return float(_normalize_decimal(m.group(1)))
        except Exception:
            return None

    return None

    def _candidate_store_name(self, url: str) -> str:
        try:
            netloc = urlparse(url).netloc.lower()
            if netloc.startswith("www."):
                netloc = netloc[4:]
            return netloc or url
        except Exception:
            return url

    def _get_fx_rates_ils_per(self) -> dict[str, float]:
        global _FX_CACHE
        now = time.time()
        if _FX_CACHE.get("rates_ils_per") and (now - float(_FX_CACHE.get("ts", 0.0))) < self.fx_cache_ttl_sec:
            return _FX_CACHE["rates_ils_per"]

        fx_rates: dict[str, float] = {}

        def search_and_parse(query: str, pair: str) -> float | None:
            try:
                res = self.client.search(
                    query=query,
                    search_depth=self.search_depth,
                    topic="finance",
                    max_results=3,
                    country=self.country,
                    include_answer=False,
                    include_raw_content="text",
                )
                results = res.get("results", []) or []
                combined = ""
                for r in results[:3]:
                    combined += " " + (r.get("content") or "") + " " + (r.get("raw_content") or "")
                return _extract_fx_rate_ils_per(combined, pair)
            except Exception:
                return None

        ils_per_usd = search_and_parse("1 USD to ILS exchange rate", "USD")
        ils_per_eur = search_and_parse("1 EUR to ILS exchange rate", "EUR")

        # Fallback: allow user to provide static rates via env.
        if ils_per_usd is None:
            ils_per_usd = float(os.getenv("FX_USD_ILS_FALLBACK", "3.60"))
        if ils_per_eur is None:
            ils_per_eur = float(os.getenv("FX_EUR_ILS_FALLBACK", "3.90"))

        fx_rates["USD"] = ils_per_usd
        fx_rates["EUR"] = ils_per_eur
        _FX_CACHE = {"ts": now, "rates_ils_per": fx_rates}
        return fx_rates

    @staticmethod
    def _currency_code_normalize(target_currency: str) -> str:
        c = (target_currency or "").strip().upper()
        if c in ("ILS", "₪", "NIS"):
            return "ILS"
        if c in ("USD", "$"):
            return "USD"
        if c in ("EUR", "€"):
            return "EUR"
        return "ILS"

    def get_store_prices(self, items: list[dict[str, Any]], target_currency: str = "ILS") -> dict[str, Any]:
        requested = items or []
        if not requested:
            return {"stores": []}

        # Aggregate per store domain.
        # store_map[store] = {..., 'items_by_requested_index': {...}}
        store_map: dict[str, dict[str, Any]] = {}

        for idx, it in enumerate(requested):
            name = str(it.get("name", "")).strip()
            qty = _to_number(it.get("quantity", "0"))
            unit = str(it.get("unit", "")).strip()

            # Hebrew query tends to return Hebrew retail pages.
            # Include ₪ to improve likelihood of price extraction.
            query = f"\"{name}\" מחיר ₪ קנייה"
            if unit:
                query += f" {unit}"

            search_res = self.client.search(
                query=query,
                search_depth=self.search_depth,
                topic="general",
                max_results=self.max_results_per_item,
                country=self.country,
                include_answer=False,
                include_raw_content="text",
            )

            results = search_res.get("results", []) or []

            for r in results:
                url = r.get("url", "") or ""
                store = self._candidate_store_name(url)
                if not store:
                    continue

                combined_text = " ".join(
                    [
                        r.get("title", "") or "",
                        r.get("content", "") or "",
                        r.get("raw_content", "") or "",
                    ]
                ).strip()

                price, conf, evidence = _extract_price_ils(combined_text, name)
                available_flag = _extract_availability(combined_text)
                lead_time = _extract_lead_time_days(combined_text)

                if store not in store_map:
                    store_map[store] = {
                        "store": store,
                        "currency": "ILS",
                        "available": True,  # will be AND-ed with any negative signals
                        "lead_time_days": None,
                        "items": [],
                        "_total_price_by_idx": {},  # internal totals for each requested item idx
                        "url": url if url.startswith("http") else "",
                        "_best_score": r.get("score", 0) or 0,
                        "_items_by_idx": {},  # internal aggregation
                        "_availability_seen": False,
                    }

                else:
                    # Keep the most relevant URL for the store (best Tavily score wins).
                    try:
                        score = r.get("score", 0) or 0
                        if score > (store_map[store].get("_best_score", 0) or 0):
                            store_map[store]["_best_score"] = score
                            store_map[store]["url"] = url if url.startswith("http") else store_map[store].get("url", "")
                    except Exception:
                        pass

                # Update availability best-effort.
                if available_flag is False:
                    store_map[store]["available"] = False
                    store_map[store]["lead_time_days"] = None
                elif available_flag is True:
                    store_map[store]["_availability_seen"] = True
                    if store_map[store]["lead_time_days"] is None and lead_time is not None:
                        store_map[store]["lead_time_days"] = lead_time

                if price is None:
                    # Can't compute a numeric total for this item from this snippet.
                    continue

                # Choose the best price snippet per store+item idx.
                unit_price = round(price, 2)
                line_total = round(unit_price * qty, 2)

                existing = store_map[store]["_items_by_idx"].get(idx)
                existing_conf = float(existing.get("price_confidence", 0.0)) if isinstance(existing, dict) else 0.0
                if conf is not None and conf >= max(self.min_price_confidence, existing_conf):
                    store_map[store]["_items_by_idx"][idx] = {
                        "name": name,
                        "quantity": str(it.get("quantity", "")),
                        "unit": unit,
                        "unit_price": unit_price,
                        "line_total": line_total,
                        "price_confidence": conf,
                        "price_evidence": evidence,
                    }
                    store_map[store]["_total_price_by_idx"][idx] = line_total

        # Convert internal map to final list (ILS).
        stores_out: list[dict[str, Any]] = []
        for store, data in store_map.items():
            # Build items list in request order (only those we have prices for).
            items_list: list[dict[str, Any]] = []
            for i in range(len(requested)):
                if i in data["_items_by_idx"]:
                    items_list.append(data["_items_by_idx"][i])

            # Skip stores that didn't yield any numeric pricing.
            if not items_list:
                continue

            available = bool(data.get("available", False))
            total_price = sum(float(v) for v in (data.get("_total_price_by_idx") or {}).values())
            stores_out.append(
                {
                    "store": data["store"],
                    "currency": data["currency"],
                    "available": available,
                    "lead_time_days": data["lead_time_days"] if available else None,
                    "total_price": round(total_price, 2),
                    "items": items_list,
                    "url": data.get("url", ""),
                }
            )

        # Convert/sort in the requested currency.
        target_currency_code = self._currency_code_normalize(target_currency)
        if target_currency_code != "ILS":
            fx_rates = self._get_fx_rates_ils_per()
            if target_currency_code == "USD":
                ils_per_unit = fx_rates.get("USD", 3.6)
            else:
                ils_per_unit = fx_rates.get("EUR", 3.9)

            for s in stores_out:
                for it in s.get("items", []) or []:
                    # ILS -> target by division.
                    it["unit_price"] = round(float(it.get("unit_price", 0.0)) / ils_per_unit, 2)
                    it["line_total"] = round(float(it.get("line_total", 0.0)) / ils_per_unit, 2)
                s["total_price"] = round(float(s.get("total_price", 0.0)) / ils_per_unit, 2)
                s["currency"] = target_currency_code

        # Sort: prefer available, then cheaper (converted).
        stores_out.sort(key=lambda s: (not s["available"], s["total_price"]))
        return {"stores": stores_out}


# ---- Runtime fix (method attachment) ----
# The file historically accumulated indentation issues during iterative edits, which
# can leave StorePriceAgent without a public `get_store_prices` method.
# This block ensures `StorePriceAgent.get_store_prices` exists and works.


def _store_priceagent_currency_code(target_currency: str) -> str:
    c = (target_currency or "").strip().upper()
    if c in ("ILS", "₪", "NIS"):
        return "ILS"
    if c in ("USD", "$"):
        return "USD"
    if c in ("EUR", "€"):
        return "EUR"
    return "ILS"


def _store_candidate_store_name(url: str) -> str:
    try:
        netloc = urlparse(url).netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        return netloc or url
    except Exception:
        return url


def _store_get_fx_rates_ils_per(self) -> dict[str, float]:
    global _FX_CACHE
    now = time.time()
    if _FX_CACHE.get("rates_ils_per") and (now - float(_FX_CACHE.get("ts", 0.0))) < getattr(self, "fx_cache_ttl_sec", 3600):
        return _FX_CACHE["rates_ils_per"]

    fx_rates: dict[str, float] = {}

    def search_and_parse(query: str, pair: str) -> float | None:
        try:
            res = self.client.search(
                query=query,
                search_depth=getattr(self, "search_depth", "basic"),
                topic="finance",
                max_results=3,
                country=getattr(self, "country", "Israel"),
                include_answer=False,
                include_raw_content="text",
            )
            results = res.get("results", []) or []
            combined = ""
            for r in results[:3]:
                combined += " " + (r.get("content") or "") + " " + (r.get("raw_content") or "")
            return _extract_fx_rate_ils_per(combined, pair)
        except Exception:
            return None

    ils_per_usd = search_and_parse("1 USD to ILS exchange rate", "USD")
    ils_per_eur = search_and_parse("1 EUR to ILS exchange rate", "EUR")

    if ils_per_usd is None:
        ils_per_usd = float(os.getenv("FX_USD_ILS_FALLBACK", "3.60"))
    if ils_per_eur is None:
        ils_per_eur = float(os.getenv("FX_EUR_ILS_FALLBACK", "3.90"))

    fx_rates["USD"] = ils_per_usd
    fx_rates["EUR"] = ils_per_eur
    _FX_CACHE = {"ts": now, "rates_ils_per": fx_rates}
    return fx_rates


def _store_get_store_prices(self, items: list[dict[str, Any]], target_currency: str = "ILS") -> dict[str, Any]:
    requested = items or []
    if not requested:
        return {"stores": []}

    store_map: dict[str, dict[str, Any]] = {}

    for idx, it in enumerate(requested):
        name = str(it.get("name", "")).strip()
        qty = _to_number(it.get("quantity", "0"))
        unit = str(it.get("unit", "")).strip()

        query = f"\"{name}\" מחיר ₪ קנייה"
        if unit:
            query += f" {unit}"

        search_res = self.client.search(
            query=query,
            search_depth=getattr(self, "search_depth", "basic"),
            topic="general",
            max_results=getattr(self, "max_results_per_item", 8),
            country=getattr(self, "country", "Israel"),
            include_answer=False,
            include_raw_content="text",
        )
        results = search_res.get("results", []) or []

        for r in results:
            url = r.get("url", "") or ""
            store = _store_candidate_store_name(url)
            if not store:
                continue

            combined_text = " ".join(
                [
                    r.get("title", "") or "",
                    r.get("content", "") or "",
                    r.get("raw_content", "") or "",
                ]
            ).strip()

            price, conf, evidence = _extract_price_ils(combined_text, name)
            available_flag = _extract_availability(combined_text)
            lead_time = _extract_lead_time_days(combined_text)

            if store not in store_map:
                store_map[store] = {
                    "store": store,
                    "currency": "ILS",
                    "available": True,
                    "lead_time_days": None,
                    "items": [],
                    "url": url if url.startswith("http") else "",
                    "_best_score": r.get("score", 0) or 0,
                    "_items_by_idx": {},
                    "_availability_seen": False,
                    "_total_price_by_idx": {},
                }
            else:
                try:
                    score = r.get("score", 0) or 0
                    if score > (store_map[store].get("_best_score", 0) or 0):
                        store_map[store]["_best_score"] = score
                        store_map[store]["url"] = url if url.startswith("http") else store_map[store].get("url", "")
                except Exception:
                    pass

            if available_flag is False:
                store_map[store]["available"] = False
                store_map[store]["lead_time_days"] = None
            elif available_flag is True:
                store_map[store]["_availability_seen"] = True
                if store_map[store]["lead_time_days"] is None and lead_time is not None:
                    store_map[store]["lead_time_days"] = lead_time

            if price is None:
                continue

            unit_price = round(price, 2)
            line_total = round(unit_price * qty, 2)

            existing = store_map[store]["_items_by_idx"].get(idx)
            existing_conf = float(existing.get("price_confidence", 0.0)) if isinstance(existing, dict) else 0.0
            min_conf = float(getattr(self, "min_price_confidence", 0.65))

            if conf is not None and conf >= max(min_conf, existing_conf):
                store_map[store]["_items_by_idx"][idx] = {
                    "name": name,
                    "quantity": str(it.get("quantity", "")),
                    "unit": unit,
                    "unit_price": unit_price,
                    "line_total": line_total,
                    "price_confidence": conf,
                    "price_evidence": evidence,
                }
                store_map[store]["_total_price_by_idx"][idx] = line_total

    stores_out: list[dict[str, Any]] = []
    for _, data in store_map.items():
        items_list: list[dict[str, Any]] = []
        for i in range(len(requested)):
            if i in data["_items_by_idx"]:
                items_list.append(data["_items_by_idx"][i])

        if not items_list:
            continue

        available = bool(data.get("available", False))
        total_price_ils = sum(float(v) for v in (data.get("_total_price_by_idx") or {}).values())
        stores_out.append(
            {
                "store": data["store"],
                "currency": data["currency"],
                "available": available,
                "lead_time_days": data["lead_time_days"] if available else None,
                "total_price": round(total_price_ils, 2),
                "items": items_list,
                "url": data.get("url", ""),
            }
        )

    target_code = _store_priceagent_currency_code(target_currency)
    if target_code != "ILS":
        fx_rates = _store_get_fx_rates_ils_per(self)
        if target_code == "USD":
            ils_per_unit = fx_rates.get("USD", 3.6)
        else:
            ils_per_unit = fx_rates.get("EUR", 3.9)

        for s in stores_out:
            for it in s.get("items", []) or []:
                it["unit_price"] = round(float(it.get("unit_price", 0.0)) / ils_per_unit, 2)
                it["line_total"] = round(float(it.get("line_total", 0.0)) / ils_per_unit, 2)
            s["total_price"] = round(float(s.get("total_price", 0.0)) / ils_per_unit, 2)
            s["currency"] = target_code

    # ---- Price sanity filter (remove obvious outliers) ----
    # We may end up with a few wrong snippet matches (especially for electronics/phones).
    # Filter out offers that are too high/too low compared to the median.
    if os.getenv("PRICE_FILTER_ENABLED", "true").strip().lower() == "true":
        try:
            totals = [float(s.get("total_price", 0.0)) for s in stores_out if isinstance(s.get("total_price"), (int, float)) and s.get("total_price", 0.0) > 0]
            if len(totals) >= 3:
                totals_sorted = sorted(totals)
                median = totals_sorted[len(totals_sorted) // 2]
                if median > 0:
                    item_names = " ".join(str(it.get("name", "")) for it in requested).lower()
                    phone_keywords = ("iphone", "samsung", "galaxy", "xiaomi", "huawei", "oppo", "realme", "motorola", "nokia", "טלפון", "סמארטפון", "אייפון")
                    is_phone_query = any(k in item_names for k in phone_keywords)

                    low_factor = float(os.getenv("PHONE_PRICE_LOW_FACTOR", "0.5" if is_phone_query else "0.4"))
                    high_factor = float(os.getenv("PHONE_PRICE_HIGH_FACTOR", "2.0" if is_phone_query else "3.0"))

                    low = median * low_factor
                    high = median * high_factor
                    filtered = [s for s in stores_out if float(s.get("total_price", 0.0)) >= low and float(s.get("total_price", 0.0)) <= high]

                    # If filtering removes everything, keep original list.
                    if filtered:
                        stores_out = filtered
        except Exception:
            pass

    # Sort strictly by price (cheapest first), as requested.
    stores_out.sort(key=lambda s: s["total_price"])
    return {"stores": stores_out}


# Attach correct method implementation.
StorePriceAgent.get_store_prices = _store_get_store_prices  # type: ignore[attr-defined]

