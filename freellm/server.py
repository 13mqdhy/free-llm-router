"""
server.py - the local OpenAI-compatible server your coding tools talk to.

    POST /v1/chat/completions   tries slot after slot until one answers (streaming supported)
    GET  /v1/models             lists "auto" and every configured model
    GET  /                      live status page
    GET  /status                same, as JSON

Fallback is only possible BEFORE the first byte of an answer is sent. If a provider dies in the
middle of a streamed answer, the tool sees a cut-off answer and simply retries (the router then
uses another provider).
"""
from __future__ import annotations

import html
import json
import re
import sys
import time

import requests
from flask import Flask, Response, jsonify, request

from .pool import Pool

TOTAL_RE = re.compile(rb'"total_tokens"\s*:\s*(\d+)')


def estimate_tokens(body: dict) -> int:
    return len(json.dumps(body.get("messages", ""))) // 4


def create_app(pool: Pool, log=lambda m: print(m, file=sys.stderr)) -> Flask:
    app = Flask(__name__)
    st = pool.settings

    def err(msg: str, kind: str, code: int, retry_after: int | None = None):
        r = jsonify({"error": {"message": msg, "type": kind, "code": code}})
        r.status_code = code
        if retry_after:
            r.headers["Retry-After"] = str(retry_after)
        return r

    @app.post("/v1/chat/completions")
    def chat():
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or "messages" not in body:
            return err("Send an OpenAI-style JSON body with 'messages'.", "invalid_request", 400)
        stream = bool(body.get("stream"))
        requested = str(body.get("model", "auto"))
        deadline = time.time() + float(st.get("max_wait_seconds", 0))
        tried: list[str] = []
        last = None  # last failure (status, text) to show if everything fails

        while True:
            for slot in pool.candidates(requested):
                if slot.name in tried:
                    continue
                tried.append(slot.name)
                pool.started(slot)
                payload = dict(body, model=slot.model)
                try:
                    up = requests.post(f"{slot.base_url}/chat/completions", json=payload, stream=True,
                                       headers={"Authorization": f"Bearer {slot.key}"},
                                       timeout=(10, float(st["request_timeout_seconds"])))
                except requests.RequestException as exc:
                    note = pool.failure(slot, 599, str(exc))
                    log(f"  x {slot.name}: network problem - {note}")
                    last = (599, str(exc))
                    continue

                if up.status_code == 200:
                    log(f"  ok {slot.name}")
                    served = {"X-FreeLLM-Served-By": slot.name}
                    if not stream:
                        data = up.content
                        up.close()
                        tokens = estimate_tokens(body)
                        try:
                            tokens = int(json.loads(data)["usage"]["total_tokens"])
                        except Exception:
                            pass
                        pool.success(slot, tokens)
                        return Response(data, status=200, mimetype="application/json", headers=served)

                    def gen():
                        total, tail = 0, b""
                        try:
                            for chunk in up.iter_content(chunk_size=None):
                                if chunk:
                                    total += len(chunk)
                                    tail = (tail + chunk)[-4096:]
                                    yield chunk
                        finally:
                            up.close()
                            m = TOTAL_RE.findall(tail)
                            pool.success(slot, int(m[-1]) if m else estimate_tokens(body) + total // 12)
                    return Response(gen(), status=200, mimetype=up.headers.get("Content-Type", "text/event-stream"),
                                    headers={**served, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

                text = up.text[:2000]
                note = pool.failure(slot, up.status_code, text, up.headers)
                up.close()
                log(f"  x {slot.name}: {up.status_code} - {note}")
                last = (up.status_code, text)

            # nobody answered this round
            if time.time() < deadline:
                time.sleep(1)
                tried.clear()
                continue
            break

        wait = pool.seconds_until_any_ready()
        detail = f" Last error: HTTP {last[0]} {last[1][:120]}" if last else ""
        return err("All free providers are used up or resting right now." +
                   (f" Try again in about {wait}s." if wait else "") + detail,
                   "all_providers_exhausted", 429, wait or None)

    @app.get("/v1/models")
    def models():
        ids = ["auto"] + sorted({s.name for s in pool.slots})
        return jsonify({"object": "list", "data": [{"id": i, "object": "model", "owned_by": "freellm-router"} for i in ids]})

    @app.get("/status")
    def status():
        return jsonify(pool.status_rows())

    @app.get("/")
    def home():
        rows = pool.status_rows()
        tr = "".join(
            f"<tr><td>{html.escape(r['slot'])}</td><td>{html.escape(r['key'])}</td>"
            f"<td class='{'ok' if r['state'] == 'ready' else 'bad'}'>{html.escape(r['state'])}</td>"
            f"<td>{r['ok']}</td><td>{r['failed']}</td><td>{r['tokens_today']:,}</td>"
            f"<td>{html.escape(r['last_error'])}</td></tr>" for r in rows)
        page = ("<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>"
                "<title>FreeLLM Router</title><style>body{font:15px system-ui;margin:24px;background:#111;color:#eee}"
                "table{border-collapse:collapse;width:100%}td,th{padding:6px 10px;border-bottom:1px solid #333;text-align:left}"
                ".ok{color:#6c6}.bad{color:#e96}code{background:#222;padding:2px 6px;border-radius:4px}</style>"
                "<h2>FreeLLM Router</h2><p>Point your coding tool at <code>http://127.0.0.1:@PORT@/v1</code> "
                "with model <code>auto</code>. Order below = order of trying.</p>"
                "<table><tr><th>Provider / model</th><th>Key</th><th>State</th><th>OK</th><th>Failed</th>"
                "<th>Tokens today*</th><th>Last error</th></tr>@ROWS@</table>"
                "<p style='color:#999'>*estimated by the router.</p>").replace("@PORT@", str(int(st["port"]))).replace("@ROWS@", tr)
        return Response(page, mimetype="text/html")

    return app
