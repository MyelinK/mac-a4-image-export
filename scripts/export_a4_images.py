#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import objc
from AppKit import (
    NSApplication,
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSColor,
    NSGraphicsContext,
    NSMakeRect,
    NSPNGFileType,
    NSRectFill,
    NSPDFImageRep,
)
from Foundation import NSBundle, NSDate, NSObject, NSRunLoop, NSURL
from PIL import Image, ImageChops
from PyPDF2 import PdfReader


A4_WIDTH_PX = 2480
A4_HEIGHT_PX = 3508
PREVIEW_SCALE = 4
SUPPORTED_DOC_EXTS = {".pdf", ".docx", ".xlsx"}
SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg"}
PAGE_LABEL_RE = re.compile(r"第\s*(\d+)\s*页\s*[，,]?\s*共\s*(\d+)\s*页")
QLMANAGE = shutil.which("qlmanage")


def eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def natural_key(text: str) -> list[object]:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", text)]


def rel_sort_key(root: Path, path: Path) -> list[list[object]]:
    return [natural_key(part) for part in path.relative_to(root).parts]


def list_supported_files(root: Path) -> list[Path]:
    files = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and not path.name.startswith(".")
        and path.suffix.lower() in SUPPORTED_DOC_EXTS.union(SUPPORTED_IMAGE_EXTS)
    ]
    return sorted(files, key=lambda path: rel_sort_key(root, path))


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def fit_rect(src_w: float, src_h: float, dst_w: int, dst_h: int) -> tuple[int, int, int, int]:
    if src_w <= 0 or src_h <= 0:
        return 0, 0, dst_w, dst_h
    scale = min(dst_w / src_w, dst_h / src_h)
    width = max(1, int(round(src_w * scale)))
    height = max(1, int(round(src_h * scale)))
    left = (dst_w - width) // 2
    top = (dst_h - height) // 2
    return left, top, width, height


def trim_white_border(image: Image.Image, threshold: int = 248) -> Image.Image:
    if image.mode != "RGB":
        image = image.convert("RGB")
    bg = Image.new("RGB", image.size, (255, 255, 255))
    diff = ImageChops.difference(image, bg)
    diff = diff.point(lambda value: 255 if value > (255 - threshold) else 0)
    bbox = diff.getbbox()
    return image.crop(bbox) if bbox else image


def save_a4_canvas(content: Image.Image, output_path: Path) -> None:
    content = trim_white_border(content)
    canvas = Image.new("RGB", (A4_WIDTH_PX, A4_HEIGHT_PX), (255, 255, 255))
    left, top, width, height = fit_rect(content.width, content.height, A4_WIDTH_PX, A4_HEIGHT_PX)
    resized = content.resize((width, height), Image.Resampling.LANCZOS)
    canvas.paste(resized, (left, top))
    ensure_parent(output_path)
    canvas.save(output_path, format="PNG", dpi=(300, 300))


def nsdata_to_bytes(data) -> bytes:
    return bytes(data)


def render_pdf_rep_page(rep, page_index: int, src_w: float, src_h: float) -> Image.Image:
    rep.setCurrentPage_(page_index)
    bitmap = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None,
        A4_WIDTH_PX,
        A4_HEIGHT_PX,
        8,
        4,
        True,
        False,
        NSCalibratedRGBColorSpace,
        0,
        0,
    )
    context = NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(context)
    NSColor.whiteColor().set()
    NSRectFill(NSMakeRect(0, 0, A4_WIDTH_PX, A4_HEIGHT_PX))
    left, top, width, height = fit_rect(src_w, src_h, A4_WIDTH_PX, A4_HEIGHT_PX)
    rep.drawInRect_(NSMakeRect(left, top, width, height))
    NSGraphicsContext.restoreGraphicsState()
    png_data = bitmap.representationUsingType_properties_(NSPNGFileType, None)
    return Image.open(io.BytesIO(nsdata_to_bytes(png_data))).convert("RGB")


@dataclass
class ManifestRow:
    source_rel: str
    source_abs: str
    page: str
    output_rel: str
    output_abs: str
    action: str
    status: str
    message: str


@dataclass
class PreviewInfo:
    width: int
    height: int
    base_height: int
    html_text: str
    formfeed_count: int


class PreviewLoadDelegate(NSObject):
    def init(self):
        self = objc.super(PreviewLoadDelegate, self).init()
        if self is None:
            return None
        self.done = False
        self.success = False
        self.error = ""
        return self

    def webView_didFinishLoadForFrame_(self, webview, frame):
        if frame == webview.mainFrame():
            self.success = True
            self.done = True

    def webView_didFailLoadWithError_forFrame_(self, webview, error, frame):
        self.error = str(error)
        self.done = True

    def webView_didFailProvisionalLoadWithError_forFrame_(self, webview, error, frame):
        self.error = str(error)
        self.done = True


