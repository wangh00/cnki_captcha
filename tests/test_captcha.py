import base64
from dataclasses import asdict
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
import requests
from PIL import Image
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from cnki_captcha import CnkiCaptcha, CaptchaError, CaptchaRateLimited
from cnki_captcha.solvers import recognize, solve_slide

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests/fixtures"
ENTRY = "https://kns.cnki.net/verify/home?captchaType=clickWord&ident=test&captchaId=cid&returnUrl=return-token"
KEY = "1234567890123456"


def response(data=None, *, url=ENTRY, text=None, status=200):
    r = requests.Response()
    r.status_code, r.url, r.encoding = status, url, "utf-8"
    r._content = (text if text is not None else json.dumps(data, ensure_ascii=False)).encode("utf-8")
    return r


def challenge(**kwargs):
    return {"success": True, "code": "0", "data": {"originalImageBase64": "aW1hZ2U=", "wordList": ["甲", "乙", "丙"],
            "secretKey": KEY, "token": "token", **kwargs}}


def success(url="https://kns.cnki.net/article"):
    return {"success": True, "code": "0", "data": {"returnUrl": url, "result": True}}


def decrypt(value):
    d = Cipher(algorithms.AES(KEY.encode()), modes.ECB()).decryptor()
    raw = d.update(base64.b64decode(value)) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return json.loads(u.update(raw) + u.finalize())


