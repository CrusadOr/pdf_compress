"""Compress a PDF to a specified maximum file size."""

import argparse
import logging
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
    executable: str, source: Path, target: Path, dpi: int, *, force_jpeg: bool
) -> int:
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
        "-dDownsampleColorImages=true",
        "-dColorImageDownsampleType=/Bicubic",
        "-dColorImageDownsampleThreshold=1.0",
        f"-dColorImageResolution={dpi}",
        "-dDownsampleGrayImages=true",
        "-dGrayImageDownsampleType=/Bicubic",
        "-dGrayImageDownsampleThreshold=1.0",
        f"-dGrayImageResolution={dpi}",
        "-dDownsampleMonoImages=true",
        "-dMonoImageDownsampleThreshold=1.0",
        f"-dMonoImageResolution={2 * dpi}",
    ]
    if force_jpeg:
        command.extend([
            "-dAutoFilterColorImages=false",
            "-dAutoFilterGrayImages=false",
            "-dColorImageFilter=/DCTEncode",
            "-dGrayImageFilter=/DCTEncode",
            "-dPassThroughJPEGImages=false",
            "-dPassThroughJPXImages=false",
        ])
    command.extend([
        f"-sOutputFile={target}",
        "-f",
        str(source),
    ])
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        details = (result.stderr + "\n" + result.stdout).strip()
        raise RuntimeError(f"Ghostscript failed at {dpi} DPI:\n{details}")
    size = target.stat().st_size
    logger.info("%d DPI: %.3f MB", dpi, size / MB)
    return size


def search_resolution(
    executable: str,
    source: Path,
    best: Path,
    limit: int,
    min_dpi: int,
    max_dpi: int,
    *,
    force_jpeg: bool,
) -> tuple[int | None, int]:
    trial = best.with_name("trial.pdf")
    smallest = source.stat().st_size

    # Probe decreasing resolutions, then refine the first successful interval.
    # PDF size is only approximately monotonic in image resolution.
    step = max(1, (max_dpi - min_dpi + 3) // 4)
    resolutions = list(range(max_dpi, min_dpi, -step)) + [min_dpi]
    upper = max_dpi
    selected = None
    for dpi in resolutions:
        size = compress_images(executable, source, trial, dpi, force_jpeg=force_jpeg)
        smallest = min(smallest, size)
        if size <= limit:
            trial.replace(best)
            selected = dpi
            break
        upper = dpi - 1

    if selected is None:
        return None, smallest

    lower = selected + 1
    while lower <= upper:
        dpi = (lower + upper) // 2
        size = compress_images(executable, source, trial, dpi, force_jpeg=force_jpeg)
        smallest = min(smallest, size)
        if size <= limit:
            trial.replace(best)
            selected = dpi
            lower = dpi + 1
        else:
            upper = dpi - 1

    return selected, smallest


def compress_pdf(
    input_path: str | Path,
    output_path: str | Path,
    max_size_mb: float | Decimal,
    *,
    min_dpi: int = 72,
    max_dpi: int = 300,
    ghostscript: str | None = None,
) -> Path:
    """Return the output path on success, or raise if the size limit cannot be met."""
    limit = size_limit_bytes(max_size_mb)
    if not 1 <= min_dpi <= max_dpi:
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
            selected, smallest = search_resolution(
                executable, base, best, limit, min_dpi, max_dpi, force_jpeg=False
            )
            if selected is None:
                logger.info("Trying stronger JPEG compression for color and grayscale images.")
                selected, jpeg_smallest = search_resolution(
                    executable, base, best, limit, min_dpi, max_dpi, force_jpeg=True
                )
                smallest = min(smallest, jpeg_smallest)
            if selected is None:
                raise RuntimeError(
                    f"Cannot meet the limit with the tested resolutions "
                    f"({min_dpi}-{max_dpi} DPI). Smallest result: {smallest} bytes. "
                    "Try a lower --min-dpi or a larger size limit."
                )

            logger.info("Selected resolution: %d DPI (%d DPI monochrome)", selected, 2 * selected)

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
    parser.add_argument("--max-dpi", type=int, default=300, help="Maximum image resolution (default: 300)")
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
