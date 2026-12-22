# PDF Compress

Compress PDF files to a specified maximum file size while retaining as much image quality as possible.

PDF processing runs locally using PyMuPDF and Ghostscript.

## Installation

Requires Python 3.10 or later.

```powershell
python -m pip install -r requirements.txt
```

Install [Ghostscript](https://ghostscript.com/releases/gsdnld.html) for image compression. On Windows, the script automatically detects `gswin64c.exe`, `gswin32c.exe`, and the Ghostscript bundled with TeX Live (`rungs`). On Linux and macOS, it uses `gs`.

## Usage

```powershell
python compress_pdf.py "document.pdf" 5
```

The result is saved as `document_compressed.pdf` alongside the input. A limit of `5` means 5,000,000 bytes. Fractional limits such as `2.5` are supported.

Specify an output filename and optionally constrain the fallback image resolution.

```powershell
python compress_pdf.py "document.pdf" 5 -o "compressed.pdf" --min-dpi 72 --max-dpi 300
```

- `--min-dpi` sets the minimum fallback resolution (default: 72 DPI).
- `--max-dpi` sets the maximum fallback downsampling resolution. By default, the script derives it from the original images. Native-resolution JPEG compression is always attempted first.
- `--ghostscript` specifies the Ghostscript executable if it is installed in a custom location.

## Compression algorithm

1. Copy the original PDF if it already fits within the limit.
2. Apply lossless PDF structure optimization using PyMuPDF.
3. Try JPEG compression at the original image resolution, keeping full chroma resolution. Adapt Ghostscript's JPEG QFactor using binary search to find the highest tested quality that fits.
4. If JPEG compression alone is insufficient, gradually reduce image resolution and refine the highest usable DPI. Then optimize JPEG quality again at that resolution. Monochrome images use twice the selected DPI.
5. Verify the resulting PDF's page count and exact byte size before saving it.

Each compression attempt uses the same source PDF to avoid accumulated recompression losses. File size depends on document content, and the search prioritizes image resolution followed by JPEG quality. The output may be smaller than the limit if the maximum tested quality already fits.

The original PDF is preserved. An existing output file is replaced only after successful validation. If no tested combination meets the size limit, the script reports the smallest result and exits with an error. For very strict limits, a lower `--min-dpi`, such as 50, may help.

Lossy image compression can reduce visual quality. Text and vector elements generally remain vector-based. Documents with complex interactive elements or digital signatures should be checked after compression.

## Python API

```python
from compress_pdf import compress_pdf

path = compress_pdf("document.pdf", "compressed.pdf", max_size_mb=5)
print(path)
```

## License

The original source code of this project is licensed under the MIT License. See [LICENSE](LICENSE) for the full text.

The separately installed dependencies [PyMuPDF](https://github.com/pymupdf/PyMuPDF) and [Ghostscript](https://ghostscript.com/) are available under AGPL or commercial licenses from Artifex Software. Their respective license terms continue to apply. Distribution or network deployment of a combined application using the AGPL versions may require compliance with AGPL source-code and licensing obligations. See [Artifex licensing](https://artifex.com/licensing).
