# かいどきメモ：kaidoki-codes.txt の銘柄を取ってきて kaidoki-data.json に保存し、ラインに来たら通知する
import io, json, os, re, datetime
import requests

JST = datetime.timezone(datetime.timedelta(hours=9))
JPX_PAGE = "https://www.jpx.co.jp/markets/statistics-equities/misc/01.html"  # 東証上場銘柄一覧のページ（ファイル名は毎月変わるので、ページからリンクを探す）
LEVEL_TEXT = {1: "1回目ラインまであと3%以内", 2: "1回目ライン到達", 3: "2回目ライン到達", 4: "3回目ライン到達"}

def read_codes(path="kaidoki-codes.txt"):
    out = {}
    for line in open(path, encoding="utf-8"):
        body = line.split("#")[0].split()
        if not body:
            continue
        code = body[0].upper()
        if not re.fullmatch(r"[0-9A-Z]{4}", code):
            continue
        nums = []
        for x in body[1:4]:
            try:
                nums.append(float(x.replace(",", "")))
            except ValueError:
                break
        out[code] = nums if len(nums) == 3 else []
    return out

def load_old():
    try:
        return json.load(open("kaidoki-data.json", encoding="utf-8"))
    except Exception:
        return {"stocks": {}}

def num(v):
    try:
        v = float(v)
        return round(v, 2) if v == v else None
    except Exception:
        return None

def level(price, lines):
    """0=圏外 1=1回目の3%以内 2..4=何回目まで到達"""
    if not price or not lines:
        return 0
    l1, l2, l3 = lines
    if price <= l3: return 4
    if price <= l2: return 3
    if price <= l1: return 2
    if price <= l1 * 1.03: return 1
    return 0

def notify(title, message, errors):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    click = f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/kaidoki.html" if "/" in repo else None
    body = {"topic": topic, "title": title, "message": message, "tags": ["hatched_chick"]}
    if click:
        body["click"] = click
    try:
        requests.post("https://ntfy.sh/", json=body, timeout=20).raise_for_status()
    except Exception as e:
        errors.append(f"通知: {e}")

def jpx_master(errors):
    try:
        import pandas as pd
        ua = {"User-Agent": "Mozilla/5.0"}
        page = requests.get(JPX_PAGE, timeout=60, headers=ua)
        page.raise_for_status()
        m = re.search(r'href="([^"]+\.xlsx?)"', page.text)
        if not m:
            raise RuntimeError("一覧ファイルのリンクが見つからない")
        url = requests.compat.urljoin(JPX_PAGE, m.group(1))
        r = requests.get(url, timeout=60, headers=ua)
        r.raise_for_status()
        df = pd.read_excel(io.BytesIO(r.content), dtype=str)
        return {str(row.get("コード", "")).strip().upper():
                {"name": str(row.get("銘柄名", "")).strip(), "sector": str(row.get("33業種区分", "")).strip()}
                for _, row in df.iterrows()}
    except Exception as e:
        errors.append(f"JPX一覧: {e}")
        return {}

def fetch_quote(code, errors):
    """終値・EPS・配当（Yahoo）。取れなかった項目は入れない"""
    out = {}
    try:
        import yfinance as yf
        t = yf.Ticker(f"{code}.T")
        live = chart_price(code)       # 最新の株価（Yahooのチャート）を最優先
        if live:
            out.update(live)
        h = t.history(period="1mo") if not live else []
        h = h.dropna(subset=["Close"]) if len(h) else h   # 値が空の行（休場日など）を除く
        if len(h):
            out["price"] = num(h["Close"].iloc[-1])
            idx = h.index[-1]
            if getattr(idx, "tzinfo", None) is not None:
                idx = idx.tz_convert("Asia/Tokyo")   # 日本時間の日付にそろえる
            out["date"] = idx.strftime("%Y-%m-%d")
            out["asof"] = datetime.datetime.now(JST).strftime("%H:%M")
        try:
            info = t.info or {}
        except Exception:
            info = {}
        f, tr = num(info.get("forwardEps")), num(info.get("trailingEps"))
        eps, etype = (f, "予想") if f else (tr, "実績")
        price = out.get("price")
        # 株式分割の前のEPSが残ってることがあるので、PERがありえへん時は分割比率で割り戻す
        if eps and price and price / eps < 4:
            try:
                import pandas as pd
                sp = t.splits
                if len(sp):
                    cutoff = sp.index.max() - pd.Timedelta(days=1100)
                    ratio = float(sp[sp.index >= cutoff].prod())
                    if ratio > 1 and 4 <= price / (eps / ratio) <= 80:
                        eps = round(eps / ratio, 2)
                        out["epsFix"] = f"分割補正 ÷{ratio:g}"
            except Exception:
                pass
        # それでも PER が極端なら、そのEPSは使わない
        if eps and price and not (3 <= price / eps <= 150):
            errors.append(f"{code}: EPSが怪しいので使わへん（PER {price/eps:.1f}倍）")
            out["epsBad"] = True
            eps = None
        if eps:
            out["eps"], out["epsType"] = eps, etype
        div = num(info.get("dividendRate")) or num(info.get("trailingAnnualDividendRate"))
        if div:
            out["div"] = div
    except Exception as e:
        errors.append(f"{code}: {e}")
    if not out.get("price"):
        p = chart_price(code)          # 予備：Yahooのチャートから直接取る
        if p:
            out.update(p)
        else:
            errors.append(f"{code}: 株価が取れへんかった")
    return out

