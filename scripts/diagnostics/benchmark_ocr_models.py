"""比較 OCR 模型：ddddocr / clova_trba / gemma_e2b_hf（每個模型跑 N 次）"""

from __future__ import annotations

import argparse
import asyncio
import csv
import statistics
import time
from pathlib import Path

from playwright.async_api import Page, async_playwright

from ticket_bot.captcha.solver import CaptchaSolver
from ticket_bot.config import CaptchaConfig, load_config

SITE = "https://ticket-training.onrender.com"


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    sorted_values = sorted(values)
    idx = min(len(sorted_values) - 1, int(round((len(sorted_values) - 1) * 0.95)))
    return float(sorted_values[idx])


def _build_solver(base: CaptchaConfig, engine: str) -> CaptchaSolver:
    raw = dict(base.__dict__)
    raw["engine"] = engine
    raw["preprocess"] = False

    # 比較基準固定成「純 ddddocr」
    if engine == "ddddocr":
        raw["custom_model_path"] = ""
        raw["custom_charset_path"] = ""

    return CaptchaSolver(CaptchaConfig(**raw))


async def _fetch_sample(page: Page) -> tuple[bytes, str]:
    await page.goto(f"{SITE}/progress", wait_until="domcontentloaded")
    clicked = await page.evaluate(
        """
        () => {
            const els = document.querySelectorAll('[onclick*="goToChecking"]');
            if (els.length > 0) { els[0].click(); return true; }
            return false;
        }
        """
    )
    if not clicked:
        await page.goto(
            f"{SITE}/checking?seat=特A區&price=6880&color=%23e29bb9",
            wait_until="domcontentloaded",
        )
    else:
        await page.wait_for_url("**/checking**", timeout=10000)

    await page.wait_for_load_state("domcontentloaded")
    await page.wait_for_timeout(200)

    answer = await page.evaluate(
        """() => document.getElementById('captcha-image')?.dataset?.answer || ''"""
    )
    src = await page.evaluate(
        """() => document.getElementById('captcha-image')?.src || null"""
    )
    if not src:
        raise RuntimeError("找不到 captcha 圖片 src")

    resp = await page.request.get(src)
    if not resp.ok:
        raise RuntimeError(f"captcha 圖片下載失敗: {resp.status}")
    img_bytes = await resp.body()
    return img_bytes, (answer or "").strip().lower()


async def main():
    parser = argparse.ArgumentParser(description="OCR 模型比較")
    parser.add_argument("--config", default="config.yaml", help="設定檔路徑")
    parser.add_argument("--rounds", type=int, default=5, help="每個模型測試次數")
    parser.add_argument(
        "--output",
        default="scripts/diagnostics/ocr_model_comparison.csv",
        help="輸出 CSV 路徑",
    )
    parser.add_argument("--headed", action="store_true", help="顯示瀏覽器視窗")
    args = parser.parse_args()

    app_cfg = load_config(args.config)
    model_names = ["ddddocr", "clova_trba", "gemma_e2b_hf"]
    records: list[dict] = []

    solvers: dict[str, CaptchaSolver | None] = {}
    init_errors: dict[str, str] = {}

    for model_name in model_names:
        t0 = time.perf_counter()
        try:
            solvers[model_name] = _build_solver(app_cfg.captcha, model_name)
            init_ms = (time.perf_counter() - t0) * 1000
            print(f"[init] {model_name} ready ({init_ms:.1f} ms)")
        except Exception as e:
            solvers[model_name] = None
            init_errors[model_name] = str(e)
            print(f"[init] {model_name} failed: {e}")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not args.headed)
        page = await browser.new_page()

        for round_idx in range(1, args.rounds + 1):
            img_bytes, answer = await _fetch_sample(page)
            print(f"\n[round {round_idx}] answer={answer}")

            for model_name in model_names:
                solver = solvers[model_name]
                row = {
                    "model": model_name,
                    "round": round_idx,
                    "answer": answer,
                    "pred": "",
                    "confidence": 0.0,
                    "elapsed_ms": 0.0,
                    "correct": 0,
                    "error": "",
                }
                if solver is None:
                    row["error"] = init_errors.get(model_name, "solver init failed")
                    records.append(row)
                    print(f"  - {model_name:14s} init_failed: {row['error']}")
                    continue

                t0 = time.perf_counter()
                try:
                    pred, conf = solver.solve(img_bytes)
                    elapsed_ms = (time.perf_counter() - t0) * 1000
                    pred = (pred or "").strip().lower()
                    correct = int(bool(answer and pred == answer))

                    row["pred"] = pred
                    row["confidence"] = float(conf)
                    row["elapsed_ms"] = elapsed_ms
                    row["correct"] = correct
                    print(
                        f"  - {model_name:14s} pred={pred or '<empty>':6s} "
                        f"conf={conf:.2f} ms={elapsed_ms:.1f} correct={correct}"
                    )
                except Exception as e:
                    row["error"] = str(e)
                    print(f"  - {model_name:14s} error: {e}")

                records.append(row)

        await browser.close()

    summary_rows = []
    for model_name in model_names:
        model_records = [r for r in records if r["model"] == model_name]
        latencies = [float(r["elapsed_ms"]) for r in model_records if not r["error"]]
        samples = len(model_records)
        correct = sum(int(r["correct"]) for r in model_records if not r["error"])
        errors = sum(1 for r in model_records if r["error"])

        accuracy = (correct / samples * 100.0) if samples else 0.0
        avg_ms = statistics.mean(latencies) if latencies else 0.0
        p50_ms = statistics.median(latencies) if latencies else 0.0
        p95_ms = _p95(latencies)
        min_ms = min(latencies) if latencies else 0.0
        max_ms = max(latencies) if latencies else 0.0

        summary_rows.append(
            {
                "model": model_name,
                "samples": samples,
                "correct": correct,
                "accuracy_pct": round(accuracy, 2),
                "avg_ms": round(avg_ms, 2),
                "p50_ms": round(p50_ms, 2),
                "p95_ms": round(p95_ms, 2),
                "min_ms": round(min_ms, 2),
                "max_ms": round(max_ms, 2),
                "errors": errors,
            }
        )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "model",
                "samples",
                "correct",
                "accuracy_pct",
                "avg_ms",
                "p50_ms",
                "p95_ms",
                "min_ms",
                "max_ms",
                "errors",
            ],
        )
        writer.writeheader()
        writer.writerows(summary_rows)

    details_path = output_path.with_name(output_path.stem + "_details.csv")
    with details_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "model",
                "round",
                "answer",
                "pred",
                "confidence",
                "elapsed_ms",
                "correct",
                "error",
            ],
        )
        writer.writeheader()
        writer.writerows(records)

    print("\n=== Summary ===")
    for row in summary_rows:
        print(
            f"{row['model']:14s} "
            f"acc={row['accuracy_pct']:5.1f}% "
            f"avg={row['avg_ms']:8.2f} ms "
            f"p95={row['p95_ms']:8.2f} ms "
            f"errors={row['errors']}"
        )
    print(f"\n已輸出: {output_path}")
    print(f"明細:   {details_path}")


if __name__ == "__main__":
    asyncio.run(main())
