# SPDX-License-Identifier: MIT
"""Compress a PDF to a specified maximum file size."""

import argparse
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

MB = 1_000_000
logger = logging.getLogger(__name__)


def size_limit_bytes(max_size_mb: float | Decimal) -> int:
    try:
        value = Decimal(str(max_size_mb))
        if value.is_finite() and value > 0:
            limit = int(value * MB)
            if limit > 0:
                return limit
    except InvalidOperation:
        pass
    raise ValueError("Maximum size must be a positive number of MB.")


def find_ghostscript(executable: str | None = None) -> str:
    if executable:
        path = shutil.which(executable)
        if path:
            return path
        raise FileNotFoundError(f"Ghostscript executable not found: {executable}")

    for name in ("gswin64c", "gswin32c", "gs"):
        path = shutil.which(name)
        if path:
            return path

    # The Windows installer does not always add Ghostscript to PATH.
    if os.name == "nt":
        installations = []
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(variable)
            if root:
                installations.extend((Path(root) / "gs").glob("gs*/bin/gswin*c.exe"))
        if installations:
            return str(max(installations, key=lambda path: path.stat().st_mtime))

        # TeX Live ships Ghostscript and exposes it through the rungs wrapper.
        path = shutil.which("rungs")
        if path:
            return path

    raise FileNotFoundError(
        "Ghostscript is required for image compression. Install it from "
        "https://ghostscript.com/releases/gsdnld.html or use --ghostscript PATH."
    )


def compress_images(
    executable: str, source: Path, target: Path, dpi: int | None, quantization: int
) -> int:
    # Ghostscript QFactor: smaller values retain more detail. Use full chroma
    # resolution so that colored text and small details remain sharp.
    image_dict = (
        f"<< /QFactor {quantization / 100:.2f} /Blend 1 "
        "/HSamples [1 1 1 1] /VSamples [1 1 1 1] >>"
    )
    settings = (
        f"<< /ColorImageDict {image_dict} /GrayImageDict {image_dict} >> "
        "setdistillerparams"
    )
    command = [
        executable,
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.7",
        "-dSAFER",
        "-dNOPAUSE",
        "-dBATCH",
        "-dQUIET",
        "-dPDFSTOPONERROR",
        "-dAutoRotatePages=/None",
        "-dAutoFilterColorImages=false",
        "-dAutoFilterGrayImages=false",
        "-dColorImageFilter=/DCTEncode",
        "-dGrayImageFilter=/DCTEncode",
        "-dPassThroughJPEGImages=false",
        "-dPassThroughJPXImages=false",
    ]
    for kind in ("Color", "Gray", "Mono"):
        command.append(f"-dDownsample{kind}Images={str(dpi is not None).lower()}")
        if dpi is not None:
            resolution = 2 * dpi if kind == "Mono" else dpi
            command.extend([
                f"-d{kind}ImageResolution={resolution}",
                f"-d{kind}ImageDownsampleThreshold=1.0",
            ])
            if kind != "Mono":
                command.append(f"-d{kind}ImageDownsampleType=/Bicubic")
    command.extend([f"-sOutputFile={target}", "-c", settings, "-f", str(source)])
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        details = (result.stderr + "\n" + result.stdout).strip()
        raise RuntimeError(f"Ghostscript failed:\n{details}")
    size = target.stat().st_size
    resolution_label = "Original resolution" if dpi is None else f"{dpi} DPI"
    logger.info("%s, JPEG QFactor %.2f: %.3f MB", resolution_label, quantization / 100, size / MB)
    return size


