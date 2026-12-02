"""视觉转录的类型只按字节判定；PDF 渲染有像素上限。全部为假传输／假模型，不调用真实 API。"""

import json
import uuid
from pathlib import Path

import httpx
import pytest

from app.integrations import ai_runtime, llm
from app.integrations.llm import DeepSeekProvider, ProviderResult, _sniff_media
from app.modules.menus import service
from app.modules.menus.models import AnalysisStatus, AssetKind

FIX = Path(__file__).parent / "fixtures"
GOOD = {"is_menu": True, "language": "en", "items": [], "observations": [], "notes": None}


def make_pdf(width: int, height: int) -> bytes:
    """最小的单页空白 PDF（无文本），可声明任意 MediaBox。"""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] >>" % (width, height),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def deepseek(monkeypatch, bodies: list) -> DeepSeekProvider:
    monkeypatch.setattr(llm.get_settings(), "deepseek_api_key", "test-key")

    def handler(request):
        bodies.append(json.loads(request.content))
        choice = {"message": {"content": json.dumps(GOOD)}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice]})

    return DeepSeekProvider(model="deepseek-flash", transport=httpx.MockTransport(handler))


def image_urls(body: dict) -> list[str]:
    return [part["image_url"]["url"] for part in body["messages"][1]["content"] if part["type"] == "image_url"]


def test_sniff_media_uses_magic_bytes():
    png = (FIX / "mini.png").read_bytes()
    assert _sniff_media(png) == "image/png"
    assert _sniff_media(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert _sniff_media(b"GIF89a") == "image/gif"
    assert _sniff_media(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert _sniff_media(b"%PDF-1.7\n") == "application/pdf"
    assert _sniff_media(b"\xef\xbb\xbf\r\n%PDF-1.4\n") == "application/pdf"  # 文件头前的少量字节


@pytest.mark.parametrize("declared", ["application/octet-stream", "application/pdf; charset=binary", "image/jpeg"])
def test_scanned_pdf_is_rendered_whatever_the_declared_type(monkeypatch, declared):
    bodies: list = []
    provider = deepseek(monkeypatch, bodies)
    provider.analyze_image((FIX / "no_text.pdf").read_bytes(), {"media_type": declared})
    urls = image_urls(bodies[-1])
    assert urls and all(url.startswith("data:image/png;base64,") for url in urls)


def test_image_is_sent_with_its_real_type_not_the_declared_one(monkeypatch):
    bodies: list = []
    provider = deepseek(monkeypatch, bodies)
    provider.analyze_image((FIX / "mini.png").read_bytes(), {"media_type": "application/pdf"})
    urls = image_urls(bodies[-1])
    assert len(urls) == 1 and urls[0].startswith("data:image/png;base64,")


def test_render_dpi_caps_pixels():
    assert llm._render_dpi(595, 842, 110) == 110  # A4 不受影响
    scaled = llm._render_dpi(2384, 3370, 110)  # A0：降分辨率
    assert scaled is not None and scaled < 110
    assert (2384 * scaled / 72) * (3370 * scaled / 72) <= llm.MAX_RENDER_PIXELS
    assert llm._render_dpi(200_000, 200_000, 110) is None
    assert llm._render_dpi(float("inf"), 10, 110) is None


def test_huge_mediabox_is_skipped_without_calling_model(monkeypatch):
    bodies: list = []
    provider = deepseek(monkeypatch, bodies)
    huge = make_pdf(200_000, 200_000)
    assert len(huge) < 1000
    result = provider.analyze_image(huge, {})
    assert bodies == [] and result.items == []
    assert "未渲染" in (result.notes or "") and "需人工核对" in (result.notes or "")


def test_large_page_is_rendered_below_pixel_cap(monkeypatch):
    from io import BytesIO

    from PIL import Image

    monkeypatch.setattr(llm, "MAX_RENDER_PIXELS", 1_000_000)
    pages, notes = llm._pdf_pages(make_pdf(1200, 1200))
    assert len(pages) == 1
    with Image.open(BytesIO(pages[0])) as image:
        assert image.width * image.height <= 1_000_000
    assert notes and "dpi" in notes[0]
    bodies: list = []
    result = deepseek(monkeypatch, bodies).analyze_image(make_pdf(1200, 1200), {})
    assert len(bodies) == 1 and "dpi" in (result.notes or "")


def _runtime_provider(monkeypatch, calls: list) -> ai_runtime.MenuProvider:
    provider = object.__new__(ai_runtime.MenuProvider)  # 不读取真实 AI 配置

    def call(content, kind):
        calls.append(content)
        return ProviderResult(engine="test-ai", engine_version="test-model")

    monkeypatch.setattr(provider, "_call", call, raising=False)
    monkeypatch.setattr(provider, "name", "test-ai", raising=False)
    monkeypatch.setattr(provider, "model", "test-model", raising=False)
    return provider


def test_runtime_provider_sniffs_bytes_and_caps_pdf(monkeypatch):
    calls: list = []
    provider = _runtime_provider(monkeypatch, calls)
    provider.analyze_image((FIX / "no_text.pdf").read_bytes(), {"media_type": "application/octet-stream"})
    assert calls[-1][0]["image_url"]["url"].startswith("data:image/png;base64,")
    provider.analyze_image((FIX / "mini.png").read_bytes(), {"media_type": "application/pdf"})
    assert calls[-1][0]["image_url"]["url"].startswith("data:image/png;base64,")
    count = len(calls)
    result = provider.analyze_image(make_pdf(200_000, 200_000), {})
    assert len(calls) == count and result.items == [] and "未渲染" in (result.notes or "")


def test_uploaded_octet_stream_scan_is_analysed_as_pdf(client, db, monkeypatch):
    from tests.test_assets import setup_lead

    lead_id = setup_lead(client, db)
    asset = service.add_upload(
        db, uuid.UUID(lead_id), "menu.bin", "application/octet-stream", (FIX / "no_text.pdf").read_bytes(), "qa"
    )
    assert asset.kind == AssetKind.pdf
    bodies: list = []
    provider = deepseek(monkeypatch, bodies)
    monkeypatch.setattr(service, "get_provider", lambda: provider)
    analysis, created = service.run_analysis(db, asset, engine="provider")
    assert created and analysis.status == AnalysisStatus.needs_review
    urls = image_urls(bodies[-1])
    assert urls and all(url.startswith("data:image/png;base64,") for url in urls)
