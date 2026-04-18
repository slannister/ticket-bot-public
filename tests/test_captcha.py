"""captcha solver 測試（mock ddddocr）"""

import io
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from ticket_bot.config import CaptchaConfig


@pytest.fixture()
def mock_ddddocr():
    """Mock ddddocr.DdddOcr"""
    with patch("ticket_bot.captcha.solver.ddddocr") as mock_mod:
        mock_ocr = MagicMock()
        mock_mod.DdddOcr.return_value = mock_ocr
        yield mock_ocr


def _fake_png_bytes() -> bytes:
    img = Image.new("L", (120, 40), color=255)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_solve_high_confidence(mock_ddddocr):
    """辨識結果信心足夠"""
    from ticket_bot.captcha.solver import CaptchaSolver

    mock_ddddocr.classification.return_value = {"text": "abcd", "confidence": 0.95}

    cfg = CaptchaConfig(preprocess=False)
    solver = CaptchaSolver(cfg)
    text, conf = solver.solve(b"fake-image-bytes")

    assert text == "abcd"
    assert conf == 0.95


def test_solve_with_retry_first_try(mock_ddddocr):
    """第一次就通過信心門檻（4 字母驗證碼）"""
    from ticket_bot.captcha.solver import CaptchaSolver

    mock_ddddocr.classification.return_value = {"text": "abcd", "confidence": 0.95}

    cfg = CaptchaConfig(confidence_threshold=0.6, max_attempts=3, preprocess=False)
    solver = CaptchaSolver(cfg)
    solver.bandit.select = MagicMock(return_value=0.6)

    result = solver.solve_with_retry(lambda: b"image")
    assert result == "abcd"
    assert mock_ddddocr.classification.call_count == 1


def test_solve_with_retry_needs_multiple(mock_ddddocr):
    """前幾次信心不足，最後一次通過"""
    from ticket_bot.captcha.solver import CaptchaSolver

    mock_ddddocr.classification.side_effect = [
        {"text": "abcd", "confidence": 0.3},
        {"text": "efgh", "confidence": 0.95},
    ]

    cfg = CaptchaConfig(confidence_threshold=0.6, max_attempts=5, preprocess=False)
    solver = CaptchaSolver(cfg)
    solver.bandit.select = MagicMock(return_value=0.6)

    call_count = 0

    def fetch():
        nonlocal call_count
        call_count += 1
        return b"image"

    result = solver.solve_with_retry(fetch)
    assert result == "efgh"
    assert call_count == 2


def test_solve_with_retry_exhausted(mock_ddddocr):
    """全部嘗試信心都不足 → 回傳最後結果"""
    from ticket_bot.captcha.solver import CaptchaSolver

    mock_ddddocr.classification.return_value = {"text": "wxyz", "confidence": 0.2}

    cfg = CaptchaConfig(confidence_threshold=0.9, max_attempts=2, preprocess=False)
    solver = CaptchaSolver(cfg)
    solver.bandit.select = MagicMock(return_value=0.9)

    result = solver.solve_with_retry(lambda: b"image")
    assert result == "wxyz"
    assert mock_ddddocr.classification.call_count == 2


@pytest.mark.asyncio
async def test_asolve_with_retry(mock_ddddocr):
    """async 版本正常運作（4 字母驗證碼）"""
    from ticket_bot.captcha.solver import CaptchaSolver

    mock_ddddocr.classification.return_value = {"text": "qrst", "confidence": 0.95}

    cfg = CaptchaConfig(confidence_threshold=0.6, max_attempts=3, preprocess=False)
    solver = CaptchaSolver(cfg)
    solver.bandit.select = MagicMock(return_value=0.6)

    async def fetch():
        return b"image"

    result = await solver.asolve_with_retry(fetch)
    assert result == "qrst"


