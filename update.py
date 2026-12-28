#!/usr/bin/env python3
"""시세와 공탐지수를 받아 site/ 폴더에 정적 웹페이지를 만듭니다. GitHub Actions가 실행합니다."""
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import server

HERE = Path(__file__).parent
OUT = HERE / "site"
OLD = os.environ.get("PAGES_URL", "").rstrip("/")  # 이미 올라가 있는 페이지
MACRO = ["^VIX", "DX-Y.NYB", "^TNX", "^KS11", "^GSPC", "KRW=X"]


def symbols(page):
    names = {}
    for item in re.search(r"const KR=`([^`]+)`", page)[1].split("|"):
        name, sym = item.rsplit(" ", 1)
        names.setdefault(sym, name)
    for sym, name in re.findall(r"\['([^']+)','([^']+)'\]", re.search(r"const MINE=\[(.*?)\];", page)[1]):
        names[sym] = name
    for line in (HERE / "symbols.txt").read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#")[0].split()
        if line:
            sym = line[0].upper()
            if server.SYMBOL.match(sym):
                names[sym] = " ".join(line[1:]) or names.get(sym, sym)
            else:
                print("건너뜀(코드 형식 아님):", line[0])
    return names


def file_name(sym):
    return re.sub(r"[^A-Za-z0-9.-]", "_", sym) + ".json"


def trim(bars):
    return [[b[0], *(float(f"{v:.7g}") for v in b[1:5]), int(b[5])] for b in bars]


def previous(name):
    if not OLD:
        return None
    try:
        with urllib.request.urlopen(f"{OLD}/data/{name}", timeout=15) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def main():
    page = (HERE / "index.html").read_text(encoding="utf-8")
    names, stale, fresh = symbols(page), [], 0
    data = OUT / "data"
    data.mkdir(parents=True, exist_ok=True)

    def write(name, obj):
        (data / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    available = {}
    for sym in dict.fromkeys([*names, *MACRO]):
        bars = None
        for attempt in range(3):
            try:
                bars = server.chart(sym, "1d")
                break
            except (OSError, ValueError, LookupError, KeyError, TypeError) as e:
                print(f"{sym}: {type(e).__name__} {e}")
                if isinstance(e, LookupError) or getattr(e, "code", 0) == 404:
                    break
                time.sleep(PAUSE * 6 * (attempt + 1))
        if bars:
            fresh += 1
            obj = {"bars": trim(bars)}
        else:
            obj = previous(file_name(sym))
            stale.append(sym)
        if obj:
            write(file_name(sym), obj)
            available[sym] = names.get(sym, sym)
        time.sleep(PAUSE)
    for sym in available:  # 주봉·월봉 긴 이력 (SCR 과거 성과용)
        if sym not in names:
            continue
        name, obj = "L_" + file_name(sym), {}
        try:
            for key, interval in (("w", "1wk"), ("m", "1mo")):
                obj[key] = trim(server.chart(sym, interval))
                time.sleep(PAUSE)
        except (OSError, ValueError, LookupError, KeyError, TypeError) as e:
            print(f"{sym} 긴 이력: {type(e).__name__} {e}")
            obj = previous(name)
        if obj:
            write(name, obj)
    if not fresh:
        sys.exit("시세를 하나도 받지 못했습니다. 기존 페이지를 그대로 둡니다.")

    fng, old = server.fear_greed(), None
    for key, val in fng.items():
        if "error" in val:
            old = old or previous("fng.json") or {}
            print("공탐지수 실패:", key)
            if old.get(key, {}).get("h"):
                fng[key] = old[key]
    write("fng.json", fng)
    print("공탐지수 이력:", {k: (v["h"][0][0], len(v["h"])) for k, v in fng.items() if v.get("h")})
    write("manifest.json", {"app": "timing-board", "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "names": available, "stale": stale})
    page = page.replace('<meta charset="utf-8">', '<meta charset="utf-8"><meta name="robots" content="noindex">', 1)
    (OUT / "index.html").write_text(page, encoding="utf-8")
    try:
        panic_log(data)
    except (OSError, ValueError, KeyError, IndexError, StopIteration) as e:
        print("공포신호 기록 건너뜀:", type(e).__name__, e)
    print(f"완료: 새로 받음 {fresh}, 실패 {len(stale)} {stale}")


def panic_log(data):
    """VIX 35 이상, 공탐지수 12 이하였던 과거 날짜와 이후 성과를 실행 기록에 남김"""
    def load(name):
        return json.loads((data / name).read_text(encoding="utf-8"))
    fg = dict(map(tuple, load("fng.json")["us"]["h"]))
    vix = {b[0]: b[4] for b in load("_VIX.json")["bars"]}
    index = {n: load(file_name(n))["bars"] for n in ("^GSPC", "^IXIC", "QLD", "TQQQ")}
    days = [b[0] for b in index["^GSPC"] if b[0] in fg and b[0] in vix]
    a = [d for d in days if vix[d] >= 35]
    b = [d for d in days if fg[d] <= 12]
    print("공포신호 기간", days[0], days[-1], "| VIX만", len(a), a, "| 공탐만", len(b), b)
    last = -99
    for i, day in enumerate(days):
        if day in a and day in b:
            if i - last > 20:
                out = []
                for name, bars in index.items():
                    k = next(j for j, x in enumerate(bars) if x[0] == day)
                    p = bars[k][4]
                    f = [f"{(bars[k + n][4] / p - 1) * 100:+.1f}" if k + n < len(bars) else "-" for n in (20, 60, 120)]
                    low = min([p] + [x[3] for x in bars[k + 1:k + 61]])
                    out.append(f"{name} {'/'.join(f)} 최저 {(low / p - 1) * 100:+.1f}")
                print("공포신호", day, f"VIX {vix[day]:.1f} 공탐 {fg[day]}", *out, sep=" | ")
            last = i


PAUSE = float(os.environ.get("PAUSE", "0.5"))
if __name__ == "__main__":
    main()
