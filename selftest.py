"""
selftest.py - tests the router with FAKE providers on your own computer (no API keys, no internet).
Run:  python selftest.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading

from flask import Flask, Response, jsonify, request
from werkzeug.serving import make_server

from freellm.config import Slot, load_config, load_env, parse_openrouter_free, split_keys, write_env_value
from freellm.pool import Pool, parse_retry_after
from freellm.server import create_app

passed = failed = 0


def check(name, ok, extra=""):
    global passed, failed
    print(f"  [{'ok' if ok else 'FAIL'}] {name} {extra}")
    passed += bool(ok)
    failed += (not ok)


class Fake:
    """A fake provider. mode: ok | 429 | 429day | 500 | 401 | 404 | 400"""

    def __init__(self, name, mode="ok"):
        self.name, self.mode, self.hits = name, mode, 0
        app = Flask(name)

        @app.post("/v1/chat/completions")
        def chat():
            self.hits += 1
            body = request.get_json()
            m = self.mode
            if m == "429":
                return Response('{"error":"slow down"}', 429, headers={"Retry-After": "2"})
            if m == "429day":
                return Response('{"error":"You exceeded your daily token limit (tokens per day)"}', 429)
            if m == "500":
                return Response("boom", 500)
            if m == "401":
                return Response('{"error":"bad key"}', 401)
            if m == "404":
                return Response('{"error":"no such model"}', 404)
            if m == "400":
                return Response('{"error":"tools not supported"}', 400)
            if body.get("stream"):
                def gen():
                    for w in ["Hel", "lo ", f"from {name}"]:
                        yield "data: " + json.dumps({"choices": [{"delta": {"content": w}}]}) + "\n\n"
                    yield 'data: {"usage":{"total_tokens":42}}\n\n'
                    yield "data: [DONE]\n\n"
                return Response(gen(), mimetype="text/event-stream")
            return jsonify({"choices": [{"message": {"role": "assistant", "content": f"hi from {name} ({body['model']})"}}],
                            "usage": {"total_tokens": 30}})

        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def slot(self, key="sk-test-1234567890", **kw):
        return Slot(self.name, self.url, f"model-{self.name}", key, **kw)

    def stop(self):
        self.server.shutdown()


SETTINGS = {"port": 8787, "default_cooldown_seconds": 60, "daily_cooldown_minutes": 30,
            "server_error_cooldown_seconds": 30, "request_timeout_seconds": 20, "max_wait_seconds": 0}
MSG = {"model": "auto", "messages": [{"role": "user", "content": "write fizzbuzz"}]}


def ask(client, **extra):
    return client.post("/v1/chat/completions", json={**MSG, **extra})


def main():
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    print("Switching between providers")
    a, b, c = Fake("a", "429"), Fake("b", "500"), Fake("c", "ok")
    pool = Pool([a.slot(), b.slot(), c.slot()], dict(SETTINGS))
    client = create_app(pool, log=lambda m: None).test_client()

    r = ask(client)
    check("rate-limited (429) and broken (500) providers are skipped", r.status_code == 200
          and r.headers["X-FreeLLM-Served-By"] == "c/model-c", r.headers.get("X-FreeLLM-Served-By"))
    check("answer text comes from the working provider", "hi from c" in r.get_json()["choices"][0]["message"]["content"])
    check("router swapped in the provider's own model name", "model-c" in r.get_data(as_text=True))
    ask(client)
    check("resting providers are NOT asked again (no wasted calls)", a.hits == 1 and b.hits == 1 and c.hits == 2,
          f"hits a={a.hits} b={b.hits} c={c.hits}")

    print("Recovery")
    pool.slots[0].cooldown_until = 0   # pretend the 2-second rest is over
    a.mode = "ok"
    r = ask(client)
    check("a provider that recovered is used again (it is first in order)", r.headers["X-FreeLLM-Served-By"] == "a/model-a")

    print("Streaming")
    r = ask(client, stream=True)
    body = r.get_data(as_text=True)
    check("stream passes through with chunks and [DONE]", "Hel" in body and "[DONE]" in body, body[:40])
    check("token usage is read from the stream", pool.slots[0].tokens_today >= 42, str(pool.slots[0].tokens_today))
    a.mode = "429"
    pool.slots[0].cooldown_until = 0
    r = ask(client, stream=True)
    check("fallback also works before a stream starts", r.headers["X-FreeLLM-Served-By"] == "c/model-c")

    print("Different kinds of failure")
    d, e = Fake("d", "401"), Fake("e", "ok")
    pool2 = Pool([d.slot(), e.slot()], dict(SETTINGS))
    cl2 = create_app(pool2, log=lambda m: None).test_client()
    ask(cl2)
    check("bad API key (401) switches that slot OFF", "key" in pool2.slots[0].disabled)
    ask(cl2)
    check("a switched-off slot is never asked again", d.hits == 1)

    f, g = Fake("f", "404"), Fake("g", "ok")
    pool3 = Pool([f.slot(), g.slot()], dict(SETTINGS))
    ask(create_app(pool3, log=lambda m: None).test_client())
    check("unknown model (404) switches that slot OFF", "model not found" in pool3.slots[0].disabled)

    h, i = Fake("h", "400"), Fake("i", "ok")
    pool4 = Pool([h.slot(), i.slot()], dict(SETTINGS))
    r = ask(create_app(pool4, log=lambda m: None).test_client())
    check("provider rejecting the request (400): try next, but do NOT punish it",
          r.status_code == 200 and pool4.slots[0].cooldown_until == 0 and not pool4.slots[0].disabled)

    j = Fake("j", "429day")
    pool5 = Pool([j.slot()], dict(SETTINGS))
    r = ask(create_app(pool5, log=lambda m: None).test_client())
    check("'daily limit' 429 means a long rest (30 min)", pool5.slots[0].cooldown_until - pool5.now() > 1500)
    check("when EVERYTHING is used up the tool gets a clear 429 + Retry-After",
          r.status_code == 429 and int(r.headers["Retry-After"]) > 1500
          and r.get_json()["error"]["type"] == "all_providers_exhausted")

    print("Our own limits (switch BEFORE the provider says no)")
    k, l = Fake("k", "ok"), Fake("l", "ok")
    pool6 = Pool([k.slot(rpm=2), l.slot()], dict(SETTINGS))
    cl6 = create_app(pool6, log=lambda m: None).test_client()
    served = [ask(cl6).headers["X-FreeLLM-Served-By"] for _ in range(4)]
    check("rpm limit: after 2 requests/minute it moves on", served == ["k/model-k", "k/model-k", "l/model-l", "l/model-l"], str(served))
    m_, n_ = Fake("m", "ok"), Fake("n", "ok")
    pool7 = Pool([m_.slot(daily_tokens=50), n_.slot()], dict(SETTINGS))
    cl7 = create_app(pool7, log=lambda m: None).test_client()
    served = [ask(cl7).headers["X-FreeLLM-Served-By"] for _ in range(3)]
    check("daily token budget: after ~50 tokens it moves on", served == ["m/model-m", "m/model-m", "n/model-n"], str(served))
    pool7.slots[0].day = "1999-01-01"
    check("budget resets on a new day", ask(cl7).headers["X-FreeLLM-Served-By"] == "m/model-m")

    print("Choosing a model yourself")
    o, p = Fake("o", "ok"), Fake("p", "ok")
    pool8 = Pool([o.slot(), p.slot()], dict(SETTINGS))
    cl8 = create_app(pool8, log=lambda m: None).test_client()
    r = ask(cl8, model="p/model-p")
    check("asking for a specific model tries it first", r.headers["X-FreeLLM-Served-By"] == "p/model-p")
    ids = [m["id"] for m in cl8.get("/v1/models").get_json()["data"]]
    check("/v1/models lists 'auto' and each model", ids[0] == "auto" and "o/model-o" in ids)
    check("bad request body gets a clear 400", cl8.post("/v1/chat/completions", json={"x": 1}).status_code == 400)

    print("Safety")
    home = cl8.get("/")
    page = home.get_data(as_text=True) + cl8.get("/status").get_data(as_text=True)
    check("status page loads and lists the models", home.status_code == 200 and "o/model-o" in page and "8787" in page)
    check("status page and JSON never show the API key", "sk-test-1234567890" not in page and "7890" in page)

    print("Config and helpers")
    check("Retry-After header is read", parse_retry_after({"Retry-After": "7"}, "") == 7)
    check("Gemini-style retryDelay is read", parse_retry_after({}, '{"retryDelay": "34s"}') == 34)
    check("several keys can share one variable", split_keys("k1, k2,k3") == ["k1", "k2", "k3"])
    fake_or = {"data": [
        {"id": "big/chat:free", "pricing": {"prompt": "0", "completion": "0"}, "context_length": 200000},
        {"id": "paid/model", "pricing": {"prompt": "0.001", "completion": "0.002"}, "context_length": 999999},
        {"id": "x/qwen-coder:free", "pricing": {"prompt": "0", "completion": "0"}, "context_length": 32000}]}
    check("OpenRouter discovery keeps only free models, coding ones first",
          parse_openrouter_free(fake_or) == ["x/qwen-coder:free", "big/chat:free"])
    with tempfile.TemporaryDirectory() as tmp:
        yml = os.path.join(tmp, "p.yaml")
        open(yml, "w").write("""
