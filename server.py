#!/usr/bin/env python3
"""매매 타이밍 보드 로컬 서버. 설치할 패키지가 없습니다(Python 3.9 이상).

  python3 server.py         -> http://localhost:8765
  python3 server.py --lan   -> 같은 와이파이의 휴대폰에서도 접속 가능

시세는 Yahoo Finance, 미국 공탐지수는 CNN의 비공식 주소에서, 코인 공탐지수는
alternative.me 공개 API에서 받습니다. 개인 참고용이며 지연되거나 막힐 수 있습니다.
"""
import argparse
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM = "https://query1.finance.yahoo.com"
PAGE = Path(__file__).with_name("index.html")
SYMBOL = re.compile(r"^[A-Za-z0-9.^=\-]{1,20}$")
CACHE, LOCK, TTL = {}, threading.Lock(), 60
GATE = threading.Semaphore(4)  # 동시에 너무 많이 요청하지 않기


def fetch(path, ttl=None, headers=None):
    with LOCK:
        hit = CACHE.get(path)
    if hit and time.time() - hit[0] < (ttl or TTL):
        return hit[1]
    req = urllib.request.Request(path if path.startswith("http") else UPSTREAM + path,
                                 headers=headers or {"User-Agent": "Mozilla/5.0"})
    with GATE, urllib.request.urlopen(req, timeout=12) as r:
        data = json.load(r)
    with LOCK:
        if len(CACHE) > 300:
            CACHE.clear()
        CACHE[path] = (time.time(), data)
    return data


def chart(symbol, interval):
    span = {"60m": "range=3mo", "1d": "range=5y"}.get(interval) or f"period1=0&period2={int(time.time() // 3600 * 3600)}"
    raw = fetch(f"/v8/finance/chart/{urllib.parse.quote(symbol)}?{span}&interval={interval}")
    res = (raw.get("chart", {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        raise LookupError("시세가 없는 종목입니다")
    q, off, bars = res["indicators"]["quote"][0], res["meta"].get("gmtoffset", 0), {}
    for i, ts in enumerate(res["timestamp"]):
        row = [q[k][i] for k in ("open", "high", "low", "close")]
        if any(v is None or v <= 0 for v in row):
            continue
        t = ts + off  # 거래소 현지 시각
        key = t if interval == "60m" else datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
        bars[key] = [key, *row, (q.get("volume") or [0] * (i + 1))[i] or 0]
    return [bars[k] for k in sorted(bars)]


def search(text):
    raw = fetch("/v1/finance/search?quotesCount=8&newsCount=0&q=" + urllib.parse.quote(text))
    return [{"s": x["symbol"], "n": x.get("shortname") or x.get("longname") or x["symbol"]}
            for x in raw.get("quotes", []) if SYMBOL.match(x.get("symbol", ""))]


CNN = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
CRYPTO = "https://api.alternative.me/fng/?limit=0"
BROWSER = {  # CNN은 브라우저가 아닌 요청을 거절함
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept": "application/json", "Referer": "https://edition.cnn.com/markets/fear-and-greed"}


def day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def fear_greed():
    def stocks():
        try:  # 날짜를 붙이면 더 긴 이력을 줌. 안 되면 기본 1년치
            raw = fetch(CNN + "/2021-01-04", 600, BROWSER)
        except (OSError, ValueError):
            raw = fetch(CNN, 600, BROWSER)
        out = {day(p["x"] / 1000): round(p["y"]) for p in raw["fear_and_greed_historical"]["data"]}
        now = raw["fear_and_greed"]
        out[str(now["timestamp"])[:10]] = round(now["score"])
        return out

    def crypto():
        return {day(int(p["timestamp"])): int(p["value"]) for p in fetch(CRYPTO, 600)["data"]}

    result = {}
    for key, load in (("us", stocks), ("co", crypto)):  # 한쪽이 막혀도 다른 쪽은 보여줌
        try:
            result[key] = {"h": [list(x) for x in sorted(load().items())]}
        except (OSError, ValueError, KeyError, TypeError):
            result[key] = {"error": "지수 서버에서 받지 못했습니다"}
    return result


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        arg = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/index.html"):
                self.reply(200, PAGE.read_bytes(), "text/html")
            elif url.path == "/api/health":
                self.reply(200, {"app": "timing-board"})
            elif url.path == "/api/chart":
                symbol, interval = arg.get("symbol", ""), arg.get("interval", "1d")
                if not SYMBOL.match(symbol) or interval not in ("1d", "60m", "1wk", "1mo"):
                    return self.reply(400, {"error": "잘못된 종목 코드입니다"})
                self.reply(200, {"bars": chart(symbol, interval)})
            elif url.path == "/api/fng":
                self.reply(200, fear_greed())
            elif url.path == "/api/search":
                self.reply(200, {"items": search(arg.get("q", "")[:40])})
            else:
                self.reply(404, {"error": "없는 주소입니다"})
        except LookupError as e:
            self.reply(404, {"error": str(e.args[0])})
        except urllib.error.HTTPError as e:
            msg = {404: "없는 종목입니다", 429: "요청이 많아 잠시 막혔습니다"}.get(e.code, f"시세 서버 오류 {e.code}")
            self.reply(502, {"error": msg})
        except (OSError, ValueError):
            self.reply(502, {"error": "시세 서버에 연결하지 못했습니다"})

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--lan", action="store_true", help="같은 네트워크의 다른 기기에서도 접속")
    ap.add_argument("--open", action="store_true", help="브라우저를 자동으로 열기")
    a = ap.parse_args()
    print(f"http://localhost:{a.port} 에서 열어 주세요. 끝내려면 Ctrl+C")
    if a.lan:
        print("휴대폰에서는 http://<이 컴퓨터의 IP 주소>:%d 로 접속하세요" % a.port)
    try:
        httpd = ThreadingHTTPServer(("0.0.0.0" if a.lan else "127.0.0.1", a.port), Handler)
    except OSError:
        raise SystemExit("이미 켜져 있거나 다른 프로그램이 %d번 포트를 쓰고 있습니다." % a.port)
    if a.open:
        threading.Timer(1, webbrowser.open, [f"http://localhost:{a.port}"]).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