class SolverTests(unittest.TestCase):
    def test_click_regressions_without_old_dependencies(self):
        for name in ("click", "click_low_contrast"):
            label = json.loads((FIXTURES/f"{name}.json").read_text(encoding="utf-8"))
            prediction = recognize((FIXTURES/f"{name}.png").read_bytes(), label["words"])
            self.assertEqual(prediction["click_center"], label["points"])
        for name in ("torch", "torchvision", "AntiCAP", "ddddocr"):
            self.assertNotIn(name, sys.modules)

    def test_model_path_independent_of_cwd(self):
        old = Path.cwd()
        with tempfile.TemporaryDirectory(dir=ROOT/"tests") as directory:
            self.assertTrue(Path(directory).resolve().is_relative_to(ROOT/"tests"))
            try:
                os.chdir(directory)
                from cnki_captcha.solvers import ClickWordSolver
                solver = ClickWordSolver()
                label = json.loads((FIXTURES/"click.json").read_text(encoding="utf-8"))
                self.assertEqual(solver.recognize((FIXTURES/"click.png").read_bytes(), label["words"])["click_center"], label["points"])
            finally:
                os.chdir(old)

    def test_click_rejects_unbounded_prompts(self):
        with self.assertRaises(ValueError):
            recognize((FIXTURES/"click.png").read_bytes(), ["甲"]*20)

    def test_slider_exact_position_without_ocr(self):
        rng = np.random.default_rng(20261208)
        image = rng.integers(0, 256, (155, 310, 3), dtype=np.uint8)
        piece = image[37:73, 92:124]
        bg_bytes, piece_bytes = io.BytesIO(), io.BytesIO()
        Image.fromarray(image).save(bg_bytes, format="PNG")
        Image.fromarray(piece).save(piece_bytes, format="PNG")
        with patch("cnki_captcha.solvers.ClickWordSolver", side_effect=AssertionError("OCR must not load")):
            result = solve_slide(piece_bytes.getvalue(), bg_bytes.getvalue())
        self.assertEqual(result["points"], {"x": 92, "y": 5})
        self.assertEqual(result["box"], [92, 37, 124, 73])

    def test_transparent_slider_with_distractor_gaps(self):
        result = solve_slide((FIXTURES/"slider_piece.png").read_bytes(), (FIXTURES/"slider_background.png").read_bytes())
        self.assertEqual(result["points"], {"x": 125, "y": 5})
        self.assertEqual(result["solver"], "alpha_masked_template")

    def test_slider_invalid_input(self):
        with self.assertRaises(ValueError):
            solve_slide(b"invalid", b"invalid")


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock(spec=requests.Session)
        self.client = CnkiCaptcha(session=self.session, client_uid="fixed")
        self.prediction = {"click_center": [{"x": 20, "y": 30}]*3, "solver": "palette_ocr", "crops": []}

    @patch("cnki_captcha.client.recognize")
    def test_click_complete_payload_and_shared_session(self, recognize_mock):
        recognize_mock.return_value = self.prediction
        self.session.get.return_value = response()
        self.session.post.side_effect = [response(challenge()), response(success())]
        result = self.client.solve("https://kns.cnki.net/input")
        self.assertEqual(result.captcha_type, "clickWord")
        request = json.loads(self.session.post.call_args_list[0].kwargs["data"])
        checked = json.loads(self.session.post.call_args_list[1].kwargs["data"])
        self.assertEqual(request["clientUid"], "fixed")
        self.assertEqual(checked["ident"], "test")
        self.assertEqual(checked["returnUrl"], "return-token")
        self.assertEqual(decrypt(checked["pointJson"]), self.prediction["click_center"])
        self.assertEqual(self.session.post.call_args.kwargs["timeout"], 30)
        self.assertEqual(self.client.verify.__name__, "verify")
        self.assertIs(self.client.session, self.session)

    @patch("cnki_captcha.client.solve_slide")
    def test_explicit_slide_override(self, slide_mock):
        slide_mock.return_value = {"points": {"x": 91, "y": 5}, "solver": "edge_template"}
        self.session.post.side_effect = [response(challenge(jigsawImageBase64="cGllY2U=", wordList=None)), response(success())]
        result = self.client.solve(response(), captcha_type="slide")
        first = json.loads(self.session.post.call_args_list[0].kwargs["data"])
        last = json.loads(self.session.post.call_args_list[1].kwargs["data"])
        self.assertEqual(first["captchaType"], "blockPuzzle")
        self.assertEqual(last["captchaType"], "blockPuzzle")
        self.assertEqual(decrypt(last["pointJson"]), {"x": 91, "y": 5})
        self.assertEqual(result.captcha_type, "blockPuzzle")

    @patch("cnki_captcha.client.solve_slide")
    def test_auto_dispatch_follows_actual_payload(self, slide_mock):
        slide_mock.return_value = {"points": {"x": 90, "y": 5}, "solver": "edge_template"}
        self.session.post.side_effect = [response(challenge(jigsawImageBase64="cGllY2U=", wordList=None)), response(success())]
        self.assertEqual(self.client.solve(response()).captcha_type, "blockPuzzle")

    @patch("cnki_captcha.client.recognize")
    def test_failure_is_bounded_and_debug_is_serializable(self, recognize_mock):
        recognize_mock.return_value = {**self.prediction, "crops": [{"index": 1, "box": [0, 0, 4, 4], "bytes": b"rgb", "mask_bytes": b"mask"}]}
        rejected = {"success": False, "code": "6111", "message": "验证失败", "data": None}
        self.session.post.side_effect = [response(challenge()), response(rejected)]
        with tempfile.TemporaryDirectory(dir=ROOT/"tests") as directory:
            self.assertTrue(Path(directory).resolve().is_relative_to(ROOT/"tests"))
            self.client.debug_dir = Path(directory)
            with self.assertRaisesRegex(CaptchaError, "after 1"):
                self.client.solve(response())
            prediction_files = list(Path(directory).rglob("prediction.json"))
            self.assertEqual(len(prediction_files), 1)
            self.assertEqual(json.loads(prediction_files[0].read_text(encoding="utf-8"))["solver"], "palette_ocr")
        self.assertEqual(self.session.post.call_count, 2)

    @patch("cnki_captcha.client.time.sleep")
    @patch("cnki_captcha.client.recognize")
    def test_retry_preserves_uid_and_stops_at_success(self, recognize_mock, sleep_mock):
        recognize_mock.return_value = self.prediction
        bad = {"success": False, "code": "6111", "message": "验证失败", "data": None}
        self.session.post.side_effect = [response(challenge()), response(bad), response(challenge(token="new")), response(success())]
        result = self.client.solve(response(), max_attempts=2)
        self.assertEqual(result.attempts, 2)
        get_requests = [json.loads(c.kwargs["data"]) for c in self.session.post.call_args_list[::2]]
        self.assertEqual([r["clientUid"] for r in get_requests], ["fixed", "fixed"])
        sleep_mock.assert_called_once_with(5)

    def test_rate_limits_stop_without_retry(self):
        for code in ("6201", "6202"):
            with self.subTest(code=code):
                self.session.post.reset_mock()
                self.session.post.side_effect = [response({"success": False, "code": code, "message": "cooldown", "data": None})]
                with self.assertRaises(CaptchaRateLimited) as caught:
                    self.client.solve(response(), max_attempts=3)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(self.session.post.call_count, 1)

    def test_http_429_stops(self):
        self.session.post.return_value = response(status=429)
        with self.assertRaises(CaptchaRateLimited):
            self.client.solve(response())

    def test_no_challenge_is_clear_error(self):
        with self.assertRaisesRegex(CaptchaError, "Not a CAPTCHA"):
            self.client.solve(response(url="https://kns.cnki.net/article"))
        self.session.post.assert_not_called()

    def test_update_link_without_captcha(self):
        self.session.get.side_effect = [response(url="https://kns.cnki.net/article", text="<input value='a&amp;b' id='v-value'>"), response(url="https://kns.cnki.net/kcms2/newLink", text="https://kns.cnki.net/new")]
        self.assertEqual(self.client.resolve("https://kns.cnki.net/input"), "https://kns.cnki.net/new")
        self.assertEqual(self.session.get.call_args.kwargs["params"], {"v": "a&b"})
        self.session.post.assert_not_called()

    @patch("cnki_captcha.client.recognize")
    @patch("cnki_captcha.client.solve_slide")
    def test_mixed_multi_round_update_link(self, slide_mock, recognize_mock):
        recognize_mock.return_value = self.prediction
        slide_mock.return_value = {"points": {"x": 88, "y": 5}, "solver": "edge_template"}
        second = ENTRY.replace("clickWord", "blockPuzzle").replace("cid", "cid2")
        self.session.get.side_effect = [response(), response(url=second), response(url="https://kns.cnki.net/article", text="<input id='v-value' value='next'>"), response(url="https://kns.cnki.net/kcms2/newLink", text="updated-url")]
        self.session.post.side_effect = [response(challenge()), response(success(second)), response(challenge(wordList=None, jigsawImageBase64="cGllY2U=")), response(success())]
        self.assertEqual(self.client.resolve("https://kns.cnki.net/input"), "updated-url")
        self.assertEqual(self.client.last_result.captcha_type, "blockPuzzle")
        self.assertEqual(self.session.post.call_count, 4)

    @patch("cnki_captcha.client.recognize")
    def test_round_limit(self, recognize_mock):
        recognize_mock.return_value = self.prediction
        self.session.get.return_value = response()
        self.session.post.side_effect = [response(challenge()), response(success(ENTRY))]
        with self.assertRaisesRegex(CaptchaError, "Exceeded 1"):
            self.client.resolve("https://kns.cnki.net/input", max_rounds=1)
        self.assertEqual(self.session.post.call_count, 2)

    def test_response_constructor_preserves_redirect_cookies(self):
        first = response()
        first.cookies.set("SID_kns_new", "test-session", domain="kns.cnki.net")
        final = response()
        final.history = [first]
        with CnkiCaptcha(final) as client:
            self.assertEqual(client.session.cookies.get("SID_kns_new"), "test-session")

    def test_non_json_api_response_is_clear_error(self):
        self.session.post.return_value = response(text="not-json")
        with self.assertRaisesRegex(CaptchaError, "Non-JSON"):
            self.client.solve(response())

    def test_owned_session_only_is_closed(self):
        self.client.close()
        self.session.close.assert_not_called()


