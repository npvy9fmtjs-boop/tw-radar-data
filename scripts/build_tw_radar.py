"""台股中小股高週轉雷達：掃描腳本（由 GitHub Actions 排程執行）。

用法：
  python scripts/build_tw_radar.py --mode daily    # 收盤後全市場掃描，建立候選池
  python scripts/build_tw_radar.py --mode intraday # 盤中以 MIS 更新候選池（需先有 daily 輸出）

輸出：dashboard/data/tw_radar.json（原子寫入；任何來源失敗時保留上一版，不寫入半成品）。
全程零 API Key。網路錯誤與 TLS 斷線自動重試 3 次。
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tw_radar_core as C  # noqa: E402

URLS = {
    "twse_day": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
    # 同一份表的官網 CSV：openapi 常延遲到隔天（2026-12-14 21:35 openapi 仍是 12-11、官網已是 12-14）
    "twse_day_csv": "https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=open_data",
    "twse_shares": "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
    "tpex_day": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
    "tpex_shares": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
    "mis": "https://mis.twse.com.tw/stock/api/getStockInfo.jsp",
    # 盤後官方收盤指數（MIS 在週末／補跑時回的是隔日快照，漲跌會變 0%）
    "twse_index": "https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX",
    "tpex_index": "https://www.tpex.org.tw/openapi/v1/tpex_index",
}
# 大盤指數一律走 MIS（Yahoo ^TWOII 無資料，已實測）：加權 tse_t00.tw、櫃買 otc_o00.tw
INDEX_EX_CH = "tse_t00.tw|otc_o00.tw"
INDEX_CODE = {"t00": "TAIEX", "o00": "TPEX"}
UA = {"User-Agent": "Mozilla/5.0 (compatible; tw-radar/1.0)", "Accept": "application/json"}
TIMEOUT = 20
RETRIES = 3


def http_json(url, headers=None):
    last = None
    for attempt in range(RETRIES):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception as e:  # 含 TLS 斷線、逾時、非 JSON
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed after {RETRIES} tries: {url[:80]} ({last})")


def http_text(url, headers=None):
    last = None
    for attempt in range(RETRIES):
        try:
            req = urllib.request.Request(url, headers={**UA, "Accept": "text/csv,*/*", **(headers or {})})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
                return res.read().decode("utf-8-sig")
        except Exception as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed after {RETRIES} tries: {url[:80]} ({last})")


def _dates(day):
    return {d["data_date"] for d in day.values() if d.get("data_date")}


def mis_query(ex_ch):
    url = URLS["mis"] + "?" + urllib.parse.urlencode({"ex_ch": ex_ch, "json": "1", "delay": "0"})
    return http_json(url, headers={"Referer": "https://mis.twse.com.tw/stock/index.jsp"}).get("msgArray", [])


def fetch_indices():
    """回傳 {TAIEX: {...}|None, TPEX: {...}|None}；單一指數失敗不影響主掃描。"""
    out = {"TAIEX": None, "TPEX": None}
    try:
        for m in mis_query(INDEX_EX_CH):
            key = INDEX_CODE.get(str(m.get("c", "")))
            if key:
                out[key] = C.parse_index_mis(m)
    except Exception:
        pass
    return out


def fetch_official_indices(data_date):
    """官方盤後指數；單一來源失敗不影響主掃描。"""
    out = {"TAIEX": None, "TPEX": None}
    try:
        out["TAIEX"] = C.parse_index_twse_official(http_json(URLS["twse_index"]), data_date)
    except Exception:
        pass
    try:
        out["TPEX"] = C.parse_index_tpex_official(http_json(URLS["tpex_index"]), data_date)
    except Exception:
        pass
    return out


def fetch_daily():
    """回傳 (day, shares, idx, dates, breakdown, 上市來源網址)。
    上市 openapi 的日期落後上櫃時，改抓官網 CSV；官網日期必須「單一且等於上櫃最新日」才採用，否則維持原狀讓日期檢查擋下。"""
    twse = C.normalize_twse_day(http_json(URLS["twse_day"]))
    tpex = C.normalize_tpex_day(http_json(URLS["tpex_day"]))
    twse_src = URLS["twse_day"]
    tw_d, tp_d = _dates(twse), _dates(tpex)
    if tp_d and tw_d != tp_d and (not tw_d or max(tw_d) < max(tp_d)):
        try:
            alt = C.normalize_twse_day(C.parse_twse_day_csv(http_text(URLS["twse_day_csv"])))
        except Exception as e:
            alt = {}
            print(f"tw_radar: 官網 CSV 備援失敗（{e}）")
        # 每一列都要有日期且等於上櫃最新日（解析不出日期的列也算不合格，不能被 _dates 忽略）
        if alt and all(r.get("data_date") == max(tp_d) for r in alt.values()):
            print(f"tw_radar: 上市 openapi 日期 {sorted(tw_d)} 落後，改用官網 CSV（{max(tp_d)}，{len(alt)} 筆）")
            twse, twse_src = alt, URLS["twse_day_csv"]
        else:
            print(f"tw_radar: 官網 CSV 日期 {sorted(_dates(alt))} 不等於上櫃 {max(tp_d)}，不採用")
    twse_sh = http_json(URLS["twse_shares"])
    tpex_sh = http_json(URLS["tpex_shares"])
    day = {**twse, **tpex}
    shares = {**C.normalize_twse_shares(twse_sh), **C.normalize_tpex_shares(tpex_sh)}
    return day, shares, fetch_indices(), _dates(day), C.date_breakdown(day), twse_src


def write_step_summary(text):
    """有 GITHUB_STEP_SUMMARY 才寫（Actions 的執行摘要頁看得到）；寫不了不影響主流程。"""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"### tw_radar\n\n{text}\n")
    except OSError:
        pass


def write_atomic(path, payload):
    C.assert_json_safe(payload)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    os.replace(tmp, path)


def payload_for(rows, idx, mode, data_date, is_live, quote_time, sources, status, pool=None):
    """rows：用於排名的列（盤中需已套用 MIS）；pool：每日候選池基底（盤中沿用，不被覆寫）。
    排名、警報皆只取當日有效且符合硬條件的列。"""
    top40, fallback = C.select_top(rows)
    alerts = C.select_alerts(rows)
    watch = C.select_watch(rows)
    passed_primary = sum(1 for r in rows if C.passes(r, C.PRIMARY))
    passed_fallback = sum(1 for r in rows if C.passes(r, C.FALLBACK))
    if pool is None:
        pool = watch
    return {
        "schema_version": C.SCHEMA_VERSION,
        "mode": mode,
        "generated_at": C.taipei_iso(datetime.now(C.TPE)),
        "data_date": data_date,
        "is_live": is_live,
        "quote_time": quote_time,
        "fallback_tier": fallback,
        "status": status,
        "counts": {"universe": len(rows), "passed_primary": passed_primary,
                   "passed_fallback": passed_fallback, "top40": len(top40)},
        "market": {"TAIEX": idx.get("TAIEX"), "TPEX": idx.get("TPEX"),
                   "pulse": C.market_pulse(rows, top40)},
        "top40": [C.clean_row_out(r) for r in top40],
        "alerts": [C.clean_row_out(r) for r in alerts],
        "watch": [C.clean_row_out(r) for r in watch],
        "pool": [C.clean_row_out(r) for r in pool],
        "sources": sources,
    }


def run_daily(out):
    day, shares, idx, dates, breakdown, twse_src = fetch_daily()
    detail = C.format_date_breakdown(breakdown)
    print(f"tw_radar: 來源日期 {detail}")
    if len(dates) != 1:
        msg = f"來源日期不一致或缺漏：{sorted(dates)}；{detail}"
        write_step_summary(msg)
        raise RuntimeError(msg)
    data_date = dates.pop()
    idx = C.pick_daily_indices(fetch_official_indices(data_date), idx, data_date)
    rows, skipped = C.build_universe(day, shares)
    if not rows:
        raise RuntimeError("全市場解析結果為空，拒絕覆寫")
    sources = {"twse_day": twse_src, "tpex_day": URLS["tpex_day"],
               "twse_shares": URLS["twse_shares"], "tpex_shares": URLS["tpex_shares"],
               "skipped_no_shares_or_invalid": skipped}
    payload = payload_for(rows, idx, "daily", data_date, False, None, sources, "ok")
    # pool 固定為收盤候選池，盤中每次都以它為基底重算，避免昨日數字被當成今日
    write_atomic(out, payload)
    return payload


def run_intraday(out):
    if not os.path.exists(out):
        raise RuntimeError("找不到 daily 輸出，請先執行 --mode daily")
    with open(out, encoding="utf-8") as f:
        prev = json.load(f)
    pool = prev.get("pool") or []
    if not pool:
        raise RuntimeError("daily 輸出沒有候選池（pool）")
    quotes, batch_errors = {}, []
    for batch in C.chunk(pool, C.MIS_BATCH):
        try:
            quotes.update(C.parse_mis(mis_query(C.mis_ex_ch(batch))))
        except Exception as e:
            batch_errors.append(str(e)[:120])
    if not quotes:
        # 全部批次失敗或休市：保留前一版排名，只更新嘗試時間與錯誤資訊
        prev["sources"] = {**prev.get("sources", {}), "mis_batch_errors": batch_errors}
        prev["generated_at"] = C.taipei_iso(datetime.now(C.TPE))
        prev["status"] = "partial"
        write_atomic(out, prev)
        return prev
    updated = [C.apply_quote(r, quotes.get(r["symbol"])) for r in pool]
    # 指數與當日日期：以 MIS 為準（不沿用昨日）
    idx = fetch_indices()
    dates = [r["data_date"] for r in updated if r.get("data_date")]
    data_date = max(set(dates), key=dates.count) if dates else None
    if data_date is None:
        data_date = prev.get("data_date")
    date_changed = data_date != prev.get("data_date")
    quote_times = sorted({r["quote_time"] for r in updated if r.get("quote_time")})
    quote_time = quote_times[-1] if quote_times else None
    invalid = sum(1 for r in updated if not r.get("today_valid"))
    refs = sum(1 for r in updated if r.get("price_is_ref"))
    status = "ok" if not batch_errors and invalid == 0 else "partial"
    sources = {**prev.get("sources", {}), "mis_batches": len(C.chunk(pool, C.MIS_BATCH)),
               "mis_batch_errors": batch_errors, "rows_not_valid_today": invalid,
               "rows_using_reference_price": refs, "date_changed_vs_daily": date_changed}
    payload = payload_for(updated, idx, "intraday", data_date, True, quote_time, sources, status, pool=pool)
    payload["pool"] = prev["pool"]          # 池本身不變，只更新排名欄位
    write_atomic(out, payload)
    return payload


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["daily", "intraday"], required=True)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "dashboard", "data", "tw_radar.json"))
    args = ap.parse_args(argv)
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    try:
        payload = run_daily(out) if args.mode == "daily" else run_intraday(out)
    except Exception as e:
        print(f"tw_radar: {e}", file=sys.stderr)
        return 1
    print(f"tw_radar: mode={payload['mode']} data_date={payload['data_date']} top40={len(payload['top40'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
