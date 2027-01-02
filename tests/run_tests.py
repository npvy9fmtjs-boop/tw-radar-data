"""無 pytest 環境的備用執行器：python tests/run_tests.py
執行 Python 單元測試與離線端到端測試；任一失敗即非零結束（供 CI 作為發佈閘門）。
pytest 可用時請直接執行 pytest tests/。"""
import importlib.util
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))


def run_module(filename):
    spec = importlib.util.spec_from_file_location(filename, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ok = fail = 0
    for name in sorted(n for n in dir(mod) if n.startswith("test_")):
        try:
            getattr(mod, name)()
            ok += 1
        except Exception:
            fail += 1
            print(f"FAIL {filename}::{name}")
            traceback.print_exc()
    print(f"{filename}: passed={ok} failed={fail}")
    return fail


if __name__ == "__main__":
    total_fail = (run_module("test_tw_radar_core.py") + run_module("test_pipeline_offline.py")
                  + run_module("test_build_tw_radar_dates.py"))
    sys.exit(1 if total_fail else 0)
