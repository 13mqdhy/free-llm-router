"""
ask.py - ask the running router a question and see which model answered.

Start the router in one window (python router.py serve), then in a SECOND window:
    python ask.py write a python function that checks if a number is prime
"""
import sys

import requests

question = " ".join(sys.argv[1:]) or "Write a Python function that reverses a string. Keep it short."
try:
    r = requests.post("http://127.0.0.1:8787/v1/chat/completions", timeout=120,
                      json={"model": "auto", "messages": [{"role": "user", "content": question}]})
except requests.ConnectionError:
    raise SystemExit("Could not reach the router. Is  python router.py serve  running in another window?")

if r.status_code != 200:
    raise SystemExit(f"Router said {r.status_code}: {r.text[:300]}")
print("Answered by:", r.headers.get("X-FreeLLM-Served-By", "?"))
print("-" * 50)
print(r.json()["choices"][0]["message"].get("content", ""))
