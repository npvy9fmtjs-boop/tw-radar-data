"""台股中小股高週轉雷達：純邏輯模組（無網路、無檔案 I/O，可單元測試）。

資料欄位已依 api_samples 實測結構對齊：
- TWSE STOCK_DAY_ALL：Date(民國 1151203)、Code、Name、TradeVolume(股)、TradeValue(元)、
  OpeningPrice、HighestPrice、LowestPrice、ClosingPrice、Change(價差，元)
- TWSE t187ap03_L：公司代號、已發行普通股數或TDR原股發行股數、外國企業註冊地國
- TPEx 日行情：Date、SecuritiesCompanyCode、CompanyName、Close、Change("+0.39")、
  Open、High、Low、TradingShares(股)、TransactionAmount(元)
- TPEx mopsfin_t187ap03_O：SecuritiesCompanyCode、IssueShares、Registration
- MIS getStockInfo：c(代號)、z(成交價，無成交為 "-")、y(昨收)、v(累計成交張)、d(日期)、t(時間)
"""
import math
import re
from datetime import date, datetime, timedelta, timezone

TPE = timezone(timedelta(hours=8))
SCHEMA_VERSION = 1

CODE_RE = re.compile(r"^[1-9][0-9]{3}$")
# 無意義佔位字元：TWSE/TPEx 用 "－ "(全形破折號+空白) 表示無外國註冊地
NULL_TOKENS = {"", "-", "--", "---", "----", "－", "—", "–", "N/A", "null", "None"}

PRICE_MIN, PRICE_MAX = 20.0, 100.0
MCAP_MIN, MCAP_MAX = 1e9, 50e9               # 10 億 ~ 500 億（TWD）
TOP_N = 40
WATCH_N = 80                                  # 盤中 MIS 候選池大小
MIS_BATCH = 40                                # 單批上限

# 主條件：週轉率 >= 3%、成交 >= 3,000 張、成交金額 >= 1 億
PRIMARY = {"turnover_pct": 3.0, "volume_shares": 3_000_000, "amount_ntd": 1e8}
# 次級條件（早盤或量縮日不足 40 檔時補齊）：週轉率 >= 1.5%、成交 >= 1,000 張，金額與市值條件不放寬
FALLBACK = {"turnover_pct": 1.5, "volume_shares": 1_000_000, "amount_ntd": 1e8}

# 異常共振（三條件需同時成立）：週轉率 >= 5%、成交 >= 10,000 張、|漲跌幅| >= 3%
# 注意：這三個數字是本模組的預設值（規格只說「大量」，未給數字），可於此調整
ALERT = {"turnover_pct": 5.0, "volume_shares": 10_000_000, "move_abs_pct": 3.0}
ALERT_MAX = 20


def finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def to_float(v):
    """把 API 的字串數字轉成有限 float；佔位字元、逗號、無法解析者回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if finite(v) else None
    s = str(v).strip().replace(",", "")
    if s in NULL_TOKENS:
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def is_placeholder(text):
    return str(text if text is not None else "").strip() in NULL_TOKENS


def is_dr(name):
    """存託憑證（DR）：代號同為 4 碼數字（91xx），需以名稱排除。"""
    return "DR" in str(name or "").upper()


def is_common_stock(code, name):
    """純台股 4 碼普通股：排除 00xx ETF、權證、特別股（字母尾碼）、DR。"""
    return bool(CODE_RE.match(str(code or ""))) and not is_dr(name)


def is_ky(name, foreign_reg):
    """KY 判斷：簡稱含 KY，或外國企業註冊地國為有效文字（非佔位字元）。"""
    return "KY" in str(name or "").upper() or not is_placeholder(foreign_reg)


def roc_to_iso(s):
    """民國日期 '1151203' 或 '115/12/03' → '2026-12-03'；無效回 None。"""
    t = re.sub(r"[^0-9]", "", str(s or ""))
    if len(t) == 7:
        y, m, d = int(t[:3]) + 1911, int(t[3:5]), int(t[5:7])
    elif len(t) == 8:  # 西元 20261203
        y, m, d = int(t[:4]), int(t[4:6]), int(t[6:8])
    else:
        return None
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def taipei_iso(dt):
    """datetime → 台北時間 ISO 字串（秒精度，+08:00）。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TPE)
    return dt.astimezone(TPE).replace(microsecond=0).isoformat()


# ---------- 來源正規化 ----------

