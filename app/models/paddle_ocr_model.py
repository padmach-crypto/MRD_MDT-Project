"""
paddle_ocr_model.py — PaddleOCR wrapper (Improved)
────────────────────────────────────────────────────
Key improvements:
  • Better preprocessing for hospital scans
  • Proper line ordering using bounding boxes
  • Handles malformed OCR safely
  • Logs low-confidence detections
  • Fixed ALL tabs/spaces issues
"""

from __future__ import annotations

import io
import os

import cv2
import numpy as np

from PIL import Image

# ============================================================================
# ENV SETTINGS
# ============================================================================

os.environ["FLAGS_use_mkldnn"] = "0"
os.environ["FLAGS_allocator_strategy"] = "auto_growth"
os.environ["FLAGS_enable_pir_api"] = "0"
os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"

from paddleocr import PaddleOCR  # noqa: E402

LOW_CONFIDENCE_THRESH = 0.6


class PaddleOCRModel:

    # =========================================================================
    # INIT
    # =========================================================================

    def __init__(self):

        self.ocr = PaddleOCR(

            # =============================================================
            # LANGUAGE
            # =============================================================

            lang="en",

            # =============================================================
            # ROTATION DETECTION
            # =============================================================

            use_angle_cls=True,

            # =============================================================
            # LOGGING
            # =============================================================

            show_log=False,

            # =============================================================
            # DETECTION IMPROVEMENTS
            # =============================================================

            det_db_thresh=0.2,
            det_db_box_thresh=0.4,
            det_db_unclip_ratio=1.8,

            # =============================================================
            # RECOGNITION IMPROVEMENTS
            # =============================================================

            rec_batch_num=1,
            cls_batch_num=1,

            # =============================================================
            # CPU
            # =============================================================

            use_gpu=False
        )

    # =========================================================================
    # PREPROCESSING
    # =========================================================================

    def _preprocess(self, image: Image.Image) -> np.ndarray:

        # =============================================================
        # RGB
        # =============================================================

        image = image.convert("RGB")

        img = np.array(image)

        # =============================================================
        # GRAYSCALE
        # =============================================================

        gray = cv2.cvtColor(
            img,
            cv2.COLOR_RGB2GRAY
        )

        # =============================================================
        # DENOISE
        # =============================================================

        denoise = cv2.fastNlMeansDenoising(
            gray,
            None,
            10,
            7,
            21
        )

        # =============================================================
        # CONTRAST ENHANCEMENT
        # =============================================================

        clahe = cv2.createCLAHE(
            clipLimit=2.0,
            tileGridSize=(8, 8)
        )

        contrast = clahe.apply(denoise)

        # =============================================================
        # SHARPEN
        # =============================================================

        kernel = np.array([
            [0, -1, 0],
            [-1, 5, -1],
            [0, -1, 0]
        ])

        sharpen = cv2.filter2D(
            contrast,
            -1,
            kernel
        )

        # =============================================================
        # ADAPTIVE THRESHOLD
        # =============================================================

        thresh = cv2.adaptiveThreshold(
            sharpen,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            11
        )

        # =============================================================
        # BACK TO RGB
        # =============================================================

        final = cv2.cvtColor(
            thresh,
            cv2.COLOR_GRAY2RGB
        )

        return final

    # =========================================================================
    # OCR TEXT EXTRACTION
    # =========================================================================

    def extract_text(self, image_bytes: bytes) -> str:

        try:

            image = Image.open(
                io.BytesIO(image_bytes)
            )

            img_np = self._preprocess(image)

            result = self.ocr.ocr(
                img_np,
                cls=True
            )

        except Exception as e:

            print(f"    ⚠️ OCR preprocessing/call error: {e}")

            return ""

        # =============================================================
        # STORAGE
        # =============================================================

        text_lines = []
        low_conf_words = []

        if result is None:
            return ""

        # =============================================================
        # PARSE OCR OUTPUT
        # =============================================================

        for page in result:

            if page is None:
                continue

            for word_info in page:

                if word_info is None:
                    continue

                try:

                    text = word_info[1][0]
                    confidence = word_info[1][1]
                    box = word_info[0]

                    if text and text.strip():

                        x = int(box[0][0])
                        y = int(box[0][1])

                        text_lines.append(
                            (y, x, text.strip())
                        )

                    # =================================================
                    # LOW CONFIDENCE LOG
                    # =================================================

                    if confidence < LOW_CONFIDENCE_THRESH:

                        low_conf_words.append(
                            f"'{text}' ({confidence:.2f})"
                        )

                except Exception:
                    continue

        # =============================================================
        # LOG LOW CONFIDENCE
        # =============================================================

        if low_conf_words:

            print(
                f"    ⚠️  Low-confidence OCR words: "
                f"{', '.join(low_conf_words[:5])}"
            )

        # =============================================================
        # SORT TEXT PROPERLY
        # =============================================================

        text_lines.sort(
            key=lambda t: (t[0], t[1])
        )

        final_text = []

        for _, _, txt in text_lines:

            final_text.append(txt)

        return "\n".join(final_text)

    # =========================================================================
    # OCR WITH BOXES
    # =========================================================================

    def extract_text_with_boxes(self, image_bytes: bytes) -> list:

        try:

            image = Image.open(
                io.BytesIO(image_bytes)
            )

            img_np = self._preprocess(image)

            result = self.ocr.ocr(
                img_np,
                cls=True
            )

        except Exception as e:

            print(f"    ⚠️ OCR error: {e}")

            return []

        words = []

        if result is None:
            return words

        for page in result:

            if page is None:
                continue

            for word_info in page:

                if word_info is None:
                    continue

                try:

                    words.append({

                        "text":
                            word_info[1][0],

                        "confidence":
                            round(word_info[1][1], 3),

                        "box":
                            word_info[0]

                    })

                except Exception:
                    continue

        return words