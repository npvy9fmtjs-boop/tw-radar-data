"""台股中小股高週轉雷達：單元測試（pytest 或 tests/run_tests.py 皆可執行）。"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import tw_radar_core as C  # noqa: E402


def fx(name):
    with open(os.path.join(HERE, "fixtures", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def day(code_name="台泥", close=25.0, change=-0.05, vol=11_009_284, amt=274_667_550, market="上市", date="1151203"):
    return {"name": code_name, "close": close, "change": change, "open": 25.0, "high": 25.5,
            "low": 24.9, "volume_shares": vol, "amount_ntd": amt, "data_date": C.roc_to_iso(date),
            "market": market}


def shares(issue=7_523_181_742, reg="－ "):
    return {"issue_shares": issue, "foreign_reg": reg}


def mk_row(code, close=30.0, turnover=4.0, vol_lots=5000, amt=2e8, chg=1.0, issue=None, ky=False):
    """測試用列：turnover 直接指定，issue 由 vol 反推，保證公式一致。"""
    vol = vol_lots * 1000
    issue = issue or vol / (turnover / 100.0)
    row = C.build_row(code, day(f"測{code}", close=close, change=close * chg / 100 / (1 + chg / 100),
                                vol=vol, amt=amt), shares(issue=issue, reg="英屬開曼群島" if ky else "－ "))
    return row


# ---------- 代號與普通股 ----------

def test_code_regex_accepts_only_four_digit_common_stock():
    assert C.is_common_stock("1101", "台泥")
    assert C.is_common_stock("6140", "訊達")
    assert not C.is_common_stock("0050", "元大台灣50")       # ETF
    assert not C.is_common_stock("00400A", "主動國泰")       # 主動式 ETF
    assert not C.is_common_stock("2880B", "華南特")          # 特別股（字母尾碼）
    assert not C.is_common_stock("12345", "五碼")
    assert not C.is_common_stock("", "")


def test_dr_excluded_even_with_four_digit_code():
    assert not C.is_common_stock("9105", "泰金寶-DR")
    assert not C.is_common_stock("9136", "富邦台50-DR")


# ---------- KY 判斷 ----------

def test_placeholder_registration_is_not_ky():
    # 實測：TWSE/TPEx 無外國註冊時回 "－ "（全形破折號＋空白），不可判成 KY
    assert C.is_placeholder("－ ")
    assert not C.is_ky("台泥", "－ ")
    assert not C.is_ky("台泥", "")
    assert not C.is_ky("台泥", None)


def test_ky_by_name_or_real_foreign_registration():
    assert C.is_ky("智邦KY", "－ ")
    assert C.is_ky("某某ky", "－ ")  # 大小寫不敏感
    assert C.is_ky("一般名稱", "英屬開曼群島")
    assert not C.is_ky("一般名稱", "－ ")


def test_placeholder_variants_all_recognized():
    for token in ["-", "--", "－", "—", "－ ", " N/A "]:
        assert C.is_placeholder(token), token


# ---------- 日期 ----------

def test_roc_date_conversion():
    assert C.roc_to_iso("1151203") == "2026-12-03"
    assert C.roc_to_iso("115/12/03") == "2026-12-03"
    assert C.roc_to_iso("20261203") == "2026-12-03"
    assert C.roc_to_iso("1151332") is None    # 非法日期
    assert C.roc_to_iso("") is None


# ---------- 數字安全 ----------

def test_to_float_rejects_nan_inf_and_placeholders():
    assert C.to_float("nan") is None
    assert C.to_float("inf") is None
    assert C.to_float(float("nan")) is None
    assert C.to_float("-") is None
    assert C.to_float("1,234.5") == 1234.5
    assert C.to_float("+0.39") == 0.39
    assert C.to_float(True) is None


def test_build_row_returns_none_for_nan_price():
    assert C.build_row("1101", day(close=float("nan")), shares()) is None


def test_assert_json_safe_rejects_non_finite():
    try:
        C.assert_json_safe({"a": [1.0, float("inf")]})
    except ValueError:
        return
    raise AssertionError("expected ValueError")


# ---------- 公式與門檻 ----------

def test_turnover_formula_matches_real_sample_screen_all():
    # 以 screen_all.json（實測輸出）反算：1101 週轉率 = 成交股數 / 發行股數 * 100
    ref = {r["code"]: r for r in fx("screen_all")}["1101"]
    row = C.build_row("1101", day(close=ref["close"], change=ref["chg"], vol=ref["vol"], amt=ref["amt"]),
                      shares(issue=ref["shares"]))
    assert abs(row["turnover_pct"] - ref["tov"]) < 1e-9
    assert abs(row["mcap"] - ref["mcap"]) < 1e-3
    assert abs(row["chg_pct"] - ref["pct"]) < 1e-9


def test_price_band_inclusive_bounds():
    base = dict(turnover=5.0, vol_lots=5000, amt=2e8)
    r_low = mk_row("1002", close=20.0, **base)
    r_high = mk_row("1003", close=100.0, **base)
    r_out = mk_row("1004", close=19.99, **base)
    assert r_low and r_high and r_out
    assert C.PRICE_MIN <= r_low["close"] <= C.PRICE_MAX
    assert C.PRICE_MIN <= r_high["close"] <= C.PRICE_MAX
    assert not (C.PRICE_MIN <= r_out["close"] <= C.PRICE_MAX)


def test_market_cap_band():
    # 10 億下限、500 億上限（含）
    small = C.build_row("1101", day(close=20.0), shares(issue=40_000_000))     # 8 億 → 不合
    lo = C.build_row("1102", day(close=20.0), shares(issue=50_000_000))        # 10 億 → 合
    hi = C.build_row("1103", day(close=100.0), shares(issue=500_000_000))      # 500 億 → 合
    over = C.build_row("1104", day(close=100.0), shares(issue=600_000_000))    # 600 億 → 不合
    assert not C.passes(dict(small, turnover_pct=9, volume_shares=5e6, amount=2e8), C.PRIMARY)
    assert C.passes(dict(lo, turnover_pct=9, volume_shares=5e6, amount=2e8), C.PRIMARY)
    assert C.passes(dict(hi, turnover_pct=9, volume_shares=5e6, amount=2e8), C.PRIMARY)
    assert not C.passes(dict(over, turnover_pct=9, volume_shares=5e6, amount=2e8), C.PRIMARY)


def test_primary_thresholds_turnover_volume_amount():
    row = mk_row("2001", close=30.0, turnover=3.0, vol_lots=3000, amt=1e8)
    assert C.passes(row, C.PRIMARY)
    assert not C.passes(dict(row, turnover_pct=2.99), C.PRIMARY)
    assert not C.passes(dict(row, volume_shares=2_999_999), C.PRIMARY)
    assert not C.passes(dict(row, amount=9.9e7), C.PRIMARY)


def test_select_top_primary_only_when_enough():
    rows = [mk_row(f"3{i:03d}", close=30.0, turnover=3.0 + i * 0.01, vol_lots=3000, amt=1e8) for i in range(45)]
    top, fb = C.select_top(rows)
    assert len(top) == 40
    assert fb is False
    assert all(r["tier"] == "primary" for r in top)
    # 依週轉率由高到低
    assert [r["turnover_pct"] for r in top] == sorted([r["turnover_pct"] for r in top], reverse=True)


def test_select_top_fallback_fills_with_flag():
    primary = [mk_row(f"4{i:03d}", close=30.0, turnover=5.0, vol_lots=5000, amt=2e8) for i in range(10)]
    extra = [mk_row(f"5{i:03d}", close=30.0, turnover=2.0, vol_lots=1500, amt=2e8) for i in range(50)]
    top, fb = C.select_top(primary + extra)
    assert len(top) == 40
    assert fb is True
    assert sum(1 for r in top if r["tier"] == "primary") == 10
    assert all(r["tier"] == "fallback" for r in top[10:])


def test_fallback_still_enforces_price_and_market_cap():
    bad_price = mk_row("6001", close=150.0, turnover=5.0, vol_lots=5000, amt=2e8)
    assert bad_price is not None
    assert not C.passes(bad_price, C.FALLBACK)


def test_alerts_apply_price_and_market_cap_hard_conditions():
    # 規則：爆量警報也要符合 20–100 元與 10–500 億（不可出現 612 元、2,595 億等超標檔）
    expensive = mk_row("3105", close=612.0, turnover=8.0, vol_lots=20000, amt=2e9, chg=5.0, issue=50_000_000)
    huge = mk_row("9911", close=50.0, turnover=8.0, vol_lots=20000, amt=2e9, chg=5.0, issue=20_000_000_000)
    cheap = mk_row("9912", close=15.0, turnover=8.0, vol_lots=20000, amt=2e8, chg=5.0)
    good = mk_row("9913", close=50.0, turnover=8.0, vol_lots=20000, amt=2e8, chg=5.0, issue=100_000_000)
    hits = [r["symbol"] for r in C.select_alerts([expensive, huge, cheap, good])]
    assert hits == ["9913"], hits


def test_parse_index_mis_and_invalid_index():
    ok = C.parse_index_mis({"c": "t00", "z": "21000.00", "y": "20500.00", "d": "20261204", "t": "13:30:00"})
    assert abs(ok["chg_pct"] - (21000 / 20500 - 1) * 100) < 1e-9 and ok["date"] == "2026-12-04"
    assert C.parse_index_mis({"c": "o00", "z": "-", "y": "200.0"}) is None


def test_alerts_require_all_three_conditions():
    ok = mk_row("7001", close=30.0, turnover=6.0, vol_lots=12000, amt=2e8, chg=4.0)
    no_move = mk_row("7002", close=30.0, turnover=6.0, vol_lots=12000, amt=2e8, chg=1.0)
    no_vol = mk_row("7003", close=30.0, turnover=6.0, vol_lots=5000, amt=2e8, chg=4.0)
    no_turn = mk_row("7004", close=30.0, turnover=4.0, vol_lots=12000, amt=2e8, chg=4.0)
    hits = [r["symbol"] for r in C.select_alerts([ok, no_move, no_vol, no_turn])]
    assert hits == ["7001"]


def test_tier_only_on_selected_rows_and_reset_between_runs():
    primary = [mk_row(f"4{i:03d}", close=30.0, turnover=5.0, vol_lots=5000, amt=2e8) for i in range(10)]
    extra = [mk_row(f"5{i:03d}", close=30.0, turnover=2.0, vol_lots=1500, amt=2e8) for i in range(50)]
    rows = primary + extra
    top, _ = C.select_top(rows)
    chosen = {r["symbol"] for r in top}
    assert all((r["tier"] is not None) == (r["symbol"] in chosen) for r in rows)
    # 第二輪條件改變（只剩次級）：舊 tier 不得殘留
    for r in primary:
        r["turnover_pct"] = 2.0
    top2, _ = C.select_top(rows)
    assert all(r["tier"] in (None, "fallback", "primary") for r in rows)
    assert not any(r["tier"] == "primary" for r in primary if r["symbol"] not in {x["symbol"] for x in top2})


def test_ky_flag_does_not_drop_row_from_ranking():
    ky = mk_row("8001", close=30.0, turnover=5.0, vol_lots=5000, amt=2e8, ky=True)
    top, _ = C.select_top([ky])
    assert top and top[0]["is_ky"] is True


def test_universe_skips_rows_without_shares():
    day_map = {"1101": day(), "1102": day(close=32.0)}
    rows, skipped = C.build_universe(day_map, {"1101": shares()})
    assert [r["symbol"] for r in rows] == ["1101"]
    assert skipped == 1


# ---------- 來源正規化（實測樣本） ----------

def test_real_shares_samples_parse_placeholder_as_none_reg():
    twse = C.normalize_twse_shares(fx("twse_info"))
    assert twse["1101"]["issue_shares"] == 7523181742
    assert C.is_placeholder(twse["1101"]["foreign_reg"])
    tpex = C.normalize_tpex_shares(fx("tpex_info"))
    assert tpex["1240"]["issue_shares"] == 46443992
    assert not C.is_ky("茂生農經", tpex["1240"]["foreign_reg"])


def test_real_day_samples_exclude_etf_and_normalize_dates():
    twse = C.normalize_twse_day(fx("twse_day"))
    assert set(twse) == {"00400A", "00401A", "00402A"}
    rows, _ = C.build_universe(twse, {})
    assert rows == []  # ETF 全數排除
    assert twse["00400A"]["data_date"] == "2026-12-03"


# ---------- 大盤指數 ----------

def test_parse_yahoo_index_handles_missing_meta():
    assert C.parse_yahoo_index({}) is None
    assert C.parse_yahoo_index({"chart": {"result": [{"meta": {"regularMarketPrice": 20000}}]}}) is None


def test_parse_yahoo_index_uses_day_change_not_chart_previous_close():
    # 實測：chartPreviousClose 會隨 range 變動，不是昨收；應以 regularMarketChangePercent 為準
    js = {"chart": {"result": [{"meta": {"regularMarketPrice": 21000.0, "chartPreviousClose": 12345.0,
                                         "regularMarketChangePercent": 2.5,
                                         "regularMarketTime": 1796275802}}]}}
    out = C.parse_yahoo_index(js)
    assert abs(out["chg_pct"] - 2.5) < 1e-9
    assert abs(out["prev_close"] - 21000.0 / 1.025) < 1e-6


def test_real_sample_change_consistent_with_day_pct():
    # 實測 y_two_1d：price 816、regularMarketChangePercent -0.122 → 昨收約 817（而非 chartPreviousClose 的 800）
    meta = fx("y_two_1d")["chart"]["result"][0]["meta"]
    out = C.parse_yahoo_index({"chart": {"result": [{"meta": meta}]}})
    assert abs(out["prev_close"] - 817.0) < 0.5
    assert meta["chartPreviousClose"] != round(out["prev_close"])


# ---------- 盤中 MIS ----------

def test_mis_dash_uses_today_volume_and_bid_ask_reference_not_yesterday():
    # 實測 1101：z="-"（尚無成交），但 v、o/h/l、b/a 皆為當日值。
    # 必須：成交張數與開高低取當日值；價格改取買一賣一中價（price_is_ref=True），不沿用昨日收盤。
    m = fx("mis_40")["msgArray"][0]
    assert m["z"] == "-" and m["c"] == "1101"
    q = C.parse_mis([m])[m["c"]]
    assert q["last"] is None and q["bid1"] == 24.90 and q["ask1"] == 24.95
    base = mk_row("1101", close=25.0, turnover=4.0, vol_lots=5000, amt=2e8, issue=7_523_181_742)
    out = C.apply_quote(base, q)
    assert abs(out["close"] - 24.925) < 1e-9, "should be bid/ask mid"
    assert out["price_is_ref"] is True
    assert out["volume_shares"] == 190_000               # MIS v=190 張 → 190,000 股（非昨日 5,000 張）
    assert out["high"] == 25.0 and out["low"] == 24.9    # 當日高低
    assert out["today_valid"] is True
    assert out["close"] != base["close"]


def test_mis_missing_quote_is_not_valid_today_and_excluded_from_ranking():
    base = mk_row("1101", close=25.0, turnover=4.0, vol_lots=5000, amt=2e8)
    out = C.apply_quote(base, None)
    assert out["today_valid"] is False
    assert out["close"] is None and out["volume_shares"] is None and out["turnover_pct"] is None
    top, _ = C.select_top([out])
    assert top == []
    assert C.select_watch([out]) == []


def test_limit_up_and_limit_down_reference_prices():
    base = mk_row("1101", close=25.0, turnover=4.0, vol_lots=5000, amt=2e8)
    up = C.apply_quote(base, {"last": None, "bid1": 27.0, "ask1": None, "volume_lots": 100.0, "prev_close": 25.0})
    assert up["close"] == 27.0 and up["price_is_ref"] is True and up["today_valid"] is True
    dn = C.apply_quote(base, {"last": None, "bid1": None, "ask1": 23.0, "volume_lots": 100.0, "prev_close": 25.0})
    assert dn["close"] == 23.0 and dn["price_is_ref"] is True


def test_no_price_and_no_bid_ask_is_invalid():
    base = mk_row("1101", close=25.0, turnover=4.0, vol_lots=5000, amt=2e8)
    out = C.apply_quote(base, {"last": None, "bid1": None, "ask1": None, "volume_lots": 0.0, "prev_close": 25.0})
    assert out["today_valid"] is False and out["close"] is None


def test_prev_close_comes_from_mis_y_not_yesterday_volume():
    base = mk_row("1101", close=25.0, turnover=4.0, vol_lots=5000, amt=2e8)
    q = {"last": 26.0, "prev_close": 25.0, "volume_lots": 1000.0, "bid1": 25.9, "ask1": 26.1, "time": "10:00:00"}
    out = C.apply_quote(base, q)
    assert out["price_is_ref"] is False and out["quote_status"] == "mis"
    assert abs(out["chg_pct"] - 4.0) < 1e-9


def test_mis_volume_lots_converted_to_shares():
    # MIS v 為累計「張」；必須 ×1000 才能與發行股數比較
    row = mk_row("1101", close=25.0, turnover=4.0, vol_lots=5000, amt=2e8, issue=1_000_000_000)
    q = {"last": 26.0, "prev_close": 25.0, "volume_lots": 3500.0, "time": "10:00:00"}
    out = C.apply_quote(row, q)
    assert out["volume_shares"] == 3_500_000
    assert abs(out["turnover_pct"] - 0.35) < 1e-9
    assert out["amount_estimated"] is True
    assert abs(out["chg_pct"] - 4.0) < 1e-9


def test_mis_batches_max_40_and_market_prefix():
    rows = [{"symbol": f"{1000 + i}", "market": "上市" if i % 2 == 0 else "上櫃"} for i in range(85)]
    batches = C.chunk(rows)
    assert max(len(b) for b in batches) <= 40
    assert sum(len(b) for b in batches) == 85
    ex = C.mis_ex_ch(rows[:2])
    assert ex == "tse_1000.tw|otc_1001.tw"


def test_mis_parse_date_and_time():
    m = fx("mis_40")["msgArray"][0]
    q = C.parse_mis([m])[m["c"]]
    assert q["date"] == "2026-12-04" or q["date"] is None
    assert q["time"] == m["t"]
    # 日期欄位格式錯誤時不應拋例外
    assert C.parse_mis([{"c": "1", "d": "bad", "t": "09:00:00"}])["1"]["date"] is None


# ---------- 候選池 ----------

def test_watch_pool_bounded_and_sorted_by_turnover():
    rows = [mk_row(f"9{i:03d}", close=30.0, turnover=1.0 + i * 0.05, vol_lots=2000, amt=1e8) for i in range(120)]
    watch = C.select_watch(rows)
    assert len(watch) == C.WATCH_N
    assert watch[0]["turnover_pct"] >= watch[-1]["turnover_pct"]


def test_parse_index_official_twse_and_tpex():
    mi = [{"日期": "1151204", "指數": "發行量加權股價指數", "收盤指數": "40963.46", "漲跌": "-", "漲跌點數": "1,079.63"},
          {"日期": "1151204", "指數": "發行量加權股價報酬指數", "收盤指數": "94731.26", "漲跌": "-", "漲跌點數": "2,496.63"}]
    t = C.parse_index_twse_official(mi, "2026-12-04")
    assert t["date"] == "2026-12-04"
    assert abs(t["chg_pct"] - (-1079.63 / (40963.46 + 1079.63) * 100)) < 1e-9
    assert C.parse_index_twse_official(mi, "2026-12-05") is None  # 日期不符不採用
    tp = [{"Date": "20261203", "Close": "324.92", "Change": "14.00"},
          {"Date": "20261204", "Close": "317.90", "Change": "-7.02"}]
    o = C.parse_index_tpex_official(tp, "2026-12-04")
    assert abs(o["chg_pct"] - (-7.02 / 324.92 * 100)) < 1e-9
    assert C.parse_index_tpex_official(tp, "2026-12-05") is None


def test_pick_daily_indices_rejects_stale_mis():
    # 週六補跑：MIS 回 12/05 快照（漲跌≈0），官方缺 → 不採用，回 None
    mis = {"TAIEX": {"chg_pct": 0.0007, "date": "2026-12-05"}, "TPEX": {"chg_pct": 1.0, "date": "2026-12-04"}}
    out = C.pick_daily_indices({"TAIEX": None, "TPEX": None}, mis, "2026-12-04")
    assert out["TAIEX"] is None
    assert out["TPEX"]["chg_pct"] == 1.0  # MIS 日期相同才採用
    off = {"TAIEX": {"chg_pct": -2.57, "date": "2026-12-04"}, "TPEX": None}
    assert C.pick_daily_indices(off, mis, "2026-12-04")["TAIEX"]["chg_pct"] == -2.57