def normalize_twse_day(rows):
    out = {}
    for r in rows or []:
        code = str(r.get("Code", "")).strip()
        close = to_float(r.get("ClosingPrice"))
        out[code] = {
            "name": str(r.get("Name", "")).strip(),
            "close": close,
            "change": to_float(r.get("Change")),
            "open": to_float(r.get("OpeningPrice")),
            "high": to_float(r.get("HighestPrice")),
            "low": to_float(r.get("LowestPrice")),
            "volume_shares": to_float(r.get("TradeVolume")),
            "amount_ntd": to_float(r.get("TradeValue")),
            "data_date": roc_to_iso(r.get("Date")),
            "market": "上市",
        }
    return out


# 證交所官網 STOCK_DAY_ALL CSV 的中文表頭 → openapi 欄位名（兩者內容相同，官網通常比 openapi 早更新）
TWSE_CSV_HEADERS = {"日期": "Date", "證券代號": "Code", "證券名稱": "Name", "成交股數": "TradeVolume",
                    "成交金額": "TradeValue", "開盤價": "OpeningPrice", "最高價": "HighestPrice",
                    "最低價": "LowestPrice", "收盤價": "ClosingPrice", "漲跌價差": "Change",
                    "成交筆數": "Transaction"}


def parse_twse_day_csv(text):
    """官網 CSV → openapi 格式的 list[dict]；表頭不對回 []；欄數不符或日期不是 7 碼民國日的列（說明列）略過。"""
    import csv
    import io
    reader = csv.reader(io.StringIO((text or "").lstrip("\ufeff")))
    header = next(reader, None)
    if not header or [h.strip() for h in header] != list(TWSE_CSV_HEADERS):
        return []
    keys = list(TWSE_CSV_HEADERS.values())
    out = []
    for row in reader:
        if len(row) != len(keys) or not re.fullmatch(r"\d{7}", row[0].strip()):
            continue
        out.append({k: v.strip() for k, v in zip(keys, row)})
    return out


def date_breakdown(day):
    """依市場統計資料日期筆數：{'上市': {'2026-12-11': 1399}, '上櫃': {...}}；沒有日期記為 '缺日期'。"""
    out = {}
    for d in (day or {}).values():
        mk = d.get("market") or "未知"
        dt = d.get("data_date") or "缺日期"
        out.setdefault(mk, {})
        out[mk][dt] = out[mk].get(dt, 0) + 1
    return out


def format_date_breakdown(bd):
    """'上市={2026-12-10:1399} 上櫃={2026-12-11:900}'；市場、日期都排序，方便比對紀錄。"""
    parts = []
    for mk in sorted(bd):
        inner = ",".join(f"{dt}:{n}" for dt, n in sorted(bd[mk].items()))
        parts.append(f"{mk}={{{inner}}}")
    return " ".join(parts) if parts else "兩邊都沒有資料"


def normalize_tpex_day(rows):
    out = {}
    for r in rows or []:
        code = str(r.get("SecuritiesCompanyCode", "")).strip()
        out[code] = {
            "name": str(r.get("CompanyName", "")).strip(),
            "close": to_float(r.get("Close")),
            "change": to_float(r.get("Change")),
            "open": to_float(r.get("Open")),
            "high": to_float(r.get("High")),
            "low": to_float(r.get("Low")),
            "volume_shares": to_float(r.get("TradingShares")),
            "amount_ntd": to_float(r.get("TransactionAmount")),
            "data_date": roc_to_iso(r.get("Date")),
            "market": "上櫃",
        }
    return out


def normalize_twse_shares(rows):
    out = {}
    for r in rows or []:
        code = str(r.get("公司代號", "")).strip()
        out[code] = {
            "issue_shares": to_float(r.get("已發行普通股數或TDR原股發行股數")),
            "foreign_reg": str(r.get("外國企業註冊地國", "") or ""),
        }
    return out


def normalize_tpex_shares(rows):
    out = {}
    for r in rows or []:
        code = str(r.get("SecuritiesCompanyCode", "")).strip()
        out[code] = {
            "issue_shares": to_float(r.get("IssueShares")),
            "foreign_reg": str(r.get("Registration", "") or ""),
        }
    return out


# ---------- 單檔計算 ----------