def load_webkit():
    bundle = NSBundle.bundleWithPath_("/System/Library/Frameworks/WebKit.framework")
    if bundle is None or not bundle.load():
        raise RuntimeError("Unable to load macOS WebKit framework.")
    return objc.lookUpClass("WebView"), objc.lookUpClass("NSURLRequest")


class PreviewRenderer:
    def __init__(self) -> None:
        NSApplication.sharedApplication()
        self.webview_cls, self.url_request_cls = load_webkit()

    def render_preview_pages(self, preview_dir: Path, kind: str) -> list[Image.Image]:
        html_path = preview_dir / "Preview.html"
        if not html_path.exists():
            raise RuntimeError(f"Preview.html missing in {preview_dir}")
        info = self._preview_info(preview_dir, html_path, kind)
        webview, delegate = self._load_html(html_path, info.width, info.height)
        try:
            page_bounds = self._segment_bounds(webview, kind, info)
            full_image = self._render_full_preview_image(webview, info.width, info.height)
            images = []
            for top, bottom in page_bounds:
                cropped = self._crop_segment(full_image, top, bottom, info.height)
                images.append(cropped)
            return images
        finally:
            webview.setFrameLoadDelegate_(None)

    def _preview_info(self, preview_dir: Path, html_path: Path, kind: str) -> PreviewInfo:
        plist_path = preview_dir / "PreviewProperties.plist"
        width = 900
        height = 1200
        base_height = height
        if plist_path.exists():
            with plist_path.open("rb") as handle:
                props = plistlib.load(handle)
            width = int(props.get("Width") or width)
            height = int(props.get("Height") or height)
            base_height = height
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
        viewport = re.search(r'<meta name="viewport" content="width=(\d+)', html_text)
        if viewport:
            width = max(width, int(viewport.group(1)))
        formfeed_count = html_text.count("\f")
        if kind == "docx" and formfeed_count > 0:
            height = max(height, base_height * (formfeed_count + 1))
        return PreviewInfo(
            width=width,
            height=height,
            base_height=base_height,
            html_text=html_text,
            formfeed_count=formfeed_count,
        )

    def _load_html(self, html_path: Path, width: int, height: int):
        delegate = PreviewLoadDelegate.alloc().init()
        webview = self.webview_cls.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
        webview.setFrameLoadDelegate_(delegate)
        url = NSURL.fileURLWithPath_(str(html_path))
        request = self.url_request_cls.requestWithURL_(url)
        webview.mainFrame().loadRequest_(request)
        deadline = time.time() + 15
        while not delegate.done and time.time() < deadline:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
        if not delegate.success:
            raise RuntimeError(delegate.error or f"WebKit failed to load {html_path}")
        for _ in range(3):
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
        return webview, delegate

    def _segment_bounds(self, webview, kind: str, info: PreviewInfo) -> list[tuple[float, float]]:
        if kind == "docx":
            if info.formfeed_count > 0 and info.base_height > 0:
                segments = []
                for page_index in range(info.formfeed_count + 1):
                    top = float(page_index * info.base_height)
                    bottom = float(min(info.height, (page_index + 1) * info.base_height))
                    if bottom - top >= 8:
                        segments.append((top, bottom))
                if segments:
                    return segments
            return [(0.0, float(info.height))]
        markers = self._run_js(webview, self._xlsx_markers_js())
        if markers:
            deduped = self._dedupe_xlsx_markers(markers)
            return self._bounds_from_markers(deduped, info.height, use_header_tops=True)
        return [(0.0, float(info.height))]

    @staticmethod
    def _dedupe_xlsx_markers(markers: list[dict[str, float]]) -> list[dict[str, float]]:
        by_page: dict[int, dict[str, float]] = {}
        for marker in markers:
            page_number = int(marker["page"])
            existing = by_page.get(page_number)
            if existing is None or float(marker["top"]) < float(existing["top"]):
                by_page[page_number] = marker
        return [by_page[key] for key in sorted(by_page)]

    def _bounds_from_markers(
        self,
        markers: list[dict[str, float]],
        total_height: int,
        *,
        use_header_tops: bool = False,
    ) -> list[tuple[float, float]]:
        boundaries = [0.0]
        if use_header_tops:
            boundaries.extend(float(marker["top"]) for marker in markers[1:])
        else:
            for marker in markers:
                boundaries.append(float(marker["top"]))
                boundaries.append(float(marker["bottom"]))
        boundaries.append(float(total_height))
        cleaned = sorted(max(0.0, min(float(total_height), value)) for value in boundaries)
        segments: list[tuple[float, float]] = []
        start = cleaned[0]
        for end in cleaned[1:]:
            if end - start >= 8:
                segments.append((start, end))
            start = end
        if not segments:
            return [(0.0, float(total_height))]
        return segments

    def _render_full_preview_image(self, webview, width: int, height: int) -> Image.Image:
        doc_view = webview.mainFrame().frameView().documentView()
        pdf_data = doc_view.dataWithPDFInsideRect_(doc_view.bounds())
        rep = NSPDFImageRep.imageRepWithData_(pdf_data)
        bitmap = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None,
            width * PREVIEW_SCALE,
            height * PREVIEW_SCALE,
            8,
            4,
            True,
            False,
            NSCalibratedRGBColorSpace,
            0,
            0,
        )
        context = NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.setCurrentContext_(context)
        NSColor.whiteColor().set()
        NSRectFill(NSMakeRect(0, 0, width * PREVIEW_SCALE, height * PREVIEW_SCALE))
        rep.drawInRect_(NSMakeRect(0, 0, width * PREVIEW_SCALE, height * PREVIEW_SCALE))
        NSGraphicsContext.restoreGraphicsState()
        png_data = bitmap.representationUsingType_properties_(NSPNGFileType, None)
        return Image.open(io.BytesIO(nsdata_to_bytes(png_data))).convert("RGB")

    def _crop_segment(self, image: Image.Image, top: float, bottom: float, height: int) -> Image.Image:
        top_px = max(0, min(image.height - 1, int(math.floor(top / height * image.height))))
        bottom_px = max(top_px + 1, min(image.height, int(math.ceil(bottom / height * image.height))))
        cropped = image.crop((0, top_px, image.width, bottom_px))
        return trim_white_border(cropped)

    def _run_js(self, webview, script: str) -> list[dict[str, float]]:
        result = webview.stringByEvaluatingJavaScriptFromString_(script)
        if not result:
            return []
        return json.loads(str(result))

    @staticmethod
    def _xlsx_markers_js() -> str:
        return r"""
            (function () {
              var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              var markers = [];
              var regex = /第\s*(\d+)\s*页\s*[，,]?\s*共\s*(\d+)\s*页/g;
              while (walker.nextNode()) {
                var node = walker.currentNode;
                if (!node.nodeValue) {
                  continue;
                }
                regex.lastIndex = 0;
                var match;
                while ((match = regex.exec(node.nodeValue)) !== null) {
                  var range = document.createRange();
                  range.setStart(node, match.index);
                  range.setEnd(node, match.index + match[0].length);
                  var rect = range.getBoundingClientRect();
                  markers.push({
                    top: rect.top,
                    bottom: rect.bottom,
                    page: parseInt(match[1], 10),
                    total: parseInt(match[2], 10)
                  });
                }
              }
              markers.sort(function (a, b) { return a.page - b.page; });
              return JSON.stringify(markers);
            })();
        """


