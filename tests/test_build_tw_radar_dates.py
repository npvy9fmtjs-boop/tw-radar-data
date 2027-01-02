"""tw-radar daily：來源日期不一致時要失敗、不覆寫，而且訊息寫出兩邊各自的日期與筆數。"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build_tw_radar as B  # noqa: E402
import tw_radar_core as C  # noqa: E402


def twse_rows(date, n=2):
    return [{"Code": f"{1101 + i}", "Name": f"上市{i}", "ClosingPrice": "30", "Change": "0.5",
             "OpeningPrice": "29", "HighestPrice": "31", "LowestPrice": "29", "TradeVolume": "5000000",
             "TradeValue": "150000000", "Date": date} for i in range(n)]


def tpex_rows(date, n=3):
    return [{"SecuritiesCompanyCode": f"{6400 + i}", "CompanyName": f"上櫃{i}", "Close": "40", "Change": "1",
             "Open": "39", "High": "41", "Low": "39", "TradingShares": "4000000",
             "TransactionAmount": "160000000", "Date": date} for i in range(n)]


def test_date_breakdown_counts_per_market():
    day = {**C.normalize_twse_day(twse_rows("1151210")), **C.normalize_tpex_day(tpex_rows("1151211"))}
    bd = C.date_breakdown(day)
    assert bd == {"上市": {"2026-12-10": 2}, "上櫃": {"2026-12-11": 3}}
    assert C.format_date_breakdown(bd) == "上市={2026-12-10:2} 上櫃={2026-12-11:3}"


def test_date_breakdown_missing_date_and_empty():
    day = C.normalize_twse_day([{**twse_rows("1151211", 1)[0], "Date": ""}])
    assert C.date_breakdown(day) == {"上市": {"缺日期": 1}}
    assert C.format_date_breakdown({}) == "兩邊都沒有資料"


def _fake_http(twse_date, tpex_date):
    def fake(url, headers=None):
        if url == B.URLS["twse_day"]:
            return twse_rows(twse_date)
        if url == B.URLS["tpex_day"]:
            return tpex_rows(tpex_date)
        return []
    return fake


def twse_csv(date, n=2, bom=True):
    """證交所官網 STOCK_DAY_ALL 的 CSV（和 openapi 同欄位，中文表頭；尾端可能有說明列）。"""
    head = "日期,證券代號,證券名稱,成交股數,成交金額,開盤價,最高價,最低價,收盤價,漲跌價差,成交筆數"
    rows = [f'"{date}","{1101 + i}","上市{i}","5000000","150000000","29","31","29","30","0.5000","100"'
            for i in range(n)]
    return ("\ufeff" if bom else "") + "\n".join([head] + rows + ['"說明：本資料由證交所提供"', ""])


def _fake_text(csv_date):
    calls = []

    def fake(url, headers=None):
        calls.append(url)
        if csv_date is None:
            raise RuntimeError("fetch failed")
        return twse_csv(csv_date)
    fake.calls = calls
    return fake


class _Patched:
    """不靠 pytest 的 monkeypatch（run_tests.py 也能跑）：暫換 http_json、http_text、fetch_indices 與環境變數。
    csv_date=None：官網備援抓取失敗。"""
    def __init__(self, twse_date, tpex_date, summary=None, csv_date=None):
        self.args, self.summary = (twse_date, tpex_date), summary
        self.text = _fake_text(csv_date)

    def __enter__(self):
        self.saved = (B.http_json, B.http_text, B.fetch_indices, os.environ.get("GITHUB_STEP_SUMMARY"))
        B.http_json, B.http_text, B.fetch_indices = _fake_http(*self.args), self.text, (lambda: {})
        if self.summary:
            os.environ["GITHUB_STEP_SUMMARY"] = self.summary
        else:
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
        return self

    def __exit__(self, *exc):
        B.http_json, B.http_text, B.fetch_indices, env = self.saved
        if env is None:
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
        else:
            os.environ["GITHUB_STEP_SUMMARY"] = env
        return False


def _run_expect_error(out):
    try:
        B.run_daily(out)
    except RuntimeError as e:
        return str(e)
    raise AssertionError("run_daily 應該丟 RuntimeError")


def test_run_daily_mismatch_fails_names_both_sides_and_keeps_old_file():
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "tw_radar.json")
        with open(out, "w", encoding="utf-8") as f:
            f.write('{"old": true}')
        summary = os.path.join(d, "summary.md")
        with _Patched("1151210", "1151211", summary):
            msg = _run_expect_error(out)
        assert "上市={2026-12-10:2}" in msg and "上櫃={2026-12-11:3}" in msg, msg
        with open(out, encoding="utf-8") as f:
            assert json.load(f) == {"old": True}   # 不覆寫
        with open(summary, encoding="utf-8") as f:
            assert "上市={2026-12-10:2}" in f.read()


def test_run_daily_same_date_passes_the_date_check():
    with tempfile.TemporaryDirectory() as d, _Patched("1151211", "1151211"):
        # 日期一致就會往下走；假資料沒有股本，最後會因「全市場解析結果為空」停下 → 證明日期檢查已通過
        msg = _run_expect_error(os.path.join(d, "x.json"))
    assert "來源日期不一致" not in msg
    assert "全市場解析結果為空" in msg, msg


def test_parse_twse_day_csv_maps_headers_skips_notes_and_bom():
    rows = C.parse_twse_day_csv(twse_csv("1151214", n=3))
    assert len(rows) == 3
    assert rows[0]["Date"] == "1151214" and rows[0]["Code"] == "1101" and rows[0]["ClosingPrice"] == "30"
    day = C.normalize_twse_day(rows)
    assert day["1101"]["data_date"] == "2026-12-14" and day["1101"]["volume_shares"] == 5000000
    assert C.parse_twse_day_csv(twse_csv("1151214", bom=False)) == C.parse_twse_day_csv(twse_csv("1151214"))


def test_parse_twse_day_csv_rejects_unknown_header():
    assert C.parse_twse_day_csv("a,b,c\n1,2,3\n") == []
    assert C.parse_twse_day_csv("") == []


def test_openapi_stale_uses_official_csv_when_it_matches_tpex():
    with _Patched("1151211", "1151214", csv_date="1151214") as p:
        day, _sh, _idx, dates, bd, src = B.fetch_daily()
    assert dates == {"2026-12-14"}, bd
    assert src == B.URLS["twse_day_csv"] and p.text.calls == [B.URLS["twse_day_csv"]]
    assert bd["上市"] == {"2026-12-14": 2}


def test_openapi_fresh_does_not_touch_csv():
    with _Patched("1151214", "1151214", csv_date="1151214") as p:
        *_rest, src = B.fetch_daily()
    assert src == B.URLS["twse_day"] and p.text.calls == []


def test_csv_also_stale_still_fails_and_keeps_old_file():
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "tw_radar.json")
        with open(out, "w", encoding="utf-8") as f:
            f.write('{"old": true}')
        with _Patched("1151211", "1151214", csv_date="1151211"):
            msg = _run_expect_error(out)
        assert "來源日期不一致" in msg and "上市={2026-12-11:2}" in msg, msg
        with open(out, encoding="utf-8") as f:
            assert json.load(f) == {"old": True}


def test_csv_newer_than_tpex_is_not_used():
    # 官網比櫃買還新也不採用（只拿來補上市落後），日期檢查照樣擋
    with _Patched("1151211", "1151214", csv_date="1151215"):
        *_rest, dates, _bd, src = B.fetch_daily()
    assert src == B.URLS["twse_day"] and dates == {"2026-12-11", "2026-12-14"}


def test_csv_fetch_error_falls_back_to_original_mismatch():
    with tempfile.TemporaryDirectory() as d, _Patched("1151211", "1151214", csv_date=None):
        msg = _run_expect_error(os.path.join(d, "x.json"))
    assert "來源日期不一致" in msg, msg


def test_run_daily_with_csv_passes_the_date_check():
    with tempfile.TemporaryDirectory() as d, _Patched("1151211", "1151214", csv_date="1151214"):
        msg = _run_expect_error(os.path.join(d, "x.json"))
    assert "來源日期不一致" not in msg and "全市場解析結果為空" in msg, msg


def test_openapi_newer_than_tpex_does_not_touch_csv():
    with _Patched("1151215", "1151214", csv_date="1151214") as p:
        *_rest, src = B.fetch_daily()
    assert src == B.URLS["twse_day"] and p.text.calls == []


def test_csv_with_unparseable_date_row_is_not_used():
    # Codex 審查：1151332 是 7 碼但不是合法日期，正規化成 None；不能因為 _dates 忽略它就放行
    bad = twse_csv("1151214") .replace('"1151214","1102"', '"1151332","1102"')

    def fake(url, headers=None):
        fake.calls.append(url)
        return bad
    fake.calls = []
    with _Patched("1151211", "1151214", csv_date="1151214") as p:
        B.http_text = fake
        *_rest, dates, _bd, src = B.fetch_daily()
    assert fake.calls and src == B.URLS["twse_day"] and dates == {"2026-12-11", "2026-12-14"}