def build_row(code, day, shares):
    """由日行情＋發行股數計算單檔指標；任一關鍵數字無效則回 None（不進入排名）。"""
    if not day or not shares:
        return None
    close = day.get("close")
    issue = shares.get("issue_shares")
    vol = day.get("volume_shares")
    if close is None or close <= 0 or issue is None or issue <= 0 or vol is None or vol < 0:
        return None
    if not is_common_stock(code, day.get("name")):
        return None
    chg_price = day.get("change")
    prev = close - chg_price if chg_price is not None else None
    chg_pct = (chg_price / prev * 100.0) if (prev is not None and prev > 0) else None
    amount = day.get("amount_ntd")
    turnover = vol / issue * 100.0
    mcap = close * issue
    row = {
        "symbol": code,
        "name": day.get("name", ""),
        "market": day.get("market", ""),
        "close": close,
        "prev_close": prev if prev and prev > 0 else None,
        "chg_pct": chg_pct,
        "open": day.get("open"),
        "high": day.get("high"),
        "low": day.get("low"),
        "volume_shares": vol,
        "volume_lots": vol / 1000.0,
        "amount": amount,
        "issue_shares": issue,
        "mcap": mcap,
        "turnover_pct": turnover,
        "is_ky": is_ky(day.get("name"), shares.get("foreign_reg")),
        "amount_estimated": False,
        "price_stale": False,
        "quote_status": "close",
        "data_date": day.get("data_date"),
        "tier": None,
    }
    return row if _row_is_finite(row) else None


def _row_is_finite(row):
    nums = ["close", "volume_shares", "volume_lots", "issue_shares", "mcap", "turnover_pct"]
    if not all(finite(row.get(k)) for k in nums):
        return False
    for k in ("chg_pct", "amount", "prev_close"):
        if row.get(k) is not None and not finite(row[k]):
            return False
    return True


def in_universe(row):
    """通過當日有效檢查，且價格 20–100、市值 10–500 億（所有排名與警報的共同硬條件）。"""
    if row is None or not row.get("today_valid", True):
        return False
    c, m = row.get("close"), row.get("mcap")
    return c is not None and m is not None and PRICE_MIN <= c <= PRICE_MAX and MCAP_MIN <= m <= MCAP_MAX


def passes(row, th):
    """主條件或次級條件檢查：價格與市值為共同硬條件；週轉率、成交量依 th；金額 ≥1 億。"""
    if not in_universe(row):
        return False
    return (
        row["turnover_pct"] is not None and row["turnover_pct"] >= th["turnover_pct"]
        and row["volume_shares"] is not None and row["volume_shares"] >= th["volume_shares"]
        and (row["amount"] or 0) >= th["amount_ntd"]
    )


def _rank_key(r):
    return (-r["turnover_pct"], -r["volume_shares"], r["symbol"])


def select_top(rows, top_n=TOP_N):
    """主條件排名優先；不足 top_n 時以次級條件補齊。
    tier 只標在實際入選的列上（未入選列重設為 None）。回傳 (排名列表, fallback_tier)。"""
    for r in rows:
        r["tier"] = None
    primary = sorted([r for r in rows if passes(r, PRIMARY)], key=_rank_key)
    if len(primary) >= top_n:
        chosen = primary[:top_n]
        for r in chosen:
            r["tier"] = "primary"
        return chosen, False
    extra = sorted([r for r in rows if passes(r, FALLBACK) and not passes(r, PRIMARY)], key=_rank_key)
    chosen = (primary + extra)[:top_n]
    for r in chosen:
        r["tier"] = "primary" if passes(r, PRIMARY) else "fallback"
    return chosen, bool(extra)


def select_alerts(rows):
    """爆量共振：先套用價格與市值硬條件（20–100 元、10–500 億），再要求
    週轉率 ≥5%、成交 ≥10,000 張、|漲跌幅| ≥3% 同時成立。"""
    hits = []
    for r in rows:
        if not in_universe(r) or r["chg_pct"] is None:
            continue
        if (r["turnover_pct"] >= ALERT["turnover_pct"]
                and r["volume_shares"] >= ALERT["volume_shares"]
                and abs(r["chg_pct"]) >= ALERT["move_abs_pct"]):
            hits.append(r)
    hits.sort(key=lambda r: (-abs(r["chg_pct"]) * r["turnover_pct"], r["symbol"]))
    return hits[:ALERT_MAX]


def select_watch(rows, n=WATCH_N):
    """候選池：通過當日有效檢查、價格與市值條件者，依週轉率排序取前 n 檔。"""
    pool = [r for r in rows if in_universe(r)]
    pool.sort(key=_rank_key)
    return pool[:n]


def build_universe(day_by_code, shares_by_code):
    """以日行情為基準（上市＋上櫃），缺發行股數者略過；回 (rows, skipped_count)。"""
    rows, skipped = [], 0
    for code, day in day_by_code.items():
        row = build_row(code, day, shares_by_code.get(code))
        if row is None:
            skipped += 1
        else:
            rows.append(row)
    return rows, skipped


# ---------- 大盤指數（Yahoo ^TWII / ^TWOII） ----------