def search_compression(
    executable: str, source: Path, best: Path, limit: int, min_dpi: int, max_dpi: int | None
) -> tuple[bool, int]:
    trial = best.with_name("trial.pdf")
    smallest = source.stat().st_size

    def attempt(dpi: int | None, quantization: int) -> bool:
        nonlocal smallest
        size = compress_images(executable, source, trial, dpi, quantization)
        smallest = min(smallest, size)
        if size <= limit:
            trial.replace(best)
            return True
        return False

    # Preserve native resolution whenever JPEG compression alone is sufficient.
    # QFactor runs from 0.01 (highest quality) to 1.00 (stronger compression).
    selected_dpi = None
    if attempt(None, 1):
        selected_quality = 1
    elif attempt(None, 100):
        selected_quality = 100
    else:
        # Only downsample once JPEG compression at native resolution is exhausted.
        if max_dpi is None:
            import pymupdf

            max_dpi = min_dpi
            with pymupdf.open(source) as document:
                for page in document:
                    for image in page.get_image_info():
                        a, b, c, d, _, _ = image["transform"]
                        width = math.hypot(a, b)
                        height = math.hypot(c, d)
                        if width > 0 and height > 0:
                            dpi = max(image["width"] / width, image["height"] / height) * 72
                            max_dpi = max(max_dpi, math.ceil(dpi))
        step = max(1, (max_dpi - min_dpi + 3) // 4)
        resolutions = list(range(max_dpi, min_dpi, -step)) + [min_dpi]
        upper = max_dpi
        for dpi in resolutions:
            if attempt(dpi, 100):
                selected_dpi = dpi
                break
            upper = dpi - 1
        if selected_dpi is None:
            return False, smallest

        lower = selected_dpi + 1
        while lower <= upper:
            dpi = (lower + upper) // 2
            if attempt(dpi, 100):
                selected_dpi = dpi
                lower = dpi + 1
            else:
                upper = dpi - 1
        selected_quality = 100

    # Refine the JPEG quality at the selected resolution. Keep only candidates
    # that actually meet the byte limit, since file sizes are approximate.
    lower, upper = 1, selected_quality - 1
    while lower <= upper:
        quantization = (lower + upper) // 2
        if attempt(selected_dpi, quantization):
            selected_quality = quantization
            upper = quantization - 1
        else:
            lower = quantization + 1

    resolution_label = "original resolution" if selected_dpi is None else f"{selected_dpi} DPI"
    logger.info("Selected: %s, JPEG QFactor %.2f", resolution_label, selected_quality / 100)
    return True, smallest


def compress_pdf(
    input_path: str | Path,
    output_path: str | Path,
    max_size_mb: float | Decimal,
    *,
    min_dpi: int = 72,
    max_dpi: int | None = None,
    ghostscript: str | None = None,
) -> Path:
    """Return the output path on success, or raise if the size limit cannot be met."""
    limit = size_limit_bytes(max_size_mb)
    if min_dpi < 1 or (max_dpi is not None and max_dpi < min_dpi):
        raise ValueError("DPI must satisfy 1 <= min_dpi <= max_dpi.")

    source = Path(input_path).resolve(strict=True)
    output = Path(output_path).resolve()
    if source == output or (output.exists() and source.samefile(output)):
        raise ValueError("Input and output must be different files.")

    try:
        import pymupdf
    except ImportError as error:
        raise RuntimeError("Install PyMuPDF with: python -m pip install -r requirements.txt") from error

    original_size = source.stat().st_size
    logger.info("Original: %.3f MB; limit: %d bytes", original_size / MB, limit)

    # Keep intermediate files beside the output so the final rename is atomic.
    with tempfile.TemporaryDirectory(prefix="pdf-compress-", dir=output.parent) as directory:
        work = Path(directory)
        best = work / "best.pdf"

        with pymupdf.open(source) as document:
            if not document.is_pdf or document.page_count == 0:
                raise ValueError("Input must be a PDF containing at least one page.")
            if document.needs_pass:
                raise ValueError("Password-protected PDFs are not supported.")
            page_count = document.page_count

            if original_size <= limit:
                shutil.copyfile(source, best)
            else:
                document.save(best, garbage=4, deflate=True, use_objstms=1)
                logger.info("Lossless optimization: %.3f MB", best.stat().st_size / MB)

        if best.stat().st_size > limit:
            executable = find_ghostscript(ghostscript)
            optimized = work / "optimized.pdf"
            best.replace(optimized)
            # Every attempt starts from the same PDF to avoid accumulating image loss.
            base = optimized if optimized.stat().st_size < original_size else source
            success, smallest = search_compression(
                executable, base, best, limit, min_dpi, max_dpi
            )
            if not success:
                raise RuntimeError(
                    f"Cannot meet the limit with the tested JPEG qualities and resolutions "
                    f"(minimum {min_dpi} DPI). Smallest result: {smallest} bytes. "
                    "Try a lower --min-dpi or a larger size limit."
                )

        # Publish only a readable PDF with all pages and a verified byte count.
        with pymupdf.open(best) as result:
            if not result.is_pdf or result.needs_pass or result.page_count != page_count:
                raise RuntimeError("The resulting PDF failed validation.")
        final_size = best.stat().st_size
        if final_size > limit:
            raise RuntimeError(f"Result exceeds the limit: {final_size} > {limit} bytes.")
        best.replace(output)

    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Input PDF file")
    parser.add_argument("max_size_mb", type=Decimal, help="Maximum size in MB (1 MB = 1,000,000 bytes)")
    parser.add_argument("-o", "--output", type=Path, help="Output PDF (default: INPUT_compressed.pdf)")
    parser.add_argument("--min-dpi", type=int, default=72, help="Minimum image resolution (default: 72)")
    parser.add_argument("--max-dpi", type=int, help="Maximum fallback downsampling resolution (default: derived from original images)")
    parser.add_argument("--ghostscript", help="Path to the Ghostscript executable")
    args = parser.parse_args()
    output = args.output or args.input.with_name(f"{args.input.stem}_compressed.pdf")

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        result = compress_pdf(
            args.input,
            output,
            args.max_size_mb,
            min_dpi=args.min_dpi,
            max_dpi=args.max_dpi,
            ghostscript=args.ghostscript,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    size = result.stat().st_size
    print(f"Saved: {result} ({size} bytes, {size / MB:.3f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
