# FreeLLM Router

One local address for **many free LLM APIs**. Your coding tool talks to it as if it were OpenAI.
When one provider says "quota used up" (HTTP 429), the router **switches to the next one automatically**.

```
Your coding tool  ->  http://127.0.0.1:8787/v1  ->  [ OpenRouter free | Groq | Cerebras | Gemini | Mistral | NVIDIA ... ]
                       (tries them top to bottom, skips the ones that are resting)
```

## Setup (Windows)
```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env          (then open .env and paste your free keys)
python selftest.py              (should end with: 33 passed, 0 failed)
python router.py models         (shows the real, current model names for your keys)
python router.py check          (tests every model in providers.yaml)
python router.py serve
```
Status page: http://127.0.0.1:8787/ (which model is ready or resting, how many requests each served).

## Free keys (sign up, no card needed for most - check each site, free tiers change)
| Provider | Get a key |
|---|---|
| OpenRouter (many free models) | openrouter.ai/keys |
| Groq (very fast) | console.groq.com/keys |
| Google Gemini | aistudio.google.com/apikey |
| Cerebras | cloud.cerebras.ai |
| Mistral | console.mistral.ai |
| NVIDIA NIM | build.nvidia.com |

You only need ONE key to start. More providers = more free quota before you run dry.
You can put two keys of the same provider in one variable, separated by a comma; the router rotates them.

## Use it in your coding tool
Set an **OpenAI-compatible** provider with: base URL `http://127.0.0.1:8787/v1`, any API key text, model `auto`.
Works with tools that run on your own computer, such as Continue (VS Code), Aider, Cline, Roo Code, OpenCode.
Cursor sends custom-model requests through its own servers, so a localhost address may not work there;
you would need a public tunnel. Test with Continue or Aider first.

## How the switching works
| Provider answers | Router does |
|---|---|
| 429 (limit hit) | rests that model for the time in `Retry-After`; 30 min if the message says "daily"; else 60 s; tries the next |
| 5xx / timeout | rests it 30 s, tries the next |
| 401 / 403 | switches it off (bad key) and tells you on the status page |
| 404 | switches it off (model name outdated) |
| 400 / 422 | tries the next one (e.g. a model that doesn't support tools), no punishment |
| everything resting | answers 429 with `Retry-After`, so your tool waits and retries |

Optional own limits in `providers.yaml` (`rpm`, `daily_tokens`) make it switch *before* the provider refuses.

## Limits (be honest)
- Free models are weaker than paid ones, and free tiers and model names change often. That is why `models`, `check` and OpenRouter auto-discovery exist.
- Switching happens before an answer starts. If a provider dies in the middle of a streamed answer, your tool sees a cut-off answer and retries.
- Token counts are estimates unless the provider reports usage.
- Different models answer differently: a long chat can change "personality" when the router switches.
- Free providers may use your prompts for training. Do not send secrets or private code you must protect.
- Tested with fake providers (33 checks). Not yet run against the real provider websites.
