"""One font-free OCR model for clickWord; model-free edge matching for slides."""
import base64
import io
import itertools
import json
from pathlib import Path
import threading
import time

from .runtime import prepare_native_runtime
prepare_native_runtime()
import numpy as np
from PIL import Image, ImageOps

MODEL_DIR = Path(__file__).resolve().parent.parent / "models"
_LOCK = threading.RLock()
_CLICK = None


def image_bytes(value):
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        if value.startswith("data:"):
            value = value.split(",", 1)[1]
        return base64.b64decode(value, validate=True)
    raise TypeError("image must be bytes or a base64 string")


def detect_color_candidates(image):
    image = image.convert("RGB")
    rgb = np.asarray(image)
    packed = (rgb[:, :, 0].astype(np.int64) << 16) + (rgb[:, :, 1].astype(np.int64) << 8) + rgb[:, :, 2]
    colors, counts = np.unique(packed, return_counts=True)
    candidates = []
    for color, count in sorted(zip(colors, counts), key=lambda pair: -pair[1]):
        if count < 35:
            break
        ys, xs = np.where(packed == color)
        x1, x2 = max(0, int(np.quantile(xs, .01))-4), min(image.width, int(np.quantile(xs, .99))+5)
        y1, y2 = max(0, int(np.quantile(ys, .01))-4), min(image.height, int(np.quantile(ys, .99))+5)
        cy, cx = np.where(packed[y1:y2, x1:x2] == color)
        if len(cx) < 35:
            continue
        box = [x1+int(cx.min()), y1+int(cy.min()), x1+int(cx.max())+1, y1+int(cy.max())+1]
        width, height = box[2]-box[0], box[3]-box[1]
        if not (8 <= width <= 55 and 2 <= height <= 55 and len(cx)/(width*height) >= .1):
            continue
        mask = np.where(packed[box[1]:box[3], box[0]:box[2]] == color, 0, 255).astype(np.uint8)
        candidates.append({"box": box, "color": [int(color >> 16), int((color >> 8) & 255), int(color & 255)],
                           "mask": Image.fromarray(mask), "rgb": image.crop(box)})
    return candidates


class ClickWordSolver:
    def __init__(self, model_dir=None):
        import onnxruntime as ort
        model_dir = Path(model_dir) if model_dir else MODEL_DIR
        model_path = model_dir / "click_word.onnx"
        charset_path = model_dir / "click_word_charset.json"
        if not model_path.is_file() or not charset_path.is_file():
            raise FileNotFoundError(f"Missing OCR model or charset in {model_dir}")
        self.charset = json.loads(charset_path.read_text(encoding="utf-8"))
        self.indices = {}
        for i, char in enumerate(self.charset):
            self.indices.setdefault(char, i)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        options.log_severity_level = 3  # Bundled beta model has stale dynamic output metadata.
        self.session = ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

    def probabilities(self, image, words):
        # Same beta OCR preprocessing as ddddocr 1.5.6; no wrapper or unused models.
        width = max(1, int(image.width * (64 / image.height)))
        gray = image.resize((width, 64), Image.Resampling.LANCZOS).convert("L")
        tensor = (np.asarray(gray, dtype=np.float32) / 255 - .5) / .5
        logits = self.session.run([self.output_name], {self.input_name: tensor[None, None]})[0]
        if logits.ndim != 3 or logits.shape[1] != 1 or logits.shape[2] != len(self.charset):
            raise RuntimeError(f"OCR model/charset shape mismatch: {logits.shape}")
        logits = logits[:, 0, :]
        probabilities = np.exp(logits - logits.max(axis=1, keepdims=True))
        probabilities /= probabilities.sum(axis=1, keepdims=True)
        return [float(probabilities[:, self.indices[word]].max()) for word in words]

    def recognize(self, original_b64, word_list):
        started = time.perf_counter()
        words = list(word_list)
        if not 1 <= len(words) <= 4 or any(not isinstance(w, str) or len(w) != 1 for w in words):
            raise ValueError("word_list must contain 1 to 4 single-character strings")
        unsupported = [w for w in words if w not in self.indices]
        if unsupported:
            raise ValueError(f"Unsupported OCR characters: {unsupported}")
        with Image.open(io.BytesIO(image_bytes(original_b64))) as source:
            if source.width * source.height > 16_000_000:
                raise ValueError("Captcha image is too large")
            image = source.convert("RGB")
        candidates = detect_color_candidates(image)
        if not len(words) <= len(candidates) <= 32:
            raise RuntimeError(f"Unexpected color candidate count: {len(candidates)}")
        columns = [self.probabilities(ImageOps.expand(c["mask"], border=4, fill=255), words) for c in candidates]
        scores = np.asarray(columns).T
        if not np.isfinite(scores).all():
            raise RuntimeError("OCR returned non-finite probabilities")
        assignment = max(itertools.permutations(range(len(candidates)), len(words)),
                         key=lambda perm: sum(scores[i, c] for i, c in enumerate(perm)))
        final_best, crops = [], []
        for i, candidate in enumerate(candidates):
            rgb, mask = io.BytesIO(), io.BytesIO()
            candidate["rgb"].save(rgb, format="PNG")
            candidate["mask"].save(mask, format="PNG")
            crops.append({"index": i+1, "box": candidate["box"], "bytes": rgb.getvalue(), "mask_bytes": mask.getvalue()})
        for wi, word in enumerate(words):
            ci = assignment[wi]
            final_best.append({"word": word, "best_crop_index": ci+1, "best_box": candidates[ci]["box"],
                               "best_similarity": float(scores[wi, ci])})
        points = [{"x": int(round((v["best_box"][0]+v["best_box"][2])/2)),
                   "y": int(round((v["best_box"][1]+v["best_box"][3])/2))} for v in final_best]
        return {"wordList": words, "click_center": points, "final_best": final_best,
                "assignment_crop_pos": list(assignment), "crops": crops, "solver": "palette_ocr",
                "elapsed_seconds": time.perf_counter()-started}