def parse_yahoo_index(js):
    """Yahoo 指數報價 → 當日漲跌。

    注意：meta.chartPreviousClose 會隨 range 改變（實測同一檔在 1d/15m/60m 分別為 2385/2280/2260），
    不是昨收，因此不可用來算漲跌。改用 regularMarketChangePercent（實測與現價一致），
    昨收由現價反推：prev = last / (1 + pct/100)。
    """
    try:
        res = js["chart"]["result"][0]
        meta = res.get("meta", {})
    except (KeyError, IndexError, TypeError):
        return None
    last = to_float(meta.get("regularMarketPrice"))
    pct = to_float(meta.get("regularMarketChangePercent"))
    if last is None or last <= 0 or pct is None or pct <= -100:
        return None
    t = to_float(meta.get("regularMarketTime"))
    return {
        "last": last,
        "prev_close": last / (1.0 + pct / 100.0),
        "chg_pct": pct,
        "as_of": taipei_iso(datetime.fromtimestamp(t, tz=timezone.utc)) if t else None,
    }


# ---------- 盤中 MIS ----------

def mis_ex_ch(rows):
    """依市場組出 MIS ex_ch 參數：上市 tse_、上櫃 otc_。"""
    parts = []
    for r in rows:
        prefix = "tse_" if r["market"] == "上市" else "otc_"
        parts.append(f"{prefix}{r['symbol']}.tw")
    return "|".join(parts)


def chunk(seq, size=MIS_BATCH):
    return [seq[i:i + size] for i in range(0, len(seq), size)]


def first_price(text):
    """MIS 委買／委賣字串（如 '24.9000_24.8500_...'）→ 第一個有效價；無則 None。"""
    for part in str(text or "").split("_"):
        v = to_float(part)
        if v is not None and v > 0:
            return v
    return None


def parse_mis(msg_array):
    """MIS msgArray → {code: quote}。z 為 '-' 時 last=None；b/a 取買一／賣一。"""
    out = {}
    for m in msg_array or []:
        code = str(m.get("c", "")).strip()
        if not code:
            continue
        d = str(m.get("d", "") or "")
        out[code] = {
            "last": to_float(m.get("z")),
            "prev_close": to_float(m.get("y")),          # 今日參考昨收（即昨日收盤）
            "volume_lots": to_float(m.get("v")),         # 累計成交「張」
            "open": to_float(m.get("o")),
            "high": to_float(m.get("h")),
            "low": to_float(m.get("l")),
            "bid1": first_price(m.get("b")),
            "ask1": first_price(m.get("a")),
            "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if re.fullmatch(r"\d{8}", d) else None,
            "time": str(m.get("t", "") or "") or None,
        }
    return out


def reference_price(q):
    """無成交價時的參考價：買一賣一中價；漲停僅有買一取買一、跌停僅有賣一取賣一。"""
    bid, ask = q.get("bid1"), q.get("ask1")
    if bid and ask:
        return (bid + ask) / 2.0, "mid"
    if bid:
        return bid, "bid1"
    if ask:
        return ask, "ask1"
    return None, None


def apply_quote(base, q):
    """以當日 MIS 覆寫一檔的今日欄位。絕不沿用 base 的昨日價量：
    - 成交張數、開高低一律取 MIS 當日值（MIS 為 '-' 者設為 None）
    - 成交價 z 為 '-' 時改用參考價（price_is_ref=True）；無任何參考價則 today_valid=False，不進排名
    回傳新 dict，不修改 base。"""
    out = dict(base)
    out.update(today_valid=False, price_is_ref=False, ref_source=None, quote_time=None, price_stale=True)
    if q is None:
        out.update(quote_status="無報價回應", close=None, volume_shares=None, volume_lots=None,
                   amount=None, turnover_pct=None, mcap=None, chg_pct=None, data_date=None,
                   open=None, high=None, low=None)
        return out
    issue = base.get("issue_shares")
    lots = q.get("volume_lots")
    shares = lots * 1000.0 if (lots is not None and lots >= 0) else None
    prev = q.get("prev_close") or base.get("close")        # 昨收：MIS y 優先；不以昨日成交量價冒充
    last = q.get("last")
    if last is not None and last > 0:
        price, ref, is_ref, status = last, None, False, "mis"
    else:
        price, ref = reference_price(q)
        is_ref, status = price is not None, ("mis_ref" if price is not None else "暫無價格")
    out.update({
        "close": price,
        "prev_close": prev,
        "open": q.get("open"), "high": q.get("high"), "low": q.get("low"),
        "volume_shares": shares,
        "volume_lots": shares / 1000.0 if shares is not None else None,
        "amount": price * shares if (price is not None and shares is not None) else None,
        "amount_estimated": True,
        "turnover_pct": shares / issue * 100.0 if (shares is not None and issue) else None,
        "mcap": price * issue if (price is not None and issue) else None,
        "chg_pct": (price - prev) / prev * 100.0 if (price is not None and prev) else None,
        "price_is_ref": is_ref, "ref_source": ref,
        "price_stale": price is None,
        "quote_status": status,
        "quote_time": q.get("time"),
        "data_date": q.get("date"),
    })
    out["today_valid"] = _row_is_finite(out) and out["close"] is not None
    return out