def chart_price(code):
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.T?range=1mo&interval=1d",
                         timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        res = r.json()["chart"]["result"][0]
        meta = res.get("meta", {})
        if meta.get("regularMarketPrice") and meta.get("regularMarketTime"):
            d = datetime.datetime.fromtimestamp(meta["regularMarketTime"], JST)
            return {"price": round(meta["regularMarketPrice"], 2), "date": d.strftime("%Y-%m-%d"),
                    "asof": d.strftime("%H:%M")}
        closes = res["indicators"]["quote"][0]["close"]
        for ts, c in zip(reversed(res["timestamp"]), reversed(closes)):
            if c:
                d = datetime.datetime.fromtimestamp(ts, JST)
                return {"price": round(c, 2), "date": d.strftime("%Y-%m-%d"),
                        "asof": datetime.datetime.now(JST).strftime("%H:%M")}
    except Exception:
        return None
    return None

def update(codes, old, master, quotes, errors, send=notify):
    stocks = {}
    for code, lines in codes.items():
        d = dict(old.get(code, {}))
        d.pop("review", None)
        if master.get(code, {}).get("name"):
            d.update(master[code])
        d.update(quotes.get(code, {}))
        d["lines"] = lines
        name = d.get("name", code)
        # ラインが変わったら、その時のEPSを「基準EPS」として覚える
        if lines and (d.get("lineSet") != lines or not d.get("lineEps")):
            d["lineSet"], d["lineEps"], d["lineEpsType"] = lines, d.get("eps"), d.get("epsType")
            d["hit"] = 0
            d["reviewSent"] = False
        if not lines:
            for k in ("lineSet", "lineEps", "lineEpsType", "hit", "reviewSent"):
                d.pop(k, None)
        # 決算などでEPSが1割以上ズレたら見直し
        if lines and d.get("lineEps") and d.get("eps") and d.get("epsType") == d.get("lineEpsType"):
            if abs(d["eps"] / d["lineEps"] - 1) >= 0.10:
                d["review"] = True
                if not d.get("reviewSent"):
                    send(f"{name}：ライン見直し", f"EPSが {d['lineEps']:g} → {d['eps']:g} に変わったで。ラインを見直してな", errors)
                    d["reviewSent"] = True
        # ラインに近づいた・到達したら、段階が上がった時だけ通知
        lv = level(d.get("price"), lines)
        prev = d.get("hit", 0)
        if lv > prev:
            send(f"{name} {d['price']:,.0f}円", f"{LEVEL_TEXT[lv]}（1回目 {lines[0]:,.0f}／2回目 {lines[1]:,.0f}／3回目 {lines[2]:,.0f}）", errors)
        if lines:
            if lv == 0 and d.get("price") and d["price"] > lines[0] * 1.05:
                d["hit"] = 0      # しっかり戻ったらリセット（また近づいたら通知）
            else:
                d["hit"] = max(lv, prev)
        stocks[code] = d
    return stocks

def main():
    errors = []
    codes = read_codes()
    old = load_old().get("stocks", {})
    master = jpx_master(errors)
    quotes = {c: fetch_quote(c, errors) for c in codes}
    stocks = update(codes, old, master, quotes, errors)
    out = {"updated": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M"), "stocks": stocks, "errors": errors}
    with open("kaidoki-data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
