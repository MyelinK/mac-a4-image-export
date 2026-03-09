---
name: mac-a4-image-export
description: Batch-export a macOS folder tree of PDFs, Word documents (.docx), Excel workbooks (.xlsx), and existing PNG/JPEG files into portrait A4 images. Use when Codex needs to recursively scan a directory, render PDF/Word/Excel pages into 300 DPI 2480x3508 PNGs via Quick Look, AppKit, and WebKit, preserve subfolder structure, copy existing images unchanged, and emit a manifest.csv for verification.
---

# Mac A4 Image Export

Use the bundled script to convert an entire folder tree into portrait A4 images on macOS.

Keep the workflow deterministic: inspect the source folder, run the script once, then verify counts and sample outputs.

## Workflow

1. Confirm the environment.
   Run this skill only on macOS with `qlmanage`, `AppKit`, and `WebKit` available.
   Expect Python packages already present in this environment: `Pillow`, `PyPDF2`, `objc`, `AppKit`, `Foundation`.

2. Choose input and output roots.
   Pass a source directory with nested files and an output directory where the full export should be written.
   Assume the script will delete and recreate the output directory before writing results.

3. Run the script.

```bash
python3 scripts/export_a4_images.py --input "/path/to/source" --output "/path/to/output"
```

4. Verify the export.
   Open `manifest.csv` in the output root.
   Check the number of `converted` and `copied` rows.
   Spot-check a PDF page, a DOCX page, an XLSX page, and one copied image.

## Output Rules

- Render PDF, DOCX, and XLSX pages to `2480x3508` PNG at `300 DPI`.
- Keep every page on a white portrait A4 canvas, centered and scaled proportionally without cropping.
- Preserve folder structure under the output root.
- Copy existing `png/jpg/jpeg` files unchanged.
- Ignore hidden files such as `.DS_Store`.
- Write `manifest.csv` at the output root.

## Naming Rules

- Name converted pages as `original-stem__p001.png`, `__p002.png`, and so on.
- Append the source extension before the page suffix when a folder contains same-stem document files with different extensions.
  Example: `foo.pdf` -> `foo__pdf__p001.png`, `foo.docx` -> `foo__docx__p001.png`.
- Keep copied image filenames unchanged.

## Format Handling

- Render PDFs page by page with `NSPDFImageRep`.
- Render DOCX and XLSX through Quick Look HTML previews plus WebKit off-screen rendering.
- Split DOCX pages using Quick Look form-feed page breaks.
- Split XLSX pages using Quick Look page labels such as `第 1 页，共 2 页`.

### scripts/
- `scripts/export_a4_images.py`: full batch exporter for recursive A4 image generation.
