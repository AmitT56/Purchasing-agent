# Smart Purchasing & Logistics Agent

This is a **multi-AI-agent** project (an agent pipeline):
- `extractor` (Gemini) -> structured JSON items
- `pricing` (Tavily) -> store availability + best-effort pricing
- `validator` -> sanity checks before displaying results

AI-powered mini app that:
- Extracts requested items from free Hebrew/English text into structured JSON.
- Searches for store offers and best-effort prices using Tavily.
- Shows the Top 5 store results (clickable links), including availability and confidence/evidence.
- Optionally converts prices to USD/EUR.

> Note: Tavily returns **search snippets** (not full scraped product pages), so prices and availability are **best-effort** and may be approximate. Always click through to verify.

## Features
- **Extractor agent** (`extractor.py`): converts text like “צריך 80 שלות למחר” into JSON items: `name`, `quantity`, `unit`, `urgent`.
- **Pricing agent** (`pricing_agent.py`): uses Tavily search + heuristics to find price/availability and ranks offers by cheapest total.
- **Validator agent** (`validator_agent.py`): validates structure with local checks by default (to avoid extra Gemini quota usage).
- **Streamlit UI** (`app.py`): one text box + “חלץ נתונים”, then shows results and Top 5 stores.

## Project Structure
- `app.py` - Streamlit interface
- `pipeline.py` - runs: extractor -> pricing -> validator
- `extractor.py` - Gemini-based extraction
- `pricing_agent.py` - Tavily-based pricing/search
- `validator_agent.py` - pricing truth validation (local by default)
- `requirements.txt` - Python dependencies
- `.env` - API keys (kept out of Git)

## Requirements
- Python 3.11+ (tested with 3.11)

## Setup (first time)
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Create a `.env` file in the same folder:
   ```env
   GOOGLE_API_KEY=...
   TAVILY_API_KEY=...
   ```
3. Run the app:
   ```bash
   streamlit run app.py
   ```
4. Open the shown local URL in your browser.

## Optional environment variables
- `GEMINI_MODEL` (default: `models/gemini-flash-latest`)
- `VALIDATOR_USE_LLM` (default: `false`)  
  - If `true`, validator will call Gemini again (consumes quota).
- `TAVILY_SEARCH_DEPTH` (default: `basic`)
- `TAVILY_MAX_RESULTS_PER_ITEM` (default: `8`)
- `TAVILY_COUNTRY` (default: `Israel`)
- `PRICE_FILTER_ENABLED` (default: `true`)  
  - Removes obvious price outliers.
- `FX_USD_ILS_FALLBACK` / `FX_EUR_ILS_FALLBACK`  
  - Used if Tavily FX extraction fails.

## Usage
1. Paste a request in the text box (Hebrew or English).
2. Click **“חלץ נתונים”**.
3. The app prints:
   - extracted items JSON
   - validation result
   - Top 5 stores table:
     - clickable store name
     - availability, lead time
     - total price
     - price per unit (when there is exactly one extracted item)
     - confidence + evidence (for single-item requests)

## Security
- Your `.env` file is excluded via `.gitignore`.
- Do not commit API keys.

## Hebrew (quick start)
- התקן ספריות: `pip install -r requirements.txt`
- ודא שיש קובץ `.env` עם `GOOGLE_API_KEY` ו־`TAVILY_API_KEY`
- הרץ: `streamlit run app.py`

