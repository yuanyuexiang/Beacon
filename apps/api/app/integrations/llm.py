"""可替换的模型接口。业务只依赖 MenuProvider 协议；FakeProvider 返回预置结果供测试；
AnthropicProvider 用结构化输出转录菜单（文本或图片），结果一律进入人工核对（needs_review）。
模型不得修改审批、准入或销售状态；不推断过敏原/成分/利润；每条观察都必须带位置。"""

import base64
import math
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.core.config import get_settings


@dataclass
class ProviderResult:
    engine: str
    engine_version: str
    items: list[dict] = field(default_factory=list)  # 与规则引擎相同结构
    issues: list[dict] = field(default_factory=list)
    notes: str | None = None
    usage: dict | None = None


class MenuProvider(Protocol):
    name: str

    def analyze_text(self, text: str, meta: dict) -> ProviderResult: ...

    def analyze_image(self, image: bytes, meta: dict) -> ProviderResult: ...


class FakeProvider:
    """测试/无密钥环境：不产生任何事实，只返回空结果并注明未做模型分析。"""

    name = "fake"

    def __init__(self, canned: ProviderResult | None = None) -> None:
        self._canned = canned

    def analyze_text(self, text: str, meta: dict) -> ProviderResult:
        return self._canned or ProviderResult(engine="fake", engine_version="0", notes="FakeProvider：未调用真实模型")

    def analyze_image(self, image: bytes, meta: dict) -> ProviderResult:
        return self._canned or ProviderResult(engine="fake", engine_version="0", notes="FakeProvider：图片未做视觉分析")


class ProviderUnavailable(RuntimeError):
    pass


class OutputInterrupted(ProviderUnavailable):
    def __init__(self, reason: str, output_limit: int, usage: dict):
        self.reason = reason
        self.output_limit = output_limit
        self.usage = usage
        messages = {
            "length": f"AI 达到输出或上下文上限（本次输出额度 {output_limit} tokens），请缩短输入后重试",
            "filtered": "AI 服务拒绝返回本次内容，请检查输入资料",
            "interrupted": "AI 服务中断了生成，请稍后重试",
            "tool_call": "AI 返回了工具调用，请检查连接的模型和输出模式",
            "unknown": "AI 服务未确认生成完成，请检查连接的接口协议",
        }
        super().__init__(messages[reason])


# ---------- Anthropic ----------


class _Item(BaseModel):
    name: str = Field(description="Dish name exactly as printed")
    price_text: str = Field(description="Price exactly as printed, e.g. '£12.50' or '12'; empty if no price shown")
    section: str | None = Field(default=None, description="Menu section heading if any")
    region: str = Field(description="Where on the page/image this appears, e.g. 'left column, Starters, 3rd line'")


class _Observation(BaseModel):
    issue_code: str = Field(
        description="One of: text_overlap, missing_spaces, low_resolution, price_format_mixed_decimals, "
        "price_format_mixed_symbol, small_text, inconsistent_capitalisation, typo, other"
    )
    fact: str = Field(description="A verifiable statement about what is visible, in English, no opinions")
    region: str = Field(description="Where it is visible")
    severity: str = Field(default="candidate", description="info | candidate | blocking")


class MenuTranscription(BaseModel):
    is_menu: bool = Field(description="False if the content is not a menu (photo, wine shop, age gate, etc.)")
    language: str | None = None
    items: list[_Item]
    observations: list[_Observation]
    notes: str | None = Field(default=None, description="Anything the reviewer should know, e.g. unreadable areas")


SYSTEM = (
    "You transcribe restaurant menus for a design review. Copy dish names and prices exactly as printed; do not "
    "normalise, translate or complete them. Record only what is visible. Never infer allergens, dietary suitability, "
    "ingredients that are not printed, profitability, or the restaurant's intent. Observations must be facts a "
    "reviewer can check at the stated region (overlapping text, missing spaces, low resolution, inconsistent price "
    "formatting, very small text, typos). If the content is not a menu, set is_menu=false and return no items."
)


def _decimals(num: str) -> int:
    return len(num.split(".")[1]) if "." in num else 0