def recognize(original_b64, word_list):
    global _CLICK
    with _LOCK:
        if _CLICK is None:
            _CLICK = ClickWordSolver()
        return _CLICK.recognize(original_b64, word_list)


def solve_slide(piece, background):
    """Use alpha-masked texture matching; retain edge matching for opaque pieces."""
    import cv2
    target = cv2.imdecode(np.frombuffer(image_bytes(piece), np.uint8), cv2.IMREAD_UNCHANGED)
    bg = cv2.imdecode(np.frombuffer(image_bytes(background), np.uint8), cv2.IMREAD_COLOR)
    if target is None or bg is None:
        raise ValueError("Invalid slider image")
    if target.shape[0] > bg.shape[0] or target.shape[1] > bg.shape[1]:
        raise ValueError("Slider piece is larger than its background")
    if target.ndim == 3 and target.shape[2] == 4 and np.any(target[:, :, 3] == 0):
        ys, xs = np.where(target[:, :, 3] > 0)
        if not len(xs):
            raise ValueError("Slider piece is fully transparent")
        x0, x1 = int(xs.min()), int(xs.max())+1
        y0, y1 = int(ys.min()), int(ys.max())+1
        patch = target[y0:y1, x0:x1, :3]
        mask = cv2.erode(target[y0:y1, x0:x1, 3], np.ones((5, 5), np.uint8))
        if np.count_nonzero(mask) < 10:
            raise ValueError("Slider alpha mask is too small")
        # A full-height fragment retains its original vertical coordinate.
        known_y = target.shape[0] == bg.shape[0]
        search = bg[y0:y1] if known_y else bg
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED, mask=mask)
        finite = np.isfinite(scores)
        if not finite.any():
            raise ValueError("Slider piece has no usable masked texture")
        scores = np.where(finite, scores, -np.inf)
        index = int(np.argmax(scores))
        y, x = np.unravel_index(index, scores.shape)
        score = float(scores[y, x])
        if score <= 0:
            raise ValueError("Slider texture did not match the background")
        y = int(y) + (y0 if known_y else 0)
        x = int(x)
        return {"points": {"x": max(0, x-x0), "y": 5}, "box": [x, y, x+x1-x0, y+y1-y0],
                "score": score, "solver": "alpha_masked_template"}
    if target.ndim == 3 and target.shape[2] == 4:
        target = target[:, :, :3]
    target_edge, bg_edge = cv2.Canny(target, 100, 200), cv2.Canny(bg, 100, 200)
    if not target_edge.any():
        raise ValueError("Slider piece contains no usable edges")
    target_edge = cv2.cvtColor(target_edge, cv2.COLOR_GRAY2RGB)
    bg_edge = cv2.cvtColor(bg_edge, cv2.COLOR_GRAY2RGB)
    correlation = cv2.matchTemplate(bg_edge, target_edge, cv2.TM_CCOEFF_NORMED)
    _, score, _, location = cv2.minMaxLoc(correlation)
    x, y = location
    return {"points": {"x": int(x), "y": 5}, "box": [int(x), int(y), int(x+target.shape[1]), int(y+target.shape[0])],
            "score": float(score), "solver": "edge_template"}
