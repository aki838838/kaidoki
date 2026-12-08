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
        toks = [t.lower() for t in body[1:]]
        if "cal" in toks:
            CAL.add(code)
        if "hold" in toks:
            HOLD.add(code)
        if "nowatch" in toks:
            NOWATCH.add(code)
    return out

CAL = set()      # kaidoki-codes.txt で「cal」を付けた銘柄だけカレンダーに入れる
HOLD = set()     # 「hold」＝持ってる株（株数や金額はスマホの中だけ。ここはコードだけ）
NOWATCH = set()  # 「nowatch」＝持ってるだけで、ウォッチには出さない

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

# ===== 権利付き最終日 =====
JP_HOLI = {"2026-01-01","2026-01-02","2026-01-12","2026-02-11","2026-02-23","2026-03-20","2026-04-29","2026-05-04","2026-05-05",
           "2026-05-06","2026-07-20","2026-08-11","2026-09-21","2026-09-22","2026-09-23","2026-10-12","2026-11-03","2026-11-23",
           "2026-12-31","2027-01-01","2027-01-11","2027-02-11","2027-02-23","2027-03-22","2027-04-29","2027-05-03","2027-05-04",
           "2027-05-05","2027-07-19","2027-08-11","2027-09-20","2027-09-23","2027-10-11","2027-11-03","2027-11-23","2027-12-31"}

def is_biz(d):
    return d.weekday() < 5 and d.isoformat() not in JP_HOLI

def biz_back(d, n):
    """d から n 営業日さかのぼる（d が休みなら直前の営業日を0日目とする）"""
    while not is_biz(d):
        d -= datetime.timedelta(days=1)
    while n > 0:
        d -= datetime.timedelta(days=1)
        if is_biz(d):
            n -= 1
    return d

def kenri_date(info, today=None):
    """次の権利付き最終日。Yahooの権利落ち日が先にあればその前営業日、無ければ決算月と半年後の月末から計算（目安）"""
    today = today or datetime.datetime.now(JST).date()
    ex = info.get("exDividendDate")
    if ex:
        exd = datetime.datetime.fromtimestamp(int(ex), JST).date()
        if exd > today:
            return biz_back(exd, 1).isoformat(), False
    fy = info.get("lastFiscalYearEnd") or info.get("nextFiscalYearEnd")
    m = datetime.datetime.fromtimestamp(int(fy), JST).month if fy else 3
    cands = []
    for y in (today.year, today.year + 1):
        for mm in (m, (m + 5) % 12 + 1):
            last = (datetime.date(y + (mm == 12), mm % 12 + 1, 1) - datetime.timedelta(days=1))
            k = biz_back(last, 2)          # 権利確定日（月末の営業日）の2営業日前
            if k >= today:
                cands.append(k)
    return (min(cands).isoformat(), True) if cands else (None, True)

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
        # 純利益÷株数で出した実績EPS。Yahooの予想・実績EPSがたまにおかしい（四半期分など）ので照らし合わせに使う
        ni, sh = num(info.get("netIncomeToCommon")), num(info.get("sharesOutstanding"))
        calc = round(ni / sh, 2) if ni and sh and ni > 0 else None
        near = lambda a, b: a and b and 0.5 <= a / b <= 2
        ref = calc or tr
        if f and f > 0 and ref and not near(f, ref):
            out["epsFix"] = f"予想EPS {f:g} が実績とかけ離れてたので使わへん"
            f = None
        if tr and calc and not near(tr, calc):
            out["epsFix"] = (out.get("epsFix", "") + f"／実績EPS {tr:g}→{calc:g}（純利益÷株数）").lstrip("／")
            tr = calc
        if not tr and calc:
            tr = calc
        eps, etype = (f, "予想") if f else (tr, "実績")
        price = out.get("price")
        if eps is not None and eps <= 0:      # 赤字はエラーやない。PERは出さずに「赤字」と表示する
            out["epsLoss"], out["epsType"] = True, etype
            eps = None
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
        bps = num(info.get("bookValue"))      # 1株あたり純資産（PBRに使う）
        if bps and bps > 0:
            out["bps"] = bps
        try:   # 次の決算発表日（取れない銘柄もある）
            cal = t.calendar
            ed = cal.get("Earnings Date") if isinstance(cal, dict) else None
            if ed:
                d0 = ed[0] if isinstance(ed, (list, tuple)) else ed
                out["earn"] = str(d0)[:10]
        except Exception:
            pass
        div = num(info.get("dividendRate")) or num(info.get("trailingAnnualDividendRate"))
        if div:
            out["div"] = div
            try:
                k, est = kenri_date(info)
                if k:
                    out["kenri"], out["kenriEst"] = k, est
            except Exception:
                pass
            try:
                fy = info.get("lastFiscalYearEnd") or info.get("nextFiscalYearEnd")
                if fy:
                    out["fyEnd"] = datetime.datetime.fromtimestamp(int(fy), JST).month   # 決算月（配当の月の目安に使う）
            except Exception:
                pass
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

