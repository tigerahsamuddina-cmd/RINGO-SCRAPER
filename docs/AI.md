# RINGO SCRAPER: Free AI Lead Analysis

RINGO can use free AI models to check and enrich every lead. **No paid
provider is required**, and if no AI key is set the scraper keeps working
exactly as before (rule-based scoring only).

## What the AI does for each lead

| Output | Where you see it |
|---|---|
| **Industry check:** is this really a business in the target industry? Gives yes/no plus a confidence level | "AI fit" / "AI: not a fit" chip under the company name; affects score and status |
| **Summary:** one sentence on what the company does | Lead detail → AI INSIGHT |
| **Fit reason:** why it does or does not match | Lead detail and validation notes |
| **Icebreaker:** a personalised cold-email opening line | Lead detail (with Copy button) and CSV export |

The industry check works for **any** industry. The old keyword rules only
covered IT, HVAC, plumbing, roofing and electrical. When the AI is not confident
(below `AI_MIN_CONFIDENCE`, default 0.7), the original keyword rules decide as
before. A confident "not a fit" can never become a `qualified` lead.

## Free providers

| Provider | Free model(s) used | Sign-up |
|---|---|---|
| **Groq** (primary) | `openai/gpt-oss-120b`, `openai/gpt-oss-20b` | https://console.groq.com/keys |
| **Google Gemini** (backup) | `gemini-3.5-flash-lite` | https://aistudio.google.com/apikey |
| OpenRouter (optional) | any `:free` model, e.g. `openrouter:<model>:free` | https://openrouter.ai/keys |
| Ollama (optional, local) | any local model, e.g. `ollama:llama3.2` | https://ollama.com |

Free-tier limits change often; check each provider's console for your current
quota. Note that free tiers may use your prompts to improve their models. Only
public company data is sent (name, category, website domain, city, description,
and job titles; no emails or phone numbers).

## How free quota is protected

1. **Batching:** 8 leads per request by default (`AI_BATCH_SIZE`).
2. **Caching:** each lead stores a hash of the data the AI saw. Unchanged
   leads are skipped on later runs (no request is made).
3. **Fallback chain:** a model that returns HTTP 429 (rate limit) is paused
   and the next model in `AI_MODELS` is used. When every model is paused, the
   run stops early instead of wasting requests.
4. **Caps and pacing:** `AI_MAX_LEADS_PER_RUN` (default 40) and
   `AI_MIN_INTERVAL_SECONDS` (default 2).
5. **Low reasoning effort:** set automatically for GPT-OSS models on Groq.

## Setup on Railway

1. Create a free Groq key (and optionally a free Gemini key).
2. Railway → your **API service** → **Variables** → add
   `GROQ_API_KEY` (and `GEMINI_API_KEY`).
3. Redeploy. The new database columns are added automatically on startup.
4. Check `GET /api/ai/status` or the **Data providers** page.

## Usage

* **Automatic:** every discovery run ends with an "AI Lead Analysis" step
  (turn off with `AI_AUTO_ANALYZE=false`).
* **Manual:** click **AI Analyze** on a campaign, or call
  `POST /api/campaigns/{id}/ai-analyze?limit=40&force=false`.
  Use `force=true` to re-analyse leads that have not changed.

## Safety

* Scraped text is treated as untrusted data. The prompt tells the model to
  ignore instructions found inside it, and only strict JSON results are accepted.
* The AI is told never to invent facts. Always review icebreakers before
  sending.
* Any AI error is logged in the job's provider logs and never fails a
  discovery run.
