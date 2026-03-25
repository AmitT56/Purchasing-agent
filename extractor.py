import json
import os
import re
import time
from typing import Any

from dotenv import load_dotenv
from google import genai  # google-genai SDK


class PurchaseLogisticsAgent:
    def __init__(self, api_key: str | None = None):
        # Loads GOOGLE_API_KEY from .env (if present).
        load_dotenv()
        self.api_key = api_key or os.getenv("GOOGLE_API_KEY")
        if not self.api_key:
            raise ValueError("GOOGLE_API_KEY לא נמצא. ודא שיש קובץ .env עם GOOGLE_API_KEY.")

        # Create the GenAI client (google-genai).
        self.client = genai.Client(api_key=self.api_key)
        # Use a model that exists for your API key.
        # If you need a different model, set GEMINI_MODEL in .env.
        self.model = os.getenv("GEMINI_MODEL", "models/gemini-flash-latest")

    def _generate_with_retry(self, prompt: str) -> Any:
        """
        Wrap generate_content with a simple 429 retry/backoff.
        This helps avoid failing immediately on free-tier rate limits.
        """
        max_retries = int(os.getenv("GENAI_MAX_RETRIES", "3"))
        base_delay = float(os.getenv("GENAI_RETRY_BASE_DELAY_SEC", "3"))

        for attempt in range(max_retries):
            try:
                return self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                )
            except Exception as e:
                # Best-effort parse of retryDelay from the error message.
                msg = str(e)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    m = re.search(r"retryDelay[^0-9]*([0-9]+(?:\\.[0-9]+)?)s", msg)
                    retry_delay = float(m.group(1)) if m else base_delay
                    if attempt < max_retries - 1:
                        time.sleep(retry_delay + 1.0)
                        continue
                raise

    def _build_prompt(self, user_text: str) -> str:
        # Keep instructions simple and unambiguous for JSON extraction.
        # (We accept Hebrew user text, but the instructions and schema are valid JSON.)
        return (
            "You are a smart purchasing and logistics agent.\n"
            "Extract a purchase list from the user's text (Hebrew or English).\n"
            "Return ONLY valid JSON with this exact structure:\n"
            '{ "items": [ { "name": "string", "quantity": "string", "unit": "string", "urgent": true } ] }\n'
            "Rules:\n"
            "- 'urgent' is true if the text indicates urgency (e.g. 'דחוף'). Otherwise false.\n"
            "- quantity and unit should be taken as they appear (string). If missing, use empty string.\n"
            "TEXT:\n"
            f"{user_text}"
        )

    @staticmethod
    def _parse_json_strict(response_text: str) -> dict[str, Any]:
        text = (response_text or "").strip()

        # 1) If the model wrapped JSON in code fences, extract the payload.
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, flags=re.IGNORECASE)
        if fence_match:
            text = fence_match.group(1).strip()

        # 2) Try direct JSON.
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # 3) Extract the first {...} block (best-effort).
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if not match:
                raise ValueError("לא הצלחתי למצוא JSON תקין בתשובת המודל.")
            data = json.loads(match.group(0))

        if isinstance(data, dict):
            if "items" in data and isinstance(data["items"], list):
                return data
            # If a dict doesn't match expected schema, still return it.
            return data

        if isinstance(data, list):
            # Allow returning {"items": [...]} if the model returns a raw list.
            return {"items": data}

        raise ValueError("פורמט ה-JSON שהתקבל לא תואם לציפייה.")

    @staticmethod
    def _normalize_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
        raw_items = payload.get("items", [])
        if not isinstance(raw_items, list):
            raise ValueError("השדה 'items' חייב להיות רשימה.")

        normalized: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue

            urgent = item.get("urgent", False)
            if isinstance(urgent, str):
                urgent_str = urgent.strip().lower()
                urgent = urgent_str in ("true", "1", "yes", "כן", "דחוף", "urgent")
            urgent = bool(urgent)

            normalized.append(
                {
                    "name": str(item.get("name", "")).strip(),
                    "quantity": str(item.get("quantity", "")).strip(),
                    "unit": str(item.get("unit", "")).strip(),
                    "urgent": urgent,
                }
            )

        return normalized

    def extract(self, user_text: str) -> dict[str, Any]:
        user_text = (user_text or "").strip()
        if not user_text:
            raise ValueError("נא להזין טקסט לפני חליצה.")

        prompt = self._build_prompt(user_text)
        response = self._generate_with_retry(prompt)

        payload = self._parse_json_strict(getattr(response, "text", "") or "")
        items = self._normalize_items(payload)
        return {"items": items}


# Backwards-compatible function name (optional).
def extract_logistics(user_text: str) -> dict[str, Any]:
    return PurchaseLogisticsAgent().extract(user_text)


if __name__ == "__main__":
    agent = PurchaseLogisticsAgent()
    test_input = "צריך 20 שקים של מלט דחוף"
    print(json.dumps(agent.extract(test_input), ensure_ascii=False, indent=2))