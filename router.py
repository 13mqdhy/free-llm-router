"""
router.py - FreeLLM Router.

    python router.py setup     paste your free API keys (saved in .env), then test them
    python router.py serve     start the local server (default)
    python router.py models    ask each provider which models your key can use (names change often!)
    python router.py check     send a tiny test message to every model and show which ones work

Settings: providers.yaml (which providers/models, in what order)   .env (your API keys)
"""
from __future__ import annotations

import os
import sys
import time

import requests

from freellm.config import load_config, load_env, write_env_value
from freellm.pool import Pool
from freellm.server import create_app

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(ROOT, "providers.yaml")
if "--config" in sys.argv:  # e.g.  python router.py serve --config providers.demo.yaml
    CONFIG = os.path.join(ROOT, sys.argv[sys.argv.index("--config") + 1])


def setup():
    load_env(os.path.join(ROOT, ".env"))
    settings, slots, skipped = load_config(CONFIG)
    return settings, slots, skipped


SIGNUP = {"OPENROUTER_API_KEY": "openrouter.ai/keys", "GROQ_API_KEY": "console.groq.com/keys",
          "GEMINI_API_KEY": "aistudio.google.com/apikey", "CEREBRAS_API_KEY": "cloud.cerebras.ai",
          "MISTRAL_API_KEY": "console.mistral.ai", "NVIDIA_API_KEY": "build.nvidia.com"}


def cmd_setup() -> None:
    """Ask for each provider's key (hidden while you paste) and save it in .env."""
    import getpass

    import yaml
    env_path = os.path.join(ROOT, ".env")
    load_env(env_path)
    with open(CONFIG, encoding="utf-8") as f:
        providers = (yaml.safe_load(f) or {}).get("providers") or {}
    print("\nPaste each free API key, then press Enter. Press Enter on its own to skip a provider.")
    print("(You will not see the key while pasting - that is normal and keeps it private.)\n")
    saved = 0
    for name, p in providers.items():
        var = p.get("key_env", "")
        if not var:
            continue
        have = os.environ.get(var, "")
        hint = f"already saved, ends ...{have[-4:]}; Enter keeps it" if have else "get one at " + SIGNUP.get(var, "the provider's website")
        val = getpass.getpass(f"{name} key ({hint}): ").strip().strip('"').strip("'")
        if val:
            write_env_value(env_path, var, val)
            print(f"   saved, ends ...{val[-4:]}")
            saved += 1
    print(f"\nSaved {saved} new key(s) in {env_path}")
    if saved or any(os.environ.get(p.get("key_env", "")) for p in providers.values()):
        if input("Test every model now? (Y/n): ").strip().lower() in ("", "y", "yes"):
            cmd_check()


def cmd_serve() -> None:
    settings, slots, skipped = setup()
    for s in skipped:
        print("  skipped -", s)
    if not slots:
        raise SystemExit("\nNo API keys found. Copy .env.example to .env, paste at least one free key, "
                         "and run again. (See README for where to get free keys.)")
    print(f"\n{len(slots)} model slot(s) ready, tried in this order:")
    for i, s in enumerate(slots, 1):
        print(f"  {i:>2}. {s.name}   key {s.key_hint}")
    port = int(settings["port"])
    print(f"\nPoint your coding tool at:  http://127.0.0.1:{port}/v1   (model name: auto)")
    print(f"Live status page:           http://127.0.0.1:{port}/\n")
    app = create_app(Pool(slots, settings))
    app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)


def cmd_models() -> None:
    settings, slots, skipped = setup()
    seen = set()
    for s in slots:
        if s.provider in seen:
            continue
        seen.add(s.provider)
        try:
            r = requests.get(f"{s.base_url}/models", headers={"Authorization": f"Bearer {s.key}"}, timeout=20)
            ids = sorted(m.get("id", "") for m in r.json().get("data", r.json() if isinstance(r.json(), list) else []))
            print(f"\n{s.provider}: {len(ids)} models")
            for i in ids[:60]:
                print("   ", i)
        except Exception as exc:
            print(f"\n{s.provider}: could not list models ({exc})")


def cmd_check() -> None:
    settings, slots, skipped = setup()
    for s in skipped:
        print("  skipped -", s)
    for s in slots:
        t = time.time()
        try:
            r = requests.post(f"{s.base_url}/chat/completions", timeout=60,
                              headers={"Authorization": f"Bearer {s.key}"},
                              json={"model": s.model, "max_tokens": 8,
                                    "messages": [{"role": "user", "content": "Reply with the word OK"}]})
            ok = r.status_code == 200
            print(f"  {'OK  ' if ok else 'FAIL'} {s.name:<55} {r.status_code}  {time.time() - t:.1f}s"
                  + ("" if ok else "  " + r.text[:100].replace("\n", " ")))
        except Exception as exc:
            print(f"  FAIL {s.name:<55} {exc}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    {"serve": cmd_serve, "models": cmd_models, "check": cmd_check, "setup": cmd_setup}.get(cmd, cmd_serve)()
