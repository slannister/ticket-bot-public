"""驗證碼辨識模組 — 支援 ddddocr / ONNX / Clova TRBA"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import cv2
import ddddocr
import numpy as np
from PIL import Image

from ticket_bot.config import CaptchaConfig
from ticket_bot.rl.bandit import ThresholdBandit

logger = logging.getLogger(__name__)


class ClovaTRBAEngine:
    """Clova TRBA 推論引擎（本地權重）"""

    def __init__(self, repo_path: str, model_path: str):
        self.repo_path = Path(repo_path)
        self.model_path = Path(model_path)
        if not self.repo_path.exists():
            raise RuntimeError(f"找不到 Clova repo：{self.repo_path}")
        if not (self.repo_path / "model.py").exists() or not (self.repo_path / "utils.py").exists():
            raise RuntimeError(f"Clova repo 結構不完整：{self.repo_path}")
        if not self.model_path.exists():
            raise RuntimeError(f"找不到 Clova 權重檔：{self.model_path}")

        self._ready = False
        self._torch = None
        self._device = None
        self._transform = None
        self._converter = None
        self._model = None
        self._opt = None

    @staticmethod
    def _load_module(name: str, file_path: Path):
        spec = importlib.util.spec_from_file_location(name, str(file_path))
        if not spec or not spec.loader:
            raise RuntimeError(f"無法載入模組：{file_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _ensure_ready(self):
        if self._ready:
            return

        try:
            import torch
            from torchvision import transforms
        except Exception as e:
            raise RuntimeError("clova_trba 需要安裝 torch + torchvision") from e

        if str(self.repo_path) not in sys.path:
            sys.path.insert(0, str(self.repo_path))

        model_mod = self._load_module("_clova_model_mod", self.repo_path / "model.py")
        utils_mod = self._load_module("_clova_utils_mod", self.repo_path / "utils.py")

        Model = model_mod.Model
        AttnLabelConverter = utils_mod.AttnLabelConverter

        self._torch = torch
        self._device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self._transform = transforms.ToTensor()

        opt = SimpleNamespace(
            Transformation="TPS",
            FeatureExtraction="ResNet",
            SequenceModeling="BiLSTM",
            Prediction="Attn",
            num_fiducial=20,
            imgH=32,
            imgW=100,
            input_channel=1,
            output_channel=512,
            hidden_size=256,
            batch_max_length=25,
            character="0123456789abcdefghijklmnopqrstuvwxyz",
        )
        converter = AttnLabelConverter(opt.character)
        opt.num_class = len(converter.character)

        model = Model(opt)
        model = torch.nn.DataParallel(model).to(self._device)
        model.load_state_dict(torch.load(str(self.model_path), map_location=self._device))
        model.eval()

        self._converter = converter
        self._model = model
        self._opt = opt
        self._ready = True
        logger.info("clova_trba 初始化完成 (repo=%s, weight=%s)", self.repo_path, self.model_path)

    def solve(self, image_bytes: bytes) -> tuple[str, float]:
        self._ensure_ready()

        torch = self._torch
        img = Image.open(io.BytesIO(image_bytes)).convert("L")
        img = img.resize((self._opt.imgW, self._opt.imgH), Image.BICUBIC)

        image = self._transform(img)
        image.sub_(0.5).div_(0.5)
        image = image.unsqueeze(0).to(self._device)

        with torch.no_grad():
            length_for_pred = torch.IntTensor([self._opt.batch_max_length]).to(self._device)
            text_for_pred = torch.LongTensor(1, self._opt.batch_max_length + 1).fill_(0).to(self._device)
            preds = self._model(image, text_for_pred, is_train=False)

            _, preds_index = preds.max(2)
            pred = self._converter.decode(preds_index, length_for_pred)[0]

            pred_eos = pred.find("[s]")
            if pred_eos >= 0:
                pred = pred[:pred_eos]

            text = "".join([c for c in pred if c.isalpha()]).lower()[:4]

            preds_prob = torch.nn.functional.softmax(preds, dim=2)
            preds_max_prob, _ = preds_prob.max(dim=2)
            pred_max_prob = preds_max_prob[0]
            if pred_eos > 0:
                pred_max_prob = pred_max_prob[:pred_eos]

            confidence = float(pred_max_prob.cumprod(dim=0)[-1]) if pred_max_prob.numel() > 0 else 0.0
            confidence = max(0.0, min(1.0, confidence))
            return text, confidence


class GemmaE2BHFEngine:
    """Gemma 4 E2B 本地 Hugging Face 推論引擎"""

    def __init__(self, model_id: str, local_dir: str, max_new_tokens: int = 16):
        self.model_id = model_id
        self.local_dir = Path(local_dir) if local_dir else None
        self.max_new_tokens = max(4, int(max_new_tokens))
        self._ready = False
        self._torch = None
        self._device = None
        self._processor = None
        self._model = None
        self._source = ""

    def _resolve_model_source(self) -> tuple[str, bool]:
        if self.local_dir and self.local_dir.exists():
            has_weights = any(self.local_dir.glob("*.safetensors"))
            if has_weights:
                return str(self.local_dir), True
            raise RuntimeError(
                f"Gemma 權重尚未下載完成：{self.local_dir}（缺少 *.safetensors）"
            )
        return self.model_id, False

    def _ensure_ready(self):
        if self._ready:
            return

        try:
            import torch
            from transformers import AutoModelForMultimodalLM, AutoProcessor
        except Exception as e:
            raise RuntimeError("gemma_e2b_hf 需要安裝 transformers + torch") from e

        source, local_only = self._resolve_model_source()
        load_kwargs = {"local_files_only": local_only, "low_cpu_mem_usage": True}
        if torch.cuda.is_available():
            load_kwargs["torch_dtype"] = torch.bfloat16
            load_kwargs["device_map"] = "auto"
            self._device = torch.device("cuda")
        elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            load_kwargs["torch_dtype"] = torch.float16
            self._device = torch.device("mps")
        else:
            load_kwargs["torch_dtype"] = torch.float32
            self._device = torch.device("cpu")

        processor = AutoProcessor.from_pretrained(source, local_files_only=local_only)
        model = AutoModelForMultimodalLM.from_pretrained(source, **load_kwargs)
        if "device_map" not in load_kwargs:
            model.to(self._device)
        model.eval()

        self._torch = torch
        self._processor = processor
        self._model = model
        self._source = source
        self._ready = True
        logger.info("gemma_e2b_hf 初始化完成 (source=%s)", source)

    def solve(self, image_bytes: bytes) -> tuple[str, float]:
        self._ensure_ready()
        torch = self._torch

        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image", "image": image},
                    {
                        "type": "text",
                        "text": (
                            "Read the captcha image and return only the 4 lowercase letters. "
                            "No spaces, no punctuation, no explanation."
                        ),
                    },
                ],
            }
        ]

        try:
            model_inputs = self._processor.apply_chat_template(
                messages,
                add_generation_prompt=True,
                enable_thinking=False,
                tokenize=True,
                return_dict=True,
                return_tensors="pt",
            )
        except TypeError:
            model_inputs = self._processor.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=True,
                return_dict=True,
                return_tensors="pt",
            )
        input_len = int(model_inputs["input_ids"].shape[-1])

        if self._device and self._device.type != "cpu":
            model_inputs = {k: v.to(self._device) for k, v in model_inputs.items()}

        with torch.no_grad():
            outputs = self._model.generate(
                **model_inputs,
                max_new_tokens=self.max_new_tokens,
                do_sample=False,
                return_dict_in_generate=True,
                output_scores=True,
            )

        generated_ids = outputs.sequences[:, input_len:]
        decoded = self._processor.batch_decode(generated_ids, skip_special_tokens=True)[0]
        text = "".join([c for c in decoded if c.isalpha()]).lower()[:4]

        confidence = 0.0
        if outputs.scores and generated_ids.numel() > 0:
            probs = []
            gen_steps = int(generated_ids.shape[1])
            for step, logits in enumerate(outputs.scores):
                if step >= gen_steps:
                    break
                token_id = int(generated_ids[0, step].item())
                p = float(torch.softmax(logits[0], dim=-1)[token_id].item())
                probs.append(p)
            if probs:
                confidence = float(np.mean(probs))

        if len(text) == 4:
            confidence = max(confidence, 0.5)
        else:
            confidence = min(confidence, 0.2)
        confidence = max(0.0, min(1.0, confidence))
        return text, confidence


class CaptchaSolver:
    """tixcraft 文字驗證碼辨識器 — 支援 ddddocr / Clova TRBA / Gemma E2B(HF)"""

    @staticmethod
    def _build_charset_mapping(chars: list[str]) -> dict[int, str]:
        if chars and chars[0] == "":
            return {i: c for i, c in enumerate(chars)}
        mapping = {i + 1: c for i, c in enumerate(chars)}
        mapping[0] = ""
        return mapping

    @classmethod
    def _load_charset_mapping(cls, charset_path: Path) -> dict[int, str]:
        raw_text = charset_path.read_text(encoding="utf-8")

        try:
            charset_data = json.loads(raw_text)
        except json.JSONDecodeError:
            chars = [line.strip() for line in raw_text.splitlines() if line.strip()]
            return cls._build_charset_mapping(chars)

        if isinstance(charset_data, dict) and "charset" in charset_data:
            return cls._build_charset_mapping(list(charset_data["charset"]))
        if isinstance(charset_data, list):
            return cls._build_charset_mapping(charset_data)
        return {int(k): v for k, v in charset_data.items()}

    def __init__(self, config: CaptchaConfig):
        self.config = config
        self.engine = (config.engine or "ddddocr").lower()
        self._ort_session = None
        self._idx_to_char = {}
        self._clova_engine: ClovaTRBAEngine | None = None
        self._gemma_hf_engine: GemmaE2BHFEngine | None = None

        if self.engine == "clova_trba":
            self._clova_engine = ClovaTRBAEngine(
                repo_path=config.clova_repo_path,
                model_path=config.clova_model_path,
            )
            self.ocr = None
        elif self.engine == "gemma_e2b_hf":
            self._gemma_hf_engine = GemmaE2BHFEngine(
                model_id=config.gemma_hf_model_id,
                local_dir=config.gemma_hf_local_dir,
                max_new_tokens=config.gemma_hf_max_new_tokens,
            )
            self.ocr = None
        elif self.engine == "ddddocr" and config.custom_model_path and Path(config.custom_model_path).exists():
            # 載入自訓練 ONNX 模型
            import onnxruntime as ort

            try:
                self._ort_session = ort.InferenceSession(str(config.custom_model_path))
                logger.info("自訓練 ONNX 模型已載入: %s", config.custom_model_path)

                # 載入字元集
                charset_path = Path(config.custom_charset_path) if config.custom_charset_path else None
                if charset_path and charset_path.exists():
                    self._idx_to_char = self._load_charset_mapping(charset_path)

                self.ocr = ddddocr.DdddOcr(beta=config.beta_model, show_ad=False)
            except Exception as e:
                logger.error("載入自定義模型失敗，切換回預設模型: %s", e)
                self.ocr = ddddocr.DdddOcr(beta=config.beta_model)
        else:
            if self.engine != "ddddocr":
                raise ValueError(f"不支援的 captcha.engine: {config.engine}")
            self.ocr = ddddocr.DdddOcr(beta=config.beta_model)
            if config.char_ranges:
                self.ocr.set_ranges(config.char_ranges)
            logger.info("ddddocr 初始化完成 (beta=%s, ranges=%s)", config.beta_model, config.char_ranges)

        self._collect_dir: Path | None = None
        if config.collect_dir:
            self._collect_dir = Path(config.collect_dir)
            self._collect_dir.mkdir(parents=True, exist_ok=True)
            logger.info("驗證碼收集已啟用，儲存到: %s", self._collect_dir)

        # RL: Thompson Sampling bandit 動態調整 confidence threshold
        self.bandit = ThresholdBandit()

    def _save_sample(self, image_bytes: bytes, text: str = "", confidence: float = 0.0):
        """儲存驗證碼圖片供訓練用"""
        if not self._collect_dir:
            return
        try:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            label = text if text else "unknown"
            filename = f"{ts}_conf{confidence:.2f}_{label}.png"
            filepath = self._collect_dir / filename
            filepath.write_bytes(image_bytes)
            self._last_saved_path = filepath
            logger.debug("已儲存驗證碼: %s", filepath)
        except Exception as e:
            logger.warning("儲存驗證碼失敗: %s", e)

    def label_last_sample(self, correct_answer: str):
        """用正確答案重新標註最近收集的驗證碼"""
        path = getattr(self, "_last_saved_path", None)
        if not path or not path.exists():
            return
        try:
            new_name = path.name.rsplit("_", 1)[0] + f"_{correct_answer}.png"
            new_path = path.parent / new_name
            path.rename(new_path)
            labels_file = path.parent / "labels.json"
            labels = {}
            if labels_file.exists():
                labels = json.loads(labels_file.read_text())
            labels[new_path.name] = correct_answer
            labels_file.write_text(json.dumps(labels, ensure_ascii=False, indent=2))
            logger.info("已自動標註驗證碼: %s → %s", new_path.name, correct_answer)
        except Exception as e:
            logger.warning("自動標註失敗: %s", e)

    def preprocess(self, image_bytes: bytes) -> bytes:
        """針對 tixcraft 扭曲文字驗證碼的高級影像前處理"""
        nparr = np.frombuffer(image_bytes, np.uint8)
        img_cv = cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)
        if img_cv is None:
            return image_bytes

        # 1. 自適應二值化
        binary = cv2.adaptiveThreshold(
            img_cv, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 11, 2
        )

        # 2. 中值濾波去雜訊
        denoised = cv2.medianBlur(binary, 3)

        # 3. 形態學優化
        kernel = np.ones((2, 2), np.uint8)
        processed = cv2.morphologyEx(denoised, cv2.MORPH_OPEN, kernel)
        dilated = cv2.dilate(processed, kernel, iterations=1)

        # 4. 反轉回白底黑字
        final = cv2.bitwise_not(dilated)

        _, buffer = cv2.imencode(".png", final)
        return buffer.tobytes()

    def _run_custom_model(self, processed_bytes: bytes) -> tuple[str, float]:
        """用自訓練 ONNX 模型推論"""
        img_p = Image.open(io.BytesIO(processed_bytes)).convert("L").resize((160, 64))
        arr = np.array(img_p, dtype=np.float32) / 255.0
        tensor = arr[np.newaxis, np.newaxis, :, :]

        input_name = self._ort_session.get_inputs()[0].name
        output = self._ort_session.run(None, {input_name: tensor})[0]

        indices = output[:, 0, :].argmax(axis=1)
        chars = []
        prev = -1
        for idx in indices:
            if idx != 0 and idx != prev:
                char = self._idx_to_char.get(idx, "")
                if char:
                    chars.append(char)
            prev = idx
        text = "".join(chars)

        probs = np.exp(output) / np.sum(np.exp(output), axis=2, keepdims=True)
        confidence = float(np.mean(np.max(probs[:, 0, :], axis=1)))
        return text, confidence

    def _run_ddddocr(self, processed_bytes: bytes) -> tuple[str, float]:
        """用 ddddocr 推論"""
        result = self.ocr.classification(processed_bytes, probability=True)
        return result["text"], result["confidence"]

    def solve(self, image_bytes: bytes) -> tuple[str, float]:
        """辨識驗證碼圖片 — 支援 ddddocr / ONNX / clova_trba / gemma_e2b_hf"""
        try:
            processed_bytes = self.preprocess(image_bytes) if self.config.preprocess else image_bytes

            if self.engine == "clova_trba":
                text, confidence = self._clova_engine.solve(processed_bytes)
            elif self.engine == "gemma_e2b_hf":
                text, confidence = self._gemma_hf_engine.solve(processed_bytes)
            elif self._ort_session:
                custom_text, custom_conf = self._run_custom_model(processed_bytes)
                custom_text = "".join([c for c in custom_text if c.isalpha()]).lower()

                # 同時跑 ddddocr 做交叉驗證
                ocr_text, ocr_conf = self._run_ddddocr(processed_bytes)
                ocr_text = "".join([c for c in ocr_text if c.isalpha()]).lower()

                logger.info(
                    "雙模型: custom=%s(%.2f) ddddocr=%s(%.2f)",
                    custom_text,
                    custom_conf,
                    ocr_text,
                    ocr_conf,
                )

                if len(custom_text) == 4 and len(ocr_text) == 4:
                    if custom_text == ocr_text:
                        # 兩個模型一致 → 高信心
                        text, confidence = custom_text, min(custom_conf, ocr_conf) + 0.05
                    else:
                        # 不一致 → 逐字投票，取信心高的那個字
                        text_chars = []
                        for i in range(4):
                            if custom_text[i] == ocr_text[i]:
                                text_chars.append(custom_text[i])
                            elif custom_conf > ocr_conf:
                                text_chars.append(custom_text[i])
                            else:
                                text_chars.append(ocr_text[i])
                        text = "".join(text_chars)
                        confidence = max(custom_conf, ocr_conf) * 0.9
                        logger.info("逐字投票結果: %s (conf=%.2f)", text, confidence)
                elif len(custom_text) == 4:
                    text, confidence = custom_text, custom_conf
                elif len(ocr_text) == 4:
                    text, confidence = ocr_text, ocr_conf
                else:
                    # 都不是 4 位，取信心高的
                    text = custom_text if custom_conf >= ocr_conf else ocr_text
                    confidence = 0.2
            else:
                text, confidence = self._run_ddddocr(processed_bytes)
                text = "".join([c for c in text if c.isalpha()]).lower()

            if len(text) != 4:
                logger.warning("辨識結果長度無效 (長度: %d): %s", len(text), text)
                confidence = min(confidence, 0.2)

            logger.info("驗證碼最終結果: %s (信心: %.2f)", text, confidence)
            self._save_sample(image_bytes, text, confidence)
            return text, confidence
        except Exception as e:
            logger.error("辨識過程出錯: %s", e)
            return "", 0.0

    def solve_with_retry(self, fetch_image) -> str:
        """同步重試 — 使用 bandit 動態選擇 threshold"""
        threshold = self.bandit.select()
        text = ""
        for attempt in range(self.config.max_attempts):
            image_bytes = fetch_image()
            text, confidence = self.solve(image_bytes)
            if confidence >= threshold:
                logger.info("Bandit threshold=%.2f, 通過 (conf=%.2f)", threshold, confidence)
                return text
            logger.warning(
                "第 %d 次嘗試信心不足 (%.2f < %.2f)，刷新...",
                attempt + 1,
                confidence,
                threshold,
            )
        return text

    def report_captcha_result(self, success: bool):
        """回報 captcha 提交結果給 bandit 學習"""
        self.bandit.update(success=success)

    async def asolve_with_retry(self, fetch_image) -> str:
        """異步重試 — 使用 bandit 動態選擇 threshold"""
        threshold = self.bandit.select()
        text = ""
        for attempt in range(self.config.max_attempts):
            image_bytes = await fetch_image()
            text, confidence = self.solve(image_bytes)
            if confidence >= threshold:
                logger.info("Bandit threshold=%.2f, 通過 (conf=%.2f)", threshold, confidence)
                return text
            logger.warning(
                "第 %d 次嘗試信心不足 (%.2f < %.2f)，刷新...",
                attempt + 1,
                confidence,
                threshold,
            )
        return text
