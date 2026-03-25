import json
import re
import time
from typing import Any

from google import genai
from dotenv import load_dotenv
import os


def _parse_json_block(text: str) -> Any:
    t = (text or "").strip()
    # Try code fences first.
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", t, flags=re.IGNORECASE)
    if m:
        t = m.group(1).strip()
    return json.loads(t)


def _local_schema_check(request_items: list[dict[str, Any]], pricing: dict[str, Any]) -> list[str]:
    issues: list[str] = []

    if not isinstance(request_items, list) or not request_items:
        issues.append("No request items provided.")

    stores = (pricing or {}).get("stores")
    if not isinstance(stores, list) or not stores:
        issues.append("Pricing result missing 'stores' list.")
        return issues

    for i, s in enumerate(stores[:10]):
        if not isinstance(s, dict):
            issues.append(f"Store entry #{i} is not an object.")
            continue
        for field in ("store", "currency", "available", "total_price"):
            if field not in s:
                issues.append(f"Store entry #{i} missing field '{field}'.")

    return issues


class PricingTruthValidatorAgent:
    def __init__(self, api_key: str | None = None) -> None:
        load_dotenv()
        self.api_key = api_key or os.getenv("GOOGLE_API_KEY")
        if not self.api_key:
            raise ValueError("GOOGLE_API_KEY לא נמצא. ודא שיש קובץ .env עם GOOGLE_API_KEY.")

        self.client = genai.Client(api_key=self.api_key)
        self.model = os.getenv("GEMINI_MODEL_VALIDATION", os.getenv("GEMINI_MODEL", "models/gemini-flash-latest"))
        # To reduce free-tier quota usage, validation defaults to local checks only.
        # Set VALIDATOR_USE_LLM=true to enable the LLM-based verifier.
        self.use_llm = os.getenv("VALIDATOR_USE_LLM", "false").strip().lower() == "true"

    def _generate_with_retry(self, prompt: str) -> Any:
        max_retries = int(os.getenv("GENAI_MAX_RETRIES", "3"))
        base_delay = float(os.getenv("GENAI_RETRY_BASE_DELAY_SEC", "3"))

        for attempt in range(max_retries):
            try:
                return self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                )
            except Exception as e:
                msg = str(e)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    m = re.search(r"retryDelay[^0-9]*([0-9]+(?:\\.[0-9]+)?)s", msg)
                    retry_delay = float(m.group(1)) if m else base_delay
                    if attempt < max_retries - 1:
                        time.sleep(retry_delay + 1.0)
                        continue
                raise

    def validate(self, request_items: list[dict[str, Any]], pricing: dict[str, Any]) -> dict[str, Any]:
        local_issues = _local_schema_check(request_items, pricing)
        if local_issues:
            return {"ok": False, "issues": local_issues}

        if not self.use_llm:
            # Local checks passed; assume truth for demo until real pricing integration exists.
            return {"ok": True, "issues": []}

        prompt = (
            "You are a strict verifier.\n"
            "Given the extracted purchase items and the pricing agent output, check if the pricing output is consistent:\n"
            "1) Every store includes required fields.\n"
            "2) The items in each store are consistent with requested items (same names, quantities as strings).\n"
            "3) 'total_price' equals the sum of store item 'line_total' values.\n"
            "If you find issues, return ok=false with a short list of issues.\n"
            "Return ONLY valid JSON:\n"
            '{"ok": true, "issues": ["..."]}\n'
            f"REQUEST_ITEMS: {json.dumps(request_items, ensure_ascii=False)}\n"
            f"PRICING_OUTPUT: {json.dumps(pricing, ensure_ascii=False)}\n"
        )

        resp = self._generate_with_retry(prompt)
        data = _parse_json_block(getattr(resp, "text", "") or "{}")
        if not isinstance(data, dict):
            return {"ok": False, "issues": ["Validator returned non-object JSON."]}
        data.setdefault("issues", [])
        return data