# ===== チャート分析 =====
def fetch_daily(code):
    """1年分の日足（Yahooのチャート）"""
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.T?range=1y&interval=1d",
                     timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = []
    for i, ts in enumerate(res["timestamp"]):
        o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
        if None in (h, l, c):
            continue
        rows.append({"t": ts, "h": h, "l": l, "c": c, "v": v or 0})
    return rows

def sma(vals, n):
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out

def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0); losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else round(100 - 100 / (1 + ag / al), 1)

def analyze(rows, price=None):
    """支持帯・上値の厚い帯・移動平均など。rows は古い→新しい順"""
    if len(rows) < 30:
        return None
    C = [r["c"] for r in rows]; H = [r["h"] for r in rows]; L = [r["l"] for r in rows]; V = [r["v"] for r in rows]
    p = price or C[-1]
    m25, m75, m200 = sma(C, 25), sma(C, 75), sma(C, 200)
    hi52, lo52 = max(H), min(L)
    # 支持帯：前後5本で一番安い日（スイング安値）を集めて、近い値段どうしをまとめる
    piv = [L[i] for i in range(5, len(L) - 5) if L[i] == min(L[i - 5:i + 6])]
    groups = []
    for v in sorted(piv):
        if groups and v <= groups[-1]["avg"] * 1.025:
            g = groups[-1]; g["vals"].append(v); g["avg"] = sum(g["vals"]) / len(g["vals"])
        else:
            groups.append({"vals": [v], "avg": v})
    sup = sorted([{"p": round(g["avg"], 1), "n": len(g["vals"])} for g in groups if g["avg"] < p * 0.995],
                 key=lambda x: -x["p"])[:3]
    # 上値の厚い帯：価格帯ごとの出来高（1年分）。今の株価〜+20%で平均の1.5倍以上の帯
    bins = 30
    step = (hi52 - lo52) / bins or 1
    vol = [0.0] * bins
    for h, l, c, v in zip(H, L, C, V):
        tp = (h + l + c) / 3
        vol[min(bins - 1, int((tp - lo52) / step))] += v
    avg = sum(vol) / bins or 1
    heavy = [i for i in range(bins) if vol[i] >= avg * 1.5 and p < lo52 + (i + 1) * step and lo52 + i * step <= p * 1.2]
    resist = None
    if heavy:
        bands, cur = [], [heavy[0]]
        for i in heavy[1:]:
            if i == cur[-1] + 1: cur.append(i)
            else: bands.append(cur); cur = [i]
        bands.append(cur)
        best = max(bands, key=lambda b: sum(vol[i] for i in b))
        resist = {"lo": round(max(p, lo52 + best[0] * step), 1), "hi": round(lo52 + (best[-1] + 1) * step, 1),
                  "x": round(sum(vol[i] for i in best) / len(best) / avg, 1)}
    # ミニチャート用（約60点に間引き）
    k = max(1, len(C) // 60)
    idx = list(range(len(C) - 1, -1, -k))[::-1]
    vb = [sum(V[max(0, i - k + 1):i + 1]) for i in idx]          # 出来高（間引いた区間の合計）
    vmax = max(vb) or 1
    pmax = max(vol) or 1
    T = [r["t"] for r in rows]
    ymd = lambda ts: datetime.datetime.fromtimestamp(ts, JST).strftime("%y/%-m")
    r1 = lambda v: None if v is None else round(v, 1)
    last = lambda a: next((x for x in reversed(a) if x is not None), None)
    a25, a75 = last(m25), last(m75)
    slope = None
    if m25[-1] is not None and len(m25) > 6 and m25[-6] is not None:
        slope = round((m25[-1] / m25[-6] - 1) * 100, 2)
    cc, mm, vv = [r1(C[i]) for i in idx], [r1(m25[i]) for i in idx], [round(x / vmax * 100) for x in vb]
    # 最新日の行が空で前日までしか無い時（ストップ高の日など）は、今の株価を最後の点として足す
    if price and abs(C[-1] - price) / price > 0.002:
        cc.append(r1(price)); mm.append(mm[-1]); vv.append(0)
    return {
        "c": cc, "m": mm,
        "hi52": r1(hi52), "lo52": r1(lo52), "ma25": r1(a25), "ma75": r1(a75), "ma200": r1(last(m200)),
        "dev25": round((p / a25 - 1) * 100, 1) if a25 else None, "slope25": slope,
        "rsi": rsi(C), "sup": sup, "res": resist,
        "v": vv,
        "prof": {"lo": r1(lo52), "step": round(step, 3), "v": [round(x / pmax * 100) for x in vol]},
        "dates": [ymd(T[idx[0]]), ymd(T[idx[len(idx) // 2]]), ymd(T[idx[-1]])],
    }

def notes(d, line):
    """通知に添えるひと言（ラインの位置・決算・トレンド）"""
    out = []
    ch = d.get("chart") or {}
    sup = ch.get("sup") or []
    if line:
        b = next((s for s in sup if line * 0.97 <= s["p"] <= line), None)
        a = next((s for s in sup if line < s["p"] <= line * 1.03), None)
        if b: out.append(f"支え{b['p']:,.0f}円の少し上")
        elif a: out.append(f"支え{a['p']:,.0f}円を割った後の位置")
    if d.get("earn"):
        try:
            days = (datetime.date.fromisoformat(d["earn"]) - datetime.datetime.now(JST).date()).days
            if 0 <= days <= 14:
                out.append(f"⚠決算まであと{days}日")
        except Exception:
            pass
    p, m25, m75 = d.get("price"), ch.get("ma25"), ch.get("ma75")
    if p and m25 and m75:
        if p < m25 < m75: out.append("下げトレンド中")
        elif p > m25 > m75: out.append("上向き")
    return ("／" + "・".join(out)) if out else ""

def update(codes, old, master, quotes, errors, send=notify):
    stocks = {}
    for code, lines in codes.items():
        d = dict(old.get(code, {}))
        d.pop("review", None)
        if master.get(code, {}).get("name"):
            d.update(master[code])
        d.update(quotes.get(code, {}))
        use_co_eps(d)
        d["lines"] = lines
        d["cal"] = code in CAL
        d["hold"] = code in HOLD
        d["watch"] = code not in NOWATCH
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
            hit_line = lines[min(lv, 4) - 2] if lv >= 2 else lines[0]
            send(f"{name} {d['price']:,.0f}円", f"{LEVEL_TEXT[lv]}（1回目 {lines[0]:,.0f}／2回目 {lines[1]:,.0f}／3回目 {lines[2]:,.0f}）" + notes(d, hit_line), errors)
        if lines:
            if lv == 0 and d.get("price") and d["price"] > lines[0] * 1.05:
                d["hit"] = 0      # しっかり戻ったらリセット（また近づいたら通知）
            else:
                d["hit"] = max(lv, prev)
        stocks[code] = d
    return stocks

# ===== おまけの通知（急変・決算・引け後まとめ） =====
def next_bizday(d):
    d = d + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d

def extra_alerts(stocks, old, state, errors, now=None, send=notify):
    now = now or datetime.datetime.now(JST)
    today = now.date(); tstr = today.isoformat()
    hm = now.hour * 60 + now.minute
    after_close = hm >= 15 * 60 + 35
    tomorrow = next_bizday(today).isoformat()
    for code, d in stocks.items():
        name, p = d.get("name", code), d.get("price")
        if not p:
            continue
        # ① 急変：前回の取得から±5%以上（同じ日のうち、同じ向きは1回だけ）
        prevp = (old.get(code) or {}).get("price")
        if prevp and d.get("date") == tstr and (old.get(code) or {}).get("date") == tstr:
            ch = (p / prevp - 1) * 100
            if abs(ch) >= 5:
                key = f"{tstr}{'+' if ch > 0 else '-'}"
                if d.get("spike") != key:
                    day = f"（前日比 {(p / d['prev'] - 1) * 100:+.1f}%）" if d.get("prev") else ""
                    send(f"⚡ {name} {p:,.0f}円 {ch:+.1f}%", f"前回の取得から急に{'上がった' if ch > 0 else '下がった'}{day}。ニュースを確認してな", errors)
                    d["spike"] = key
        # ② 決算の前日（引け後）と当日（引け後）
        e = d.get("earn")
        if e and after_close:
            if e == tomorrow and d.get("earnNote") != e + "pre":
                send(f"📅 明日 {name} の決算", f"明日（{e[5:].replace('-', '/')}）決算発表。またぐかどうか考えといてな", errors)
                d["earnNote"] = e + "pre"
            elif e == tstr and d.get("earnNote") != e + "post":
                send(f"📅 今日 {name} の決算", "決算が出たはず。中身を見て、ラインと理由を見直してな", errors)
                d["earnNote"] = e + "post"
    # ③ 引け後のまとめ（平日1日1回）
    if after_close and today.weekday() < 5 and state.get("summary") != tstr:
        rows, soon, held = [], [], []
        for code, d in stocks.items():
            p, L = d.get("price"), d.get("lines") or []
            if not p or d.get("date") != tstr:
                continue
            day = f"（{(p / d['prev'] - 1) * 100:+.1f}%）" if d.get("prev") else ""
            if d.get("earn") == tomorrow:
                soon.append(d.get("name", code))
            if d.get("hold"):
                held.append(f"{d.get('name', code)} {p:,.0f}{day}")
            if d.get("watch") is False:
                continue
            dist = f" 1回目まで{(p / L[0] - 1) * 100:.1f}%" if L and p > L[0] else (" ライン到達中" if L else "")
            rows.append(f"{d.get('name', code)} {p:,.0f}{day}{dist}")
        if rows or held:
            body = "\n".join(rows)
            if held:
                body += ("\n" if body else "") + "【持ち株】\n" + "\n".join(held)
            send("🐥 今日のまとめ", body + ("\n📅 明日決算：" + "・".join(soon) if soon else ""), errors)
            state["summary"] = tstr

# ===== 適時開示（TDnet）：決算短信・業績や配当の修正などが出たら通知 =====
TD_KEYS = [("決算短信", "📄"), ("業績予想", "📈"), ("配当予想", "💰"), ("剰余金の配当", "💰"), ("株式分割", "✂️"),
           ("自己株式の取得", "🔁"), ("特別損失", "⚠️"), ("株主優待", "🎁")]
TD_BASE = "https://www.release.tdnet.info/inbs/"

def tdnet_rows(day):
    """その日の開示一覧（コード, 時刻, 表題, PDFのURL）。ページが無くなるまで読む"""
    out = []
    for page in range(1, 31):
        r = requests.get(f"{TD_BASE}I_list_{page:03d}_{day.strftime('%Y%m%d')}.html", timeout=20,
                         headers={"User-Agent": "Mozilla/5.0 kaidoki"})
        if r.status_code != 200:
            now = datetime.datetime.now(JST)
            if page == 1 and day == now.date() and day.weekday() < 5 and now.hour >= 16 and is_biz(day):
                raise RuntimeError("平日の夕方やのにTDnetの一覧が無い（URLが変わったかも）")
            break
        html, n = r.content.decode("utf-8", "ignore"), 0
        for row in html.split("<tr")[1:]:
            m = re.search(r'kjCode[^>]*>\s*([0-9A-Z]{4})[0-9A-Z]?\s*<', row)
            t = re.search(r'kjTitle[^>]*>.*?<a href="([^"]+)"[^>]*>(.*?)</a>', row, re.S)
            if not m or not t:
                continue
            n += 1
            tm = re.search(r'kjTime[^>]*>\s*([0-9:]+)', row)
            title = re.sub(r"<[^>]+>", "", t.group(2))
            title = title.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').strip()
            out.append((m.group(1), tm.group(1) if tm else "", title, TD_BASE + t.group(1)))
        if n == 0:
            if page == 1 and len(html) > 3000:
                raise RuntimeError("TDnetのページは開けたけど中身が読めへん（ページの作りが変わったかも）")
            break
    return out

# 種類ごとに「いちばん新しい開示」をずっと覚えておく（TDnetは約1か月で消えるけど、ここには残る）
DISC_KINDS = [
    ("tanshin", lambda t: "決算短信" in t),
    ("revise", lambda t: "業績予想" in t or "業績修正" in t or ("予想" in t and "修正" in t and "配当" not in t)),
    ("divrev", lambda t: "配当予想" in t or "剰余金の配当" in t or "増配" in t or "減配" in t or "復配" in t),
    ("report", lambda t: "報告書" in t and ("有価証券" in t or "半期" in t or "四半期" in t)),
]

def disc_dir(kind, title):
    """上方/下方・増配/減配を表題から読む（書いてない時は空。中身はPDFで確認）"""
    if kind == "revise":
        if any(k in title for k in ("上方", "増額")): return "up"
        if any(k in title for k in ("下方", "減額")): return "down"
    if kind == "divrev":
        if any(k in title for k in ("増配", "復配", "記念配当", "特別配当")): return "up"
        if any(k in title for k in ("減配", "無配")): return "down"
    return ""

def keep_tanshin(d, day, tm, title, url):
    if "訂正" in title:
        return
    key = f"{day.isoformat()} {tm}"
    disc = d.setdefault("disc", {})
    for kind, hit in DISC_KINDS:
        if not hit(title):
            continue
        if not disc.get(kind) or disc[kind].get("at", "") <= key:
            disc[kind] = {"at": key, "date": day.isoformat(), "title": title, "url": url, "dir": disc_dir(kind, title)}
    if "tanshin" in disc:
        d["tanshin"] = disc["tanshin"]

def tdnet_backfill(stocks, state, errors, rows_for=tdnet_rows, today=None):
    """TDnetに残ってる過去30日ちょっとをさかのぼる。初回と、新しく足した銘柄の時だけ"""
    done = set(state.get("tdnetBackCodes") or ([] if not state.get("tdnetBack") else list(stocks)))
    todo = {c: d for c, d in stocks.items() if c not in done}
    if not todo:
        state["tdnetBackCodes"] = sorted(set(stocks) | done)
        return
    today = today or datetime.datetime.now(JST).date()
    for i in range(1, 32):
        day = today - datetime.timedelta(days=i)
        if day.weekday() >= 5:
            continue
        try:
            for code, tm, title, url in rows_for(day):
                if code in todo:
                    keep_tanshin(todo[code], day, tm, title, url)
        except Exception as e:
            errors.append(f"開示のさかのぼり {day}: {e}")
            return
    state["tdnetBack"] = True
    state["tdnetBackCodes"] = sorted(set(stocks) | done)

def tdnet_alerts(stocks, state, errors, now=None, send=notify, rows_for=tdnet_rows):
    now = now or datetime.datetime.now(JST)
    today = now.date()
    days = [today]
    if state.get("tdnetPrev") != today.isoformat():      # その日の最初の1回だけ、前日の夜の開示も見る
        days.insert(0, today - datetime.timedelta(days=1))
    keep = {today.isoformat(), (today - datetime.timedelta(days=1)).isoformat()}
    seen = {k: v for k, v in (state.get("tdnet") or {}).items() if k in keep}
    first = not seen and "tdnet" not in state             # 初めて動く時は、今までの分を通知しない（一気に来るのを防ぐ）
    for day in days:
        try:
            rows = rows_for(day)
        except Exception as e:
            errors.append(f"適時開示 {day}: {e}")
            continue
        got = seen.setdefault(day.isoformat(), [])
        for code, tm, title, url in rows:
            d = stocks.get(code)
            if not d:
                continue
            keep_tanshin(d, day, tm, title, url)
            icon = next((ic for k, ic in TD_KEYS if k in title), None)
            kind = next((k for k, hit in DISC_KINDS if hit(title)), "")
            dr = disc_dir(kind, title)
            if icon and dr:
                icon = {"up": "🔺", "down": "🔻"}[dr] + icon
            if not icon or url in got:
                continue
            got.append(url)
            if first:
                continue
            tag = "【持ち株】" if d.get("hold") else ""
            send(f"{icon} {tag}{d.get('name', code)} の開示", f"{tm} {title}\n{url}", errors)
    state["tdnet"] = seen
    state["tdnetPrev"] = today.isoformat()

# ===== 決算日カレンダー（Googleカレンダーなどで購読する .ics） =====
def write_ics(stocks, path="kaidoki-earnings.ics"):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    def esc(t):
        return str(t).replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//kaidoki//JP", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
         "X-WR-CALNAME:かいどきメモ 決算日", "X-WR-TIMEZONE:Asia/Tokyo", "REFRESH-INTERVAL;VALUE=DURATION:PT6H"]
    for code, d in sorted(stocks.items()):
        e = d.get("earn")
        if not e or not d.get("cal"):
            continue
        try:
            day = datetime.date.fromisoformat(e)
        except ValueError:
            continue
        name = d.get("name", code)
        repo = os.environ.get("GITHUB_REPOSITORY", "aki838838/kaidoki")
        app = f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/kaidoki.html"
        ln = d.get("lines") or []
        info = []
        if len(ln) >= 3:
            info.append(f"買いライン：1回目 {ln[0]:,.0f}円／2回目 {ln[1]:,.0f}円／3回目 {ln[2]:,.0f}円")
        if d.get("price"):
            info.append(f"株価：{d['price']:,.0f}円（{d.get('date', '')[5:].replace('-', '/')}時点）")
        info += [f"かいどきメモで開く：{app}", "日付はYahooの予定で、変わることがあるで。"]
        L += ["BEGIN:VEVENT", f"UID:kaidoki-{code}-{e}@kaidoki", f"DTSTAMP:{stamp}",
              f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
              f"DTEND;VALUE=DATE:{(day + datetime.timedelta(days=1)).strftime('%Y%m%d')}",
              f"SUMMARY:{esc('📅 ' + ('【持ち株】' if d.get('hold') else '') + name + '（' + code + '）決算')}",
              f"DESCRIPTION:{esc(chr(10).join(info))}", f"URL:{app}",
              "TRANSP:TRANSPARENT", "END:VEVENT"]
    L.append("END:VCALENDAR")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\r\n".join(L) + "\r\n")

# ===== 会社予想EPS：Yahooの予想EPSは会社の予想とズレることがあるので、決算短信から直接読む =====
def use_co_eps(d):
    co = d.get("epsCo")
    if not co or co.get("v") is None:
        return
    v = co["v"]
    d.pop("epsBad", None)
    if v <= 0:
        d.pop("eps", None)
        d["epsLoss"], d["epsType"] = True, "予想"
    else:
        d.pop("epsLoss", None)
        d["eps"], d["epsType"] = v, "会社予想"

ZEN = str.maketrans("０１２３４５６７８９．，－△▲　", "0123456789.,--- ")
NUM2 = r"-?\d[\d,]*\.\d{2}(?!\d)"

def eps_from_tanshin_text(text):
    """短信1枚目の「業績予想」の表から、通期の1株当たり利益（円銭＝小数2桁）を読む"""
    t = text.translate(ZEN)
    # ① 「通期」の行の一番右の小数2桁
    for m in re.finditer(r"業績予想", t):
        seg = t[m.start(): m.start() + 1500]
        mm = re.search(r"通期\s*-?\d", seg)
        if not mm:
            continue
        line = seg[mm.start(): mm.start() + 260].split("\n（")[0].split("\n(")[0]
        nums = re.findall(NUM2, line)
        if nums:
            return float(nums[-1].replace(",", ""))
    # ② 表が縦に崩れて読める時：「業績予想」から「（注）」までの最後の小数2桁
    for m in re.finditer(r"業績予想", t):
        seg = t[m.start(): m.start() + 1500]
        if "1株当たり" not in seg and "１株当たり" not in seg:
            continue
        seg = re.split(r"（注|\(注|※", seg[20:])[0]
        nums = re.findall(NUM2, seg)
        if nums:
            return float(nums[-1].replace(",", ""))
    # ③ 表だけ離れた場所に出てくる時：本文のどこかにある「通期」の行
    for mm in re.finditer(r"通期[^\n]{0,8}?\s+-?\d[^\n]*", t):
        nums = re.findall(NUM2, mm.group(0))
        if nums:
            return float(nums[-1].replace(",", ""))
    return None

def tanshin_snip(text):
    """読めへんかった時、原因を調べるために「業績予想」あたりを少しだけ残す"""
    t = text.translate(ZEN)
    for m in re.finditer(r"業績予想", t):
        seg = t[m.start(): m.start() + 600]
        if "通期" in seg or "1株" in seg:
            return seg[:400]
    return t[:200]

def read_co_eps(stocks, errors):
    """新しい短信が出た銘柄だけ、PDFを1回読んで会社予想EPSを覚える"""
    try:
        from pypdf import PdfReader
    except Exception:
        return
    import io
    for code, d in stocks.items():
        t = (d.get("disc") or {}).get("tanshin") or d.get("tanshin")
        key = "v3|" + t["url"] if t else ""   # 読み方を直したら v を上げて、もう一回読ませる
        if not t or d.get("epsCoUrl") == key:
            continue
        d["epsCoUrl"] = key               # 失敗しても同じPDFは何回も読まない
        try:
            r = requests.get(t["url"], timeout=30, headers={"User-Agent": "Mozilla/5.0 kaidoki"})
            if r.status_code != 200:
                continue
            pdf = PdfReader(io.BytesIO(r.content))
            pages = pdf.pages[:2]
            v, text = None, ""
            for mode in ("layout", "plain"):      # layout＝表の行を崩さずに文字にする読み方
                try:
                    text = "\n".join((pg.extract_text(extraction_mode=mode) or "") for pg in pages)
                except TypeError:
                    text = "\n".join((pg.extract_text() or "") for pg in pages)
                v = eps_from_tanshin_text(text)
                if v is not None:
                    break
            ref = d.get("eps")
            if v is None or (ref and v > 0 and not (0.25 <= v / ref <= 4)):
                errors.append(f"{code}: 短信から会社予想EPSが読めへんかった（Yahooの数字のまま）")
                d["epsCoMiss"] = {"v": v, "snip": tanshin_snip(text)}
                continue
            d.pop("epsCoMiss", None)
            d["epsCo"] = {"v": v, "date": t.get("date", "")}
            use_co_eps(d)
        except Exception as e:
            errors.append(f"{code}: 短信の読み取り {e}")

def health_check(codes, quotes, master, errors):
    """取得先の仕様が変わった時は1銘柄ずつのエラーでは気づきにくいので、全体の様子をまとめて見る"""
    n = len(codes)
    if not n:
        return
    miss = lambda k: sum(1 for c in codes if not quotes.get(c, {}).get(k))
    if miss("price") >= max(2, n * 0.5):
        errors.insert(0, f"【要確認】{miss('price')}/{n}銘柄で株価が取れへん（Yahooの仕様変更かも）")
    elif n >= 5 and miss("eps") + sum(1 for c in codes if quotes.get(c, {}).get("epsLoss")) >= n * 0.8:
        errors.insert(0, f"【要確認】ほとんどの銘柄でEPSが取れへん（Yahooの企業データが変わったかも）")
    if n >= 5 and miss("div") >= n * 0.9:
        errors.insert(0, "【要確認】ほとんどの銘柄で配当が取れへん（Yahooの企業データが変わったかも）")
    if not master:
        errors.insert(0, "【要確認】東証の銘柄一覧（業種）が取れへん（JPXのページが変わったかも）")

def alert_if_stuck(errors, state):
    """【要確認】が3回続いたら、1日1回だけスマホに通知する"""
    big = [e for e in errors if e.startswith("【要確認】")] + [e for e in errors if "TDnet" in e]
    state["errRuns"] = state.get("errRuns", 0) + 1 if big else 0
    today = datetime.datetime.now(JST).date().isoformat()
    if big and state["errRuns"] >= 3 and state.get("errSent") != today:
        state["errSent"] = today
        notify("⚠️ かいどきメモの取得がおかしい", "\n".join(big[:3]) + "\nアプリの設定画面のエラーをスクショしてClaudeに送ってな", errors)

def main():
    errors = []
    codes = read_codes()
    olddata = load_old()
    old = olddata.get("stocks", {})
    state = olddata.get("state", {})
    master = jpx_master(errors)
    quotes = {c: fetch_quote(c, errors) for c in codes}
    for c in codes:
        try:
            rows = fetch_daily(c)
            pdate = quotes[c].get("date")
            prev = [r["c"] for r in rows if datetime.datetime.fromtimestamp(r["t"], JST).strftime("%Y-%m-%d") < (pdate or "9")]
            if prev:
                quotes[c]["prev"] = round(prev[-1], 2)
            ch = analyze(rows, quotes[c].get("price"))
            if ch:
                quotes[c]["chart"] = ch
        except Exception as e:
            errors.append(f"{c}: チャート取得 {e}")
    stocks = update(codes, old, master, quotes, errors)
    health_check(codes, quotes, master, errors)
    try:
        extra_alerts(stocks, old, state, errors)
    except Exception as e:
        errors.append(f"おまけ通知: {e}")
    try:
        tdnet_backfill(stocks, state, errors)
    except Exception as e:
        errors.append(f"短信のさかのぼり: {e}")
    try:
        tdnet_alerts(stocks, state, errors)
    except Exception as e:
        errors.append(f"適時開示: {e}")
    try:
        read_co_eps(stocks, errors)
    except Exception as e:
        errors.append(f"会社予想EPS: {e}")
    try:
        write_ics(stocks)
    except Exception as e:
        errors.append(f"カレンダー: {e}")
    alert_if_stuck(errors, state)
    out = {"updated": datetime.datetime.now(JST).strftime("%Y-%m-%d %H:%M"), "stocks": stocks, "state": state, "errors": errors}
    with open("kaidoki-data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