def _to_result(t: MenuTranscription, engine_version: str, usage: dict | None, kind: str) -> ProviderResult:
    import re

    items: list[dict] = []
    for i, it in enumerate(t.items):
        m = re.search(r"(£|€|\$)?\s?(\d{1,3}(?:[.,]\d{1,2})?)", it.price_text or "")
        num = m.group(2).replace(",", ".") if m else None
        items.append(
            {
                "name": it.name.strip(),
                "price_text": it.price_text.strip(),
                "price": float(num) if num else None,
                "currency_symbol": m.group(1) if m else None,
                "decimals": _decimals(num) if num else None,
                "section": it.section,
                "evidence": {"source": kind, "region": it.region, "index": i, "transcribed_by": "model"},
            }
        )
    issues = [
        {
            "issue_code": o.issue_code,
            "fact": o.fact,
            "fact_zh": None,
            "evidence": {"source": kind, "region": o.region, "observed_by": "model"},
            "severity": o.severity,
            "confirmed": None,
            "confirmed_by": None,
            "confirmed_at": None,
            "note": None,
        }
        for o in t.observations
    ]
    note = t.notes or ""
    if not t.is_menu:
        note = ("模型判断内容不是菜单。" + note).strip()
    return ProviderResult(
        engine="anthropic", engine_version=engine_version, items=items, issues=issues, notes=note or None, usage=usage
    )


class AnthropicProvider:
    """Anthropic Messages API + 结构化输出。未经真实调用验证前，结果只作人工核对输入。"""

    name = "anthropic"

    def __init__(self, model: str | None = None, client: Any | None = None) -> None:
        s = get_settings()
        self.model = model or s.llm_model or "claude-opus-5-5"
        if client is None:
            if not (
                os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or s.anthropic_api_key
            ):
                raise ProviderUnavailable("未配置 ANTHROPIC_API_KEY（或 BEACON_ANTHROPIC_API_KEY）")
            import anthropic

            client = anthropic.Anthropic(api_key=s.anthropic_api_key) if s.anthropic_api_key else anthropic.Anthropic()
        self._client = client

    def _call(self, content: list[Any], kind: str) -> ProviderResult:
        import anthropic

        output_config: Any = {"effort": get_settings().llm_effort}

        try:
            resp = self._client.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM,
                messages=[{"role": "user", "content": content}],
                output_format=MenuTranscription,
                output_config=output_config,
            )
        except anthropic.AuthenticationError as e:
            raise ProviderUnavailable(f"Anthropic 认证失败：{e}") from e
        except anthropic.RateLimitError as e:
            raise RuntimeError(f"Anthropic 限流：{e}") from e
        except anthropic.APIStatusError as e:
            raise RuntimeError(f"Anthropic API 错误 {e.status_code}：{e.message}") from e
        except anthropic.APIConnectionError as e:
            raise RuntimeError(f"Anthropic 网络错误：{e}") from e
        usage = None
        if getattr(resp, "usage", None) is not None:
            usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
        if getattr(resp, "stop_reason", None) == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            return ProviderResult(
                engine="anthropic", engine_version=self.model, notes=f"模型拒绝处理（{cat}）", usage=usage
            )
        parsed = getattr(resp, "parsed_output", None)
        if parsed is None:
            return ProviderResult(
                engine="anthropic", engine_version=self.model, notes="模型未返回结构化结果", usage=usage
            )
        return _to_result(parsed, self.model, usage, kind)

    def analyze_text(self, text: str, meta: dict) -> ProviderResult:
        return self._call([{"type": "text", "text": "Transcribe this menu text:\n\n" + text[:60000]}], "text")

    def analyze_image(self, image: bytes, meta: dict) -> ProviderResult:
        media = _sniff_media(image)  # 只按字节判定；HTTP/上传声明的类型可能是 octet-stream 或带参数
        if media == "application/pdf":
            block: dict = {
                "type": "document",
                "source": {"type": "base64", "media_type": media, "data": base64.standard_b64encode(image).decode()},
            }
        else:
            block = {
                "type": "image",
                "source": {"type": "base64", "media_type": media, "data": base64.standard_b64encode(image).decode()},
            }
        return self._call(
            [block, {"type": "text", "text": "Transcribe this menu and list visible layout/typography observations."}],
            "image",
        )