def parse_index_mis(m):
    """MIS 指數報價（tse_t00.tw／otc_o00.tw）→ {last, prev_close, chg_pct, date, time}；無效回 None。"""
    last = to_float(m.get("z"))
    prev = to_float(m.get("y"))
    if last is None or last <= 0 or prev is None or prev <= 0:
        return None
    d = str(m.get("d", "") or "")
    return {
        "last": last, "prev_close": prev, "chg_pct": (last - prev) / prev * 100.0,
        "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if re.fullmatch(r"\d{8}", d) else None,
        "time": str(m.get("t", "") or "") or None,
    }


def parse_index_twse_official(rows, data_date):
    """證交所 openapi MI_INDEX → 指定日的加權指數 {last, prev_close, chg_pct, date, time}；找不到回 None。
    漲跌欄為 '+'/'-'，漲跌點數無正負號。"""
    for r in rows or []:
        if str(r.get("指數", "")).strip() != "發行量加權股價指數":
            continue
        if roc_to_iso(r.get("日期")) != data_date:
            return None
        last = to_float(r.get("收盤指數"))
        pts = to_float(r.get("漲跌點數"))
        sign = str(r.get("漲跌", "")).strip()
        if last is None or last <= 0 or pts is None:
            return None
        diff = -pts if sign == "-" else pts
        prev = last - diff
        if prev <= 0:
            return None
        return {"last": last, "prev_close": prev, "chg_pct": diff / prev * 100.0,
                "date": data_date, "time": "13:30:00"}
    return None


def parse_index_tpex_official(rows, data_date):
    """櫃買 openapi tpex_index（Date/Close/Change，Change 有正負號）→ 指定日的櫃買指數；找不到回 None。"""
    for r in rows or []:
        if roc_to_iso(r.get("Date")) != data_date:
            continue
        last = to_float(r.get("Close"))
        diff = to_float(r.get("Change"))
        if last is None or last <= 0 or diff is None:
            return None
        prev = last - diff
        if prev <= 0:
            return None
        return {"last": last, "prev_close": prev, "chg_pct": diff / prev * 100.0,
                "date": data_date, "time": "13:30:00"}
    return None


def pick_daily_indices(official, mis, data_date):
    """盤後：優先用官方當日收盤指數；官方缺時，MIS 日期與 data_date 相同才採用，否則 None（不顯示 0%）。"""
    out = {}
    for key in ("TAIEX", "TPEX"):
        o = (official or {}).get(key)
        m = (mis or {}).get(key)
        if o:
            out[key] = o
        elif m and m.get("date") == data_date:
            out[key] = m
        else:
            out[key] = None
    return out


def market_pulse(rows, top40):
    """市場脈動：當日符合條件家數、最高週轉率標的（以 top40 為準）。"""
    best = max(top40, key=lambda r: r["turnover_pct"]) if top40 else None
    return {
        "passed_count": len(top40),
        "up_count": sum(1 for r in top40 if r["chg_pct"] is not None and r["chg_pct"] > 0),
        "down_count": sum(1 for r in top40 if r["chg_pct"] is not None and r["chg_pct"] < 0),
        "top_turnover": {"symbol": best["symbol"], "name": best["name"], "turnover_pct": best["turnover_pct"]} if best else None,
        "universe_count": len(rows),
    }


def assert_json_safe(obj, path="$"):
    """遞迴檢查：不允許 NaN/Infinity；發佈前呼叫。"""
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(f"non-finite number at {path}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            assert_json_safe(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            assert_json_safe(v, f"{path}[{i}]")


def clean_row_out(row):
    """輸出前統一四捨五入（避免 JSON 過長），缺值保留 None。"""
    def r(v, n=4):
        return None if v is None else round(float(v), n)
    out = dict(row)
    for k in ("chg_pct", "turnover_pct", "mcap", "amount", "volume_lots"):
        out[k] = r(out.get(k), 4 if k in ("chg_pct", "turnover_pct") else 2)
    for k in ("close", "prev_close", "open", "high", "low"):
        out[k] = r(out.get(k), 4)
    return out