def test_custom_charset_txt_support(tmp_path, mock_ddddocr):
    """自訓練模型可載入 txt charset，且自動保留 CTC blank=0"""
    from ticket_bot.captcha.solver import CaptchaSolver

    model_path = tmp_path / "captcha_model.onnx"
    model_path.write_bytes(b"fake-model")
    charset_path = tmp_path / "charset.txt"
    charset_path.write_text("a\nb\nc\n", encoding="utf-8")

    fake_session = MagicMock()
    fake_ort = SimpleNamespace(InferenceSession=MagicMock(return_value=fake_session))

    with patch.dict(sys.modules, {"onnxruntime": fake_ort}):
        solver = CaptchaSolver(
            CaptchaConfig(
                custom_model_path=str(model_path),
                custom_charset_path=str(charset_path),
            )
        )

    assert solver._ort_session is fake_session
    assert solver._idx_to_char == {0: "", 1: "a", 2: "b", 3: "c"}


def test_clova_engine_uses_clova_solver(mock_ddddocr):
    """engine=clova_trba 時，應呼叫 ClovaTRBAEngine.solve"""
    from ticket_bot.captcha.solver import CaptchaSolver

    fake_clova = MagicMock()
    fake_clova.solve.return_value = ("abcd", 0.88)

    with patch("ticket_bot.captcha.solver.ClovaTRBAEngine", return_value=fake_clova):
        solver = CaptchaSolver(
            CaptchaConfig(
                engine="clova_trba",
                preprocess=False,
                clova_repo_path="/tmp/repo",
                clova_model_path="/tmp/model.pth",
            )
        )
        text, conf = solver.solve(_fake_png_bytes())

    assert text == "abcd"
    assert conf == pytest.approx(0.88, abs=1e-6)
    assert fake_clova.solve.call_count == 1
    assert mock_ddddocr.classification.call_count == 0


def test_clova_engine_init_error_propagates(mock_ddddocr):
    """clova 初始化失敗時應拋出可讀錯誤"""
    from ticket_bot.captcha.solver import CaptchaSolver

    with patch(
        "ticket_bot.captcha.solver.ClovaTRBAEngine",
        side_effect=RuntimeError("missing clova files"),
    ):
        with pytest.raises(RuntimeError, match="missing clova files"):
            CaptchaSolver(
                CaptchaConfig(
                    engine="clova_trba",
                    clova_repo_path="/tmp/repo",
                    clova_model_path="/tmp/model.pth",
                )
            )


def test_gemma_hf_engine_uses_gemma_solver(mock_ddddocr):
    """engine=gemma_e2b_hf 時，應呼叫 GemmaE2BHFEngine.solve"""
    from ticket_bot.captcha.solver import CaptchaSolver

    fake_gemma = MagicMock()
    fake_gemma.solve.return_value = ("wxyz", 0.66)

    with patch("ticket_bot.captcha.solver.GemmaE2BHFEngine", return_value=fake_gemma):
        solver = CaptchaSolver(
            CaptchaConfig(
                engine="gemma_e2b_hf",
                preprocess=False,
                gemma_hf_model_id="google/gemma-4-E2B-it",
                gemma_hf_local_dir="/tmp/gemma-4-E2B-it",
                gemma_hf_max_new_tokens=16,
            )
        )
        text, conf = solver.solve(_fake_png_bytes())

    assert text == "wxyz"
    assert conf == pytest.approx(0.66, abs=1e-6)
    assert fake_gemma.solve.call_count == 1
    assert mock_ddddocr.classification.call_count == 0


def test_gemma_hf_engine_init_error_propagates(mock_ddddocr):
    """gemma_e2b_hf 初始化失敗時應拋出可讀錯誤"""
    from ticket_bot.captcha.solver import CaptchaSolver

    with patch(
        "ticket_bot.captcha.solver.GemmaE2BHFEngine",
        side_effect=RuntimeError("gemma weights missing"),
    ):
        with pytest.raises(RuntimeError, match="gemma weights missing"):
            CaptchaSolver(
                CaptchaConfig(
                    engine="gemma_e2b_hf",
                    gemma_hf_model_id="google/gemma-4-E2B-it",
                    gemma_hf_local_dir="/tmp/gemma-4-E2B-it",
                    gemma_hf_max_new_tokens=16,
                )
            )
