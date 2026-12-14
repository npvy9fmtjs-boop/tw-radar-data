"""端到端離線測試：以 mock 取代 HTTP，驗證 daily → intraday 的輸出結構與數字安全。"""
import json
import math
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build_tw_radar as B  # noqa: E402
import tw_radar_core as C  # noqa: E402


def _synthetic_day_rows():
    """上市 60 檔高週轉 + 1 檔 KY + 1 檔 DR + 1 檔 ETF；上櫃 1 檔。"""
    twse, shares = [], []
    for i in range(60):
        code = f"2{i:03d}"
        twse.append({"Date": "1151203", "Code": code, "Name": f"測試{i}", "TradeVolume": str(6_000_000 + i * 10000),
                     "TradeValue": str(int(40e6 * 6 + i * 1e5)), "OpeningPrice": "30", "HighestPrice": "32",
                     "LowestPrice": "29", "ClosingPrice": "31", "Change": "1.00"})
        shares.append({"公司代號": code, "已發行普通股數或TDR原股發行股數": str(200_000_000), "外國企業註冊地國": "－ "})
    # KY（以名稱判斷）
    twse.append({"Date": "1151203", "Code": "3001", "Name": "測試KY", "TradeVolume": "9000000", "TradeValue": "300000000",
                 "OpeningPrice": "30", "HighestPrice": "31", "LowestPrice": "29", "ClosingPrice": "30", "Change": "0.50"})
    shares.append({"公司代號": "3001", "已發行普通股數或TDR原股發行股數": "200000000", "外國企業註冊地國": "－ "})
    # DR：應排除
    twse.append({"Date": "1151203", "Code": "9105", "Name": "泰金寶-DR", "TradeVolume": "9000000", "TradeValue": "300000000",
                 "OpeningPrice": "30", "HighestPrice": "31", "LowestPrice": "29", "ClosingPrice": "30", "Change": "0.50"})
    shares.append({"公司代號": "9105", "已發行普通股數或TDR原股發行股數": "200000000", "外國企業註冊地國": "－ "})
    # ETF：應排除
    twse.append({"Date": "1151203", "Code": "0050", "Name": "元大台灣50", "TradeVolume": "9000000", "TradeValue": "3e8",
                 "OpeningPrice": "30", "HighestPrice": "31", "LowestPrice": "29", "ClosingPrice": "30", "Change": "0.5"})
    tpex = [{"Date": "1151203", "SecuritiesCompanyCode": "6140", "CompanyName": "訊達", "Close": "34.80",
             "Change": "+3.15", "Open": "32.15", "High": "34.80", "Low": "31.65", "TradingShares": "30000000",
             "TransactionAmount": "1000000000"}]
    tpex_sh = [{"SecuritiesCompanyCode": "6140", "IssueShares": "300000000", "Registration": "－ "}]
    return twse, shares, tpex, tpex_sh


def _index_msgs():
    """MIS 指數：tse_t00.tw（加權）、otc_o00.tw（櫃買）。"""
    return {"msgArray": [
        {"c": "t00", "z": "21000.00", "y": "20500.00", "d": "20261203", "t": "13:30:00"},
        {"c": "o00", "z": "200.00", "y": "201.00", "d": "20261203", "t": "13:30:00"},
    ]}


def _fake_http(urls_to_payload):
    def fake(url, headers=None):
        for key, payload in urls_to_payload:
            if key in url:
                if isinstance(payload, Exception):
                    raise payload
                return payload
        raise RuntimeError("unexpected url " + url)
    return fake


