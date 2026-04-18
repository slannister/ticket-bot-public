#!/usr/bin/env python3
"""
CLI 驅動的 Ralph Loop 驗證腳本。

驗證目標：
1. `ticket-bot run --dry-run` 在每一輪都通過登入 gate（log 含 AUTH_READY）
2. 任一輪出現「登入未完成，run 已中止」即判定失敗

用法：
    .venv/bin/python scripts/diagnostics/test_login_persistence.py --rounds 3 --event ph1
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def _run_cmd(cmd: list[str], *, interactive: bool = False) -> tuple[int, str]:
    if interactive:
        completed = subprocess.run(cmd, text=True)
        return completed.returncode, ""
    completed = subprocess.run(cmd, text=True, capture_output=True)
    merged = f"{completed.stdout}\n{completed.stderr}".strip()
    return completed.returncode, merged


def _contains_auth_ready(output: str) -> bool:
    return "AUTH_READY" in output


def _contains_login_gate_fail(output: str) -> bool:
    return "登入未完成，run 已中止" in output or "LoginRequiredError" in output


def main() -> int:
    parser = argparse.ArgumentParser(description="Ralph Loop: login persistence via CLI")
    parser.add_argument("--rounds", type=int, default=3, help="驗證輪數（預設 3）")
    parser.add_argument("--config", default="config.yaml", help="設定檔路徑")
    parser.add_argument("--event", default="", help="活動名稱（部分比對）")
    parser.add_argument("--skip-login", action="store_true", help="略過首輪 ticket-bot login")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    python_bin = repo_root / ".venv" / "bin" / "python"
    if not python_bin.exists():
        print("找不到 .venv/bin/python，請先建立虛擬環境", file=sys.stderr)
        return 2

    base_cmd = [
        str(python_bin),
        "-m",
        "ticket_bot",
        "--config",
        args.config,
    ]

    if not args.skip_login:
        print("== 首輪手動登入 ==")
        login_cmd = base_cmd + ["login", "--platform", "tixcraft"]
        code, _ = _run_cmd(login_cmd, interactive=True)
        if code != 0:
            print(f"login 指令失敗，exit={code}", file=sys.stderr)
            return code

    results: list[bool] = []
    for idx in range(1, args.rounds + 1):
        run_cmd = base_cmd + ["run", "--dry-run"]
        if args.event:
            run_cmd += ["--event", args.event]

        print(f"== Ralph Loop round {idx}/{args.rounds} ==")
        code, output = _run_cmd(run_cmd, interactive=False)
        passed = code == 0 and _contains_auth_ready(output) and not _contains_login_gate_fail(output)
        results.append(passed)

        if passed:
            print(f"[round {idx}] PASS")
        else:
            print(f"[round {idx}] FAIL (exit={code})")
            print(output[-1200:])

    all_passed = all(results)
    print("== Summary ==")
    for idx, passed in enumerate(results, start=1):
        print(f"round {idx}: {'PASS' if passed else 'FAIL'}")
    print("result:", "PASS" if all_passed else "FAIL")
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