def _sniff_media(b: bytes) -> str:
    """按魔数判定发给模型的类型，不采信 HTTP/上传的 Content-Type。
    PDF 规范允许文件头前有少量字节，故图片魔数之后再在前 1024 字节内找 %PDF-。"""
    if b.startswith(b"%PDF"):
        return "application/pdf"
    if b.startswith(b"\x89PNG"):
        return "image/png"
    if b.startswith(b"GIF8"):
        return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if b"%PDF-" in b[:1024]:
        return "application/pdf"
    return "image/jpeg"


# ---------- DeepSeek（OpenAI 兼容接口） ----------

JSON_INSTRUCTIONS = (
    "Respond with a single json object exactly in this shape (no markdown):\n"
    '{"is_menu": true, "language": "en", '
    '"items": [{"name": "Dish name as printed", "price_text": "£12.50", "section": "Starters", '
    '"region": "left column, 3rd line"}], '
    '"observations": [{"issue_code": "text_overlap", "fact": "What is visible", "region": "where", '
    '"severity": "candidate"}], '
    '"notes": null}\n'
    "issue_code must be one of: text_overlap, missing_spaces, low_resolution, price_format_mixed_decimals, "
    "price_format_mixed_symbol, small_text, inconsistent_capitalisation, typo, other. "
    "Include every dish with its printed price; leave price_text empty if none is printed."
)


class DeepSeekProvider:
    """DeepSeek chat completions（OpenAI 兼容），JSON 模式。deepseek-flash 支持图片；图片 PDF 先转页图。"""

    name = "deepseek"

    def __init__(self, model: str | None = None, transport: Any | None = None) -> None:
        s = get_settings()
        self.model = model or s.llm_model or "deepseek-flash"
        self.base_url = s.deepseek_base_url.rstrip("/")
        self.key = s.deepseek_api_key or os.environ.get("DEEPSEEK_API_KEY")
        self.thinking = s.llm_thinking
        self._transport = transport
        if not self.key:
            raise ProviderUnavailable("未配置 DEEPSEEK_API_KEY（或 BEACON_DEEPSEEK_API_KEY）")

    def _call(self, content: list[Any], kind: str) -> ProviderResult:
        import httpx

        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "enabled" if self.thinking else "disabled"},
            "messages": [
                {"role": "system", "content": SYSTEM + "\n\n" + JSON_INSTRUCTIONS},
                {"role": "user", "content": content},
            ],
        }
        try:
            with httpx.Client(base_url=self.base_url, timeout=180, transport=self._transport) as c:
                r = c.post("/chat/completions", json=body, headers={"Authorization": f"Bearer {self.key}"})
        except httpx.HTTPError as e:
            raise RuntimeError(f"DeepSeek 网络错误：{e.__class__.__name__}: {e}") from e
        if r.status_code in (401, 403):
            raise ProviderUnavailable(f"DeepSeek 认证失败：HTTP {r.status_code}")
        if r.status_code == 429:
            raise RuntimeError("DeepSeek 限流：HTTP 429")
        if r.status_code >= 400:
            raise RuntimeError(f"DeepSeek API 错误 {r.status_code}：{r.text[:300]}")
        d = r.json()
        choice = (d.get("choices") or [{}])[0]
        u = d.get("usage") or {}
        usage = {
            "input_tokens": u.get("prompt_tokens"),
            "output_tokens": u.get("completion_tokens"),
            "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            "cache_hit_tokens": u.get("prompt_cache_hit_tokens"),
        }
        if choice.get("finish_reason") == "length":
            return ProviderResult(
                engine="deepseek", engine_version=self.model, notes="输出被 max_tokens 截断，未解析", usage=usage
            )
        text = (choice.get("message") or {}).get("content") or ""
        try:
            parsed = MenuTranscription.model_validate_json(text)
        except Exception as e:
            return ProviderResult(
                engine="deepseek",
                engine_version=self.model,
                notes=f"模型返回无法解析为约定 JSON：{e.__class__.__name__}",
                usage=usage,
            )
        res = _to_result(parsed, self.model, usage, kind)
        res.engine = "deepseek"
        return res

    def analyze_text(self, text: str, meta: dict) -> ProviderResult:
        return self._call([{"type": "text", "text": "Transcribe this menu text into json:\n\n" + text[:60000]}], "text")

    def analyze_image(self, image: bytes, meta: dict) -> ProviderResult:
        media = _sniff_media(image)  # 只按字节判定；HTTP/上传声明的类型可能是 octet-stream 或带参数
        images: list[tuple[str, bytes]] = []
        render_notes: list[str] = []
        if media == "application/pdf":
            pages, render_notes = _pdf_pages(image, max_pages=4)
            images = [("image/png", b) for b in pages]
            if not images:
                return ProviderResult(
                    engine="deepseek",
                    engine_version=self.model,
                    notes="；".join(["PDF 无法渲染为图片", *render_notes]),
                )
        else:
            images = [(media, image)]
        content: list[Any] = [
            {"type": "image_url", "image_url": {"url": f"data:{m};base64,{base64.standard_b64encode(b).decode()}"}}
            for m, b in images
        ]
        content.append(
            {"type": "text", "text": "Transcribe this menu into json and list visible layout/typography observations."}
        )
        result = self._call(content, "image")
        if render_notes:
            result.notes = "；".join([*render_notes, *([result.notes] if result.notes else [])])
        return result