def _assert_clean_json(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert "NaN" not in text and "Infinity" not in text
    return json.loads(text)


def test_daily_then_intraday_end_to_end():
    twse, twse_sh, tpex, tpex_sh = _synthetic_day_rows()
    # 指數漲跌以 regularMarketChangePercent 為準（與實測 Yahoo 回應一致）
    idx_msgs = _index_msgs()
    fake = _fake_http([
        ("STOCK_DAY_ALL", twse), ("tpex_mainboard_daily_close_quotes", tpex),
        ("t187ap03_L", twse_sh), ("mopsfin_t187ap03_O", tpex_sh),
        ("getStockInfo", idx_msgs),
    ])
    orig = B.http_json
    B.http_json = fake
    try:
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "tw_radar.json")
            payload = B.run_daily(out)
            saved = _assert_clean_json(out)
            assert saved["mode"] == "daily"
            assert saved["data_date"] == "2026-12-03"
            assert saved["is_live"] is False
            codes = {r["symbol"] for r in saved["watch"]}
            assert "9105" not in codes and "0050" not in codes      # DR、ETF 排除
            ky = [r for r in saved["watch"] if r["symbol"] == "3001"]
            assert ky and ky[0]["is_ky"] is True
            assert all(r["is_ky"] is False for r in saved["watch"] if r["symbol"] != "3001")
            # 主條件不足 40 檔 → 次級補齊並標註
            # 合成資料：上市 60 檔一般股 + 上市 KY 1 檔 + 上櫃 6140 1 檔 = 62 檔通過主條件；
            # ETF 0050（無發行股數）與 DR 9105（名稱排除）共 2 檔被略過
            assert saved["counts"]["universe"] == 62
            assert saved["counts"]["passed_primary"] == 62      # 全市場通過主條件（不受 40 檔上限影響）
            assert saved["counts"]["top40"] == 40
            assert saved["fallback_tier"] is False
            assert len(saved["top40"]) <= 40
            assert saved["market"]["TAIEX"]["chg_pct"] > 0
            assert saved["market"]["TPEX"]["chg_pct"] < 0
            # 盤中：2000 無成交但有買賣價（應以參考價計入，不沿用昨日）；2001 有成交價
            mis_ok = {"msgArray": _index_msgs()["msgArray"] + [
                {"c": "2000", "z": "-", "y": "31.0000", "v": "0", "o": "-", "h": "-", "l": "-",
                 "b": "30.9000_30.8500_", "a": "31.1000_31.1500_", "d": "20261203", "t": "09:01:00"},
                {"c": "2001", "z": "32.0000", "y": "31.0000", "v": "1500", "o": "31.5", "h": "32.5", "l": "31.2",
                 "b": "31.9000_", "a": "32.1000_", "d": "20261203", "t": "10:00:00"},
            ]}
            B.http_json = _fake_http([("getStockInfo", mis_ok)])
            B.run_intraday(out)
            saved2 = _assert_clean_json(out)
            assert saved2["mode"] == "intraday"
            row2000 = next(r for r in saved2["watch"] if r["symbol"] == "2000")
            assert row2000["price_is_ref"] is True
            assert abs(row2000["close"] - 31.0) < 1e-9            # 買一賣一中價 (30.90+31.10)/2
            assert row2000["volume_shares"] == 0
            row2001 = next(r for r in saved2["watch"] if r["symbol"] == "2001")
            assert row2001["price_is_ref"] is False and row2001["close"] == 32.0
            assert row2001["volume_shares"] == 1_500_000
            # 沒有當日有效價量者不得進入排名
            assert all(r["symbol"] != "2001" or r["today_valid"] for r in saved2["watch"])
            assert all(r["today_valid"] for r in saved2["top40"])
            assert saved2["pool"] == saved["pool"]                # 候選池基底不被盤中覆寫
    finally:
        B.http_json = orig


def test_daily_refuses_inconsistent_dates():
    twse, twse_sh, tpex, tpex_sh = _synthetic_day_rows()
    tpex[0]["Date"] = "1151204"  # 日期不一致
    orig = B.http_json
    B.http_json = _fake_http([("STOCK_DAY_ALL", twse), ("tpex_mainboard_daily_close_quotes", tpex),
                              ("t187ap03_L", twse_sh), ("mopsfin_t187ap03_O", tpex_sh),
                              ("%5ETWII", RuntimeError("x")), ("%5ETWOII", RuntimeError("x"))])
    try:
        with tempfile.TemporaryDirectory() as d:
            try:
                B.run_daily(os.path.join(d, "x.json"))
            except RuntimeError as e:
                assert "日期不一致" in str(e)
                return
            raise AssertionError("expected RuntimeError")
    finally:
        B.http_json = orig


def test_intraday_all_batches_fail_keeps_previous_file():
    twse, twse_sh, tpex, tpex_sh = _synthetic_day_rows()
    orig = B.http_json
    B.http_json = _fake_http([("STOCK_DAY_ALL", twse), ("tpex_mainboard_daily_close_quotes", tpex),
                              ("t187ap03_L", twse_sh), ("mopsfin_t187ap03_O", tpex_sh),
                              ("%5ETWII", RuntimeError("x")), ("%5ETWOII", RuntimeError("x"))])
    try:
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "tw_radar.json")
            B.run_daily(out)
            before = _assert_clean_json(out)["top40"]
            B.http_json = _fake_http([("getStockInfo", RuntimeError("TLS reset"))])
            B.run_intraday(out)
            after = _assert_clean_json(out)
            assert after["top40"] == before
            assert after["status"] == "partial"
            assert after["sources"]["mis_batch_errors"]
    finally:
        B.http_json = orig