class CliTests(unittest.TestCase):
    def test_type_and_json_are_forwarded(self):
        import captcha
        from cnki_captcha import VerificationResult
        from contextlib import redirect_stdout
        fake = Mock()
        fake.__enter__ = Mock(return_value=fake)
        fake.__exit__ = Mock(return_value=False)
        fake.solve.return_value = VerificationResult("blockPuzzle", "cid", {"x": 88, "y": 5}, "https://kns.cnki.net/done", 1, "edge_template")
        output = io.StringIO()
        with patch.object(captcha, "CnkiCaptcha", return_value=fake), redirect_stdout(output):
            code = captcha.main(["--url", ENTRY, "--type", "slide", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["captcha_type"], "blockPuzzle")
        fake.solve.assert_called_once_with(ENTRY, captcha_type="slide", max_attempts=1)

    def test_update_link_cli_routes_to_resolve(self):
        import captcha
        from contextlib import redirect_stdout
        fake = Mock()
        fake.__enter__ = Mock(return_value=fake)
        fake.__exit__ = Mock(return_value=False)
        fake.resolve.return_value = "https://kns.cnki.net/updated"
        fake.last_result = None
        with patch.object(captcha, "CnkiCaptcha", return_value=fake), redirect_stdout(io.StringIO()):
            self.assertEqual(captcha.main(["--url", ENTRY, "--update-link"]), 0)
        fake.resolve.assert_called_once_with(ENTRY, captcha_type="auto", max_rounds=3, max_attempts=1)


if __name__ == "__main__":
    unittest.main()
