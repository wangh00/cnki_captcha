"""Shared get -> solve -> AES -> check flow for both supported CAPTCHA types."""
import base64
from dataclasses import dataclass
from html.parser import HTMLParser
import json
from pathlib import Path
import time
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
import uuid

import requests
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from .solvers import recognize, solve_slide

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
TYPES = {"click": "clickWord", "clickWord": "clickWord", "slide": "blockPuzzle", "blockPuzzle": "blockPuzzle"}


class CaptchaError(RuntimeError):
    pass


class CaptchaRateLimited(CaptchaError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


@dataclass
class VerificationResult:
    captcha_type: str
    captcha_id: str
    points: object
    return_url: str
    attempts: int
    solver: str


class _VValue(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.value = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() == "input" and attrs.get("id") == "v-value":
            self.value = attrs.get("value")


class CnkiCaptcha:
    def __init__(self, captcha_response=None, session=None, *, base_url="https://kns.cnki.net",
                 timeout=30, client_uid=None, debug_dir=None):
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.captcha_response = captcha_response
        self.session = session if session is not None else requests.Session()
        self._owns_session = session is None
        if isinstance(captcha_response, requests.Response):
            for previous in [*captcha_response.history, captcha_response]:
                self.session.cookies.update(previous.cookies)
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # Stable for the lifetime of this client; never rotate it to bypass a limit.
        self.client_uid = client_uid or uuid.uuid4().hex
        self.debug_dir = Path(debug_dir) if debug_dir is not None else None
        self.html_headers = {"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9",
                             "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
        self.last_result = None

    def close(self):
        if self._owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def aesEncrypt(plaintext, aes_key):
        raw = plaintext.encode("utf-8") if isinstance(plaintext, str) else plaintext
        key = aes_key.encode("utf-8") if isinstance(aes_key, str) else aes_key
        padder = padding.PKCS7(128).padder()
        padded = padder.update(raw) + padder.finalize()
        encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode("ascii")

    def _get(self, url, **kwargs):
        response = self.session.get(url, headers=self.html_headers, timeout=self.timeout, **kwargs)
        if response.status_code == 429:
            raise CaptchaRateLimited("HTTP 429: stop and retry after the server cooldown", "429")
        response.raise_for_status()
        return response

    def _post(self, route, payload, referer):
        headers = {**self.html_headers, "Accept": "application/json, text/plain, */*",
                   "Content-Type": "application/json;charset=UTF-8", "Origin": self.base_url,
                   "Referer": referer, "uniplatform": "NZKPT"}
        response = self.session.post(self.base_url+route, headers=headers,
                                     data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                                     timeout=self.timeout)
        if response.status_code == 429:
            raise CaptchaRateLimited("HTTP 429: stop and retry after the server cooldown", "429")
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError as exc:
            raise CaptchaError(f"Non-JSON response from {route}") from exc
        if not isinstance(data, dict):
            raise CaptchaError(f"Invalid JSON response from {route}")
        if str(data.get("code")) in ("6201", "6202"):
            raise CaptchaRateLimited(f"{data['code']}: {data.get('message')}", str(data["code"]))
        return data

    def _entry(self, url):
        if isinstance(url, requests.Response):
            url.raise_for_status()
            return url
        if url is None:
            if self.captcha_response is None:
                raise ValueError("A URL or captcha_response is required")
            return self.captcha_response
        return self._get(url)

    @staticmethod
    def _params(response):
        return {key: values[0] for key, values in parse_qs(urlsplit(response.url).query).items()}

    def _save(self, folder, name, data):
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            (folder/name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def solve(self, url=None, *, captcha_type="auto", max_attempts=1, retry_interval=5):
        if not 1 <= max_attempts <= 10 or retry_interval < 5:
            raise ValueError("max_attempts must be 1..10 and retry_interval must be at least 5 seconds")
        if captcha_type != "auto" and captcha_type not in TYPES:
            raise ValueError(f"Unsupported captcha type: {captcha_type}")
        response = self._entry(url)
        params = self._params(response)
        missing = [key for key in ("ident", "captchaId", "returnUrl") if not params.get(key)]
        if missing:
            raise CaptchaError(f"Not a CAPTCHA entry; missing query fields: {', '.join(missing)}")
        requested_type = params.get("captchaType", "clickWord") if captcha_type == "auto" else TYPES[captcha_type]
        if requested_type not in TYPES.values():
            raise CaptchaError(f"Unsupported server captchaType: {requested_type}")
        for attempt in range(1, max_attempts+1):
            folder = self.debug_dir/f"{time.time_ns()}_{attempt}" if self.debug_dir is not None else None
            request = {"captchaType": requested_type, "clientUid": self.client_uid, "ident": params["ident"],
                       "captchaId": params["captchaId"], "ts": int(time.time()*1000)}
            fetched = self._post("/verify-api/get", request, response.url)
            self._save(folder, "get_request.json", request)
            self._save(folder, "get_response.json", fetched)
            data = fetched.get("data")
            if not fetched.get("success") or not isinstance(data, dict):
                raise CaptchaError(f"Captcha get failed [{fetched.get('code')}]: {fetched.get('message')}")
            actual_type = "blockPuzzle" if data.get("jigsawImageBase64") else "clickWord" if data.get("wordList") else None
            if actual_type is None or (captcha_type != "auto" and actual_type != requested_type):
                raise CaptchaError(f"Unexpected CAPTCHA payload for {requested_type}")
            if actual_type == "clickWord":
                prediction = recognize(data["originalImageBase64"], data["wordList"])
                points = prediction["click_center"]
            else:
                prediction = solve_slide(data["jigsawImageBase64"], data["originalImageBase64"])
                points = prediction["points"]
            if folder is not None:
                self._save(folder, "prediction.json", {k: v for k, v in prediction.items() if k != "crops"})
                for crop in prediction.get("crops", []):
                    (folder/f"crop_{crop['index']:02d}.png").write_bytes(crop["bytes"])
                    (folder/f"mask_{crop['index']:02d}.png").write_bytes(crop["mask_bytes"])
            plain = json.dumps(points, ensure_ascii=False, separators=(",", ":"))
            payload = {"captchaType": actual_type, "pointJson": self.aesEncrypt(plain, data["secretKey"]),
                       "token": data["token"], "ident": params["ident"], "returnUrl": params["returnUrl"]}
            checked = self._post("/verify-api/web/check", payload, response.url)
            self._save(folder, "check_request.json", payload)
            self._save(folder, "check_response.json", checked)
            result = checked.get("data")
            if checked.get("success") is True and isinstance(result, dict) and result.get("returnUrl"):
                self.last_result = VerificationResult(actual_type, params["captchaId"], points,
                                                      result["returnUrl"], attempt, prediction["solver"])
                return self.last_result
            if str(checked.get("code")) not in ("6110", "6111"):
                raise CaptchaError(f"Captcha check failed [{checked.get('code')}]: {checked.get('message')}")
            if attempt < max_attempts:
                time.sleep(retry_interval)
        raise CaptchaError(f"Captcha rejected after {max_attempts} attempt(s): {checked.get('message')}")

    def verify(self, url=None, **kwargs):
        return self.solve(url, **kwargs).return_url

    def resolve(self, url=None, *, captcha_type="auto", max_rounds=3, max_attempts=1, retry_interval=5):
        """Follow bounded CAPTCHA rounds and preserve the old v-value/newLink flow."""
        if not 1 <= max_rounds <= 10:
            raise ValueError("max_rounds must be 1..10")
        response = self._entry(url)
        for round_index in range(max_rounds+1):
            params = self._params(response)
            if not all(params.get(k) for k in ("captchaId", "ident", "returnUrl")):
                parser = _VValue()
                parser.feed(response.text)
                if parser.value is not None:
                    new_response = self._get(self.base_url+"/kcms2/newLink", params={"v": parser.value})
                    if not new_response.text.strip():
                        raise CaptchaError("newLink returned an empty response")
                    return new_response.text.strip()
                return response.url
            if round_index == max_rounds:
                raise CaptchaError(f"Exceeded {max_rounds} CAPTCHA rounds")
            result = self.solve(response, captcha_type=captcha_type, max_attempts=max_attempts,
                                retry_interval=retry_interval)
            parts = urlsplit(result.return_url)
            if parts.scheme not in ("http", "https") or parts.netloc != urlsplit(self.base_url).netloc:
                raise CaptchaError("Unexpected return URL origin")
            query = parts.query
            if "captchaId" not in parse_qs(query):
                query += ("&" if query else "") + urlencode({"captchaId": result.captcha_id})
            response = self._get(urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment)))