providers:
  one: {base_url: "http://x/v1/", key_env: ST_KEY_ONE, models: [m1, {id: m2, rpm: 5}]}
  two: {base_url: "http://y/v1", key_env: ST_KEY_MISSING, models: [m3]}
  orx: {base_url: "http://z/v1", key_env: ST_KEY_ONE, discover: openrouter_free, max_models: 1, models: [hand]}
""")
        envf = os.path.join(tmp, ".env")
        open(envf, "w").write('# comment\nST_KEY_ONE="aaaa1111, bbbb2222"\n')
        load_env(envf)
        settings, slots, skipped = load_config(yml, fetch_json=lambda url: fake_or)
        names = [s.name for s in slots]
        check("provider without a key is skipped with a hint", any("ST_KEY_MISSING" in s for s in skipped))
        check("each model x each key becomes a slot", names[:4] == ["one/m1", "one/m1", "one/m2", "one/m2"], str(names[:4]))
        check("per-model rpm is read", slots[2].rpm == 5 and slots[0].rpm == 0)
        check("discovered models come first, then the hand-written ones",
              [s.model for s in slots if s.provider == "orx"][0::2] == ["x/qwen-coder:free", "hand"])
        check("keys are masked", slots[0].key_hint == "...1111")
        check("defaults are filled in", settings["port"] == 8787)
    with tempfile.TemporaryDirectory() as tmp2:
        envp = os.path.join(tmp2, ".env")
        open(envp, "w").write("# note\nAAA_KEY=\nBBB_KEY=keep\n")
        write_env_value(envp, "AAA_KEY", "secret123")
        write_env_value(envp, "CCC_KEY", "new")
        txt = open(envp).read()
        check("setup writes a key into .env and keeps the other lines",
              "AAA_KEY=secret123" in txt and "BBB_KEY=keep" in txt and "# note" in txt and "CCC_KEY=new" in txt)
    real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers.yaml")
    os.environ.setdefault("GROQ_API_KEY", "gsk_testtesttest")
    _, real_slots, _ = load_config(real, fetch_json=lambda url: fake_or)
    check("the shipped providers.yaml loads", len(real_slots) >= 1)

    for f_ in (a, b, c, d, e, f, g, h, i, j, k, l, m_, n_, o, p):
        f_.stop()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
