# CNKI 验证码：滑块 / 点选统一入口

只保留一套请求、加密和验证流程：自动识别题型，也可以显式指定滑块或文字点选。

- **文字点选**：颜色分割 → 黑白前景 → 一个中文 OCR ONNX 模型 → 一对一匹配 → 框中心坐标。
- **滑块**：优先用透明掩码和已知纵坐标匹配纹理；不透明碎片使用 Canny 边缘匹配。不加载模型。
- 不依赖 `ddddocr` Python 整包、AntiCAP、Torch、torchvision、字体文件或在线识别服务。

## 安装

推荐 Python 3.12（已验证）。模型已经放在 `models/`，无需自动下载。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 一个入口

```powershell
# 自动识别服务端题型，完成一轮验证，输出服务端返回的链接
.\.venv\Scripts\python.exe captcha.py --url "原文章链接或验证码链接"

# 显式指定点选 / 滑块
.\.venv\Scripts\python.exe captcha.py --url "链接" --type click
.\.venv\Scripts\python.exe captcha.py --url "链接" --type slide

# 验证后继续跟随多轮验证，并保留旧链接 v-value / newLink 更新流程
.\.venv\Scripts\python.exe captcha.py --url "旧文章链接" --update-link

# JSON 输出，或按需保留原始响应、预测、切图及前景 mask
.\.venv\Scripts\python.exe captcha.py --url "链接" --json --debug-dir debug
```

默认 `--type auto`、每轮 `--attempts 1`、请求超时 30 秒。不再无限递归重试。
可显式设置 `--attempts 3`，重试之间至少等待 5 秒。
服务端返回 `6201`（次数超限）、`6202`（失败过多）或 HTTP 429 时立即停止，不自动绕过冷却。
显式题型仍受服务端支持范围约束，不会把一个点选图强行当成滑块。

默认模式只完成验证码校验，不额外请求文章页；`--update-link` 才继续后续页面及旧链接更新。
如果原链接已经无需验证码，`--update-link` 会直接处理页面或返回可访问的链接。
调试响应可能包含短期验证码密钥和 token，`debug/` 默认被 Git 忽略，不要对外发布。

## Python 调用

```python
from cnki_captcha import CnkiCaptcha

with CnkiCaptcha() as client:
    # 返回题型、点击坐标、回调链接等结构化结果
    result = client.solve(url, captcha_type="auto")
    print(result.return_url)

    # 只要链接字符串也可以使用 verify()
    # return_url = client.verify(url)

    # 完整的多轮验证 / 旧链接更新
    # updated_url = client.resolve(url, max_rounds=3)
```

兼容 `from captcha import CnkiCaptcha`。
调用者可传入自己的 `requests.Session`；整个流程复用同一个 Session，自动保留服务端 cookie。
客户端标识在一个实例内保持不变，不使用过期硬编码 cookie，不通过更换标识规避限流。

## 目录

```text
captcha.py                 # 唯一命令行入口
cnki_captcha/
  client.py                # HTTP、AES、题型分发、多轮验证和 newLink
  solvers.py               # 点选识别和无模型滑块匹配
  runtime.py               # 旧版 Conda 的进程内 Windows DLL 兼容
models/
  click_word.onnx          # 唯一保留的 OCR 模型
  click_word_charset.json  # 与模型严格对应的字符表
  README.txt               # 来源、指纹及许可证说明
tests/                     # 离线回归、协议、失败分支和多轮流程测试
reports/                   # 精简的历史评测、迁移及冒烟验证记录
requirements.txt
```

## 验证与边界

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

优化版此前在 **100 道新题中一次提交通过 100 道**，不代表长期保证 100%。
本次移除包装库后，历史 **200 张图的点击坐标逐题一致**；具体记录见 `reports/validation_summary.json` 的 `migration` 字段。
单元测试包含真实 OCR 样本、滑块定位、AES、自动分发、失败保存、有限重试、限流停止和混合题型多轮更新。
实际接口冒烟状态单独记录在 `reports/validation_summary.json` 的 `live` 字段，不要把离线或模拟测试当成线上成功率。

点选分割利用当前生成器的纯色文字特征；如果站点改为渐变字、压缩噪声或明显不同的题面，需要重新评估。
模型来源及原许可证保存在 `models/`。旧代码、旧模型和完整实验记录仅在本机仓库外备份，不随 Git 上传。
本机清理记录 `reports/cleanup_backup.json` 和原始在线记录 `reports/validation.json` 均已加入忽略规则；仓库仅保留匿名验证摘要。