# 单页渲染像素上限（约 16 MP，RGB 约 48 MB）。PDF 可以用很小的文件声明巨大的 MediaBox，
# 不设上限时按 110 dpi 渲染会占用数 GB 内存。超限先降分辨率；降到 MIN_RENDER_DPI 仍超限则跳过该页。
MAX_RENDER_PIXELS = 16_000_000
MIN_RENDER_DPI = 50


def _render_dpi(width_pt: float, height_pt: float, resolution: float) -> float | None:
    """按页面尺寸（点，1/72 英寸）返回不超过像素上限的渲染分辨率；无法安全渲染时返回 None。"""
    w, h = abs(width_pt), abs(height_pt)
    if not (math.isfinite(w) and math.isfinite(h)):
        return None
    pixels = (w * resolution / 72) * (h * resolution / 72)
    if pixels <= MAX_RENDER_PIXELS:
        return resolution
    scaled = math.floor(resolution * math.sqrt(MAX_RENDER_PIXELS / pixels) * 10) / 10  # 向下取整，渲染尺寸会向上取整
    return scaled if scaled >= MIN_RENDER_DPI else None


def _pdf_pages(data: bytes, max_pages: int = 4, resolution: int = 110) -> tuple[list[bytes], list[str]]:
    """渲染前若干页为 PNG，返回（图片，需人工核对的说明）。尺寸按 MediaBox 与 CropBox 中较大者估算。"""
    from io import BytesIO

    import pdfplumber

    out: list[bytes] = []
    notes: list[str] = []
    with pdfplumber.open(BytesIO(data)) as pdf:
        for number, page in enumerate(pdf.pages[:max_pages], start=1):
            boxes = [page.mediabox, page.cropbox]
            width = max(abs(float(b[2]) - float(b[0])) for b in boxes)
            height = max(abs(float(b[3]) - float(b[1])) for b in boxes)
            dpi = _render_dpi(width, height, resolution)
            size = f"{width:.0f}×{height:.0f} pt"
            if dpi is None:
                notes.append(f"PDF 第 {number} 页尺寸异常（{size}），超过渲染像素上限，未渲染，需人工核对")
                continue
            if dpi < resolution:
                notes.append(f"PDF 第 {number} 页尺寸较大（{size}），已降至 {dpi:.0f} dpi 渲染，需人工核对")
            buf = BytesIO()
            page.to_image(resolution=dpi).original.save(buf, format="PNG")
            out.append(buf.getvalue())
    return out, notes


def _pdf_pages_png(data: bytes, max_pages: int = 4, resolution: int = 110) -> list[bytes]:
    return _pdf_pages(data, max_pages, resolution)[0]


def get_provider() -> MenuProvider:
    from app.integrations import ai_runtime

    if ai_runtime.selected("vision"):
        return ai_runtime.MenuProvider()
    if not ai_runtime.managed():
        name = get_settings().llm_provider
        if name == "fake":
            return FakeProvider()
        if name == "anthropic":
            return AnthropicProvider()  # 保留缺少旧环境凭据时的明确诊断。
        if name == "deepseek":
            return DeepSeekProvider()
        raise ProviderUnavailable(f"未实现或未配置的模型 provider：{name}")
    raise ProviderUnavailable("尚未选择可用 AI 模型，请在设置中选择默认连接或菜单识别连接")
