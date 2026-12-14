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


class _Patched:
    """不靠 pytest 的 monkeypatch（run_tests.py 也能跑）：暫換 http_json、fetch_indices 與環境變數。"""
    def __init__(self, twse_date, tpex_date, summary=None):
        self.args, self.summary = (twse_date, tpex_date), summary

    def __enter__(self):
        self.saved = (B.http_json, B.fetch_indices, os.environ.get("GITHUB_STEP_SUMMARY"))
        B.http_json, B.fetch_indices = _fake_http(*self.args), (lambda: {})
        if self.summary:
            os.environ["GITHUB_STEP_SUMMARY"] = self.summary
        else:
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
        return self

    def __exit__(self, *exc):
        B.http_json, B.fetch_indices, env = self.saved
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