def qlpreview_dir(input_path: Path, workspace: Path) -> Path:
    if QLMANAGE is None:
        raise RuntimeError("qlmanage is not available on this Mac.")
    workspace.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [QLMANAGE, "-p", "-o", str(workspace), str(input_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"qlmanage failed for {input_path}: {stderr}")
    preview_dir = workspace / f"{input_path.name}.qlpreview"
    if not preview_dir.exists():
        raise RuntimeError(f"Quick Look output missing for {input_path}")
    return preview_dir


def render_pdf_pages(input_path: Path, output_dir: Path, output_stem: str) -> list[Path]:
    reader = PdfReader(str(input_path))
    rep = NSPDFImageRep.imageRepWithContentsOfURL_(NSURL.fileURLWithPath_(str(input_path)))
    if rep is None:
        raise RuntimeError(f"NSPDFImageRep failed to load {input_path}")
    written: list[Path] = []
    for page_index, page in enumerate(reader.pages, start=1):
        src_w = float(page.mediabox.width)
        src_h = float(page.mediabox.height)
        page_image = render_pdf_rep_page(rep, page_index - 1, src_w, src_h)
        output_path = output_dir / f"{output_stem}__p{page_index:03d}.png"
        save_a4_canvas(page_image, output_path)
        written.append(output_path)
    return written


def render_office_pages(input_path: Path, output_dir: Path, output_stem: str, renderer: PreviewRenderer) -> list[Path]:
    with tempfile.TemporaryDirectory(prefix="codex_qlpreview_") as temp_dir:
        preview_dir = qlpreview_dir(input_path, Path(temp_dir))
        preview_images = renderer.render_preview_pages(preview_dir, input_path.suffix.lower().lstrip("."))
    written: list[Path] = []
    for page_index, image in enumerate(preview_images, start=1):
        output_path = output_dir / f"{output_stem}__p{page_index:03d}.png"
        save_a4_canvas(image, output_path)
        written.append(output_path)
    return written


def copy_original_image(input_path: Path, output_path: Path) -> Path:
    ensure_parent(output_path)
    shutil.copy2(input_path, output_path)
    return output_path


def write_manifest(output_dir: Path, rows: Iterable[ManifestRow]) -> None:
    manifest_path = output_dir / "manifest.csv"
    ensure_parent(manifest_path)
    with manifest_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "source_rel",
                "source_abs",
                "page",
                "output_rel",
                "output_abs",
                "action",
                "status",
                "message",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row.source_rel,
                    row.source_abs,
                    row.page,
                    row.output_rel,
                    row.output_abs,
                    row.action,
                    row.status,
                    row.message,
                ]
            )


def build_output_stems(root: Path, files: list[Path]) -> dict[Path, str]:
    counts = Counter(
        (path.relative_to(root).parent, path.stem)
        for path in files
        if path.suffix.lower() in SUPPORTED_DOC_EXTS
    )
    stems: dict[Path, str] = {}
    for path in files:
        rel = path.relative_to(root)
        stem = path.stem
        if path.suffix.lower() in SUPPORTED_DOC_EXTS and counts[(rel.parent, path.stem)] > 1:
            stem = f"{stem}__{path.suffix.lower().lstrip('.')}"
        stems[path] = stem
    return stems


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Export PDFs, DOCX, and XLSX to portrait A4 PNGs.")
    parser.add_argument("--input", required=True, type=Path, help="Root folder to scan.")
    parser.add_argument("--output", required=True, type=Path, help="Output root folder.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    input_root = args.input.expanduser().resolve()
    output_root = args.output.expanduser().resolve()

    if not input_root.exists() or not input_root.is_dir():
        eprint(f"Input directory does not exist: {input_root}")
        return 2

    files = list_supported_files(input_root)
    if not files:
        eprint(f"No supported files found in {input_root}")
        return 1

    if output_root.exists():
        shutil.rmtree(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    output_stems = build_output_stems(input_root, files)
    renderer = PreviewRenderer()
    manifest_rows: list[ManifestRow] = []
    failures = 0

    for index, source_path in enumerate(files, start=1):
        rel_path = source_path.relative_to(input_root)
        target_dir = output_root / rel_path.parent
        ext = source_path.suffix.lower()
        output_stem = output_stems[source_path]
        print(f"[{index}/{len(files)}] {rel_path}")
        try:
            if ext == ".pdf":
                outputs = render_pdf_pages(source_path, target_dir, output_stem)
                for page_index, output_path in enumerate(outputs, start=1):
                    manifest_rows.append(
                        ManifestRow(
                            source_rel=str(rel_path),
                            source_abs=str(source_path),
                            page=str(page_index),
                            output_rel=str(output_path.relative_to(output_root)),
                            output_abs=str(output_path),
                            action="converted",
                            status="ok",
                            message="pdf",
                        )
                    )
            elif ext in {".docx", ".xlsx"}:
                outputs = render_office_pages(source_path, target_dir, output_stem, renderer)
                for page_index, output_path in enumerate(outputs, start=1):
                    manifest_rows.append(
                        ManifestRow(
                            source_rel=str(rel_path),
                            source_abs=str(source_path),
                            page=str(page_index),
                            output_rel=str(output_path.relative_to(output_root)),
                            output_abs=str(output_path),
                            action="converted",
                            status="ok",
                            message=ext.lstrip("."),
                        )
                    )
            else:
                output_path = copy_original_image(source_path, target_dir / source_path.name)
                manifest_rows.append(
                    ManifestRow(
                        source_rel=str(rel_path),
                        source_abs=str(source_path),
                        page="",
                        output_rel=str(output_path.relative_to(output_root)),
                        output_abs=str(output_path),
                        action="copied",
                        status="ok",
                        message="original image",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            failures += 1
            manifest_rows.append(
                ManifestRow(
                    source_rel=str(rel_path),
                    source_abs=str(source_path),
                    page="",
                    output_rel="",
                    output_abs="",
                    action="error",
                    status="failed",
                    message=str(exc),
                )
            )
            eprint(f"FAILED {rel_path}: {exc}")

    write_manifest(output_root, manifest_rows)
    print(f"Done. Wrote manifest: {output_root / 'manifest.csv'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
