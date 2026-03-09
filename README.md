# mac-a4-image-export

Codex skill for batch-exporting a macOS folder tree of PDFs, Word documents, Excel workbooks, and existing images into portrait A4 output.

## What It Does

- Recursively scans an input folder
- Renders PDF, DOCX, and XLSX pages to `2480x3508` portrait A4 PNGs
- Preserves subfolder structure in the output folder
- Copies existing `png/jpg/jpeg` files unchanged
- Writes a `manifest.csv` with per-file results

## Requirements

- macOS
- `qlmanage`
- Python 3
- PyObjC / `AppKit` / `WebKit`
- `Pillow`

## Usage

Run the bundled exporter directly:

```bash
python3 scripts/export_a4_images.py --input "/path/to/source" --output "/path/to/output"
```

The exporter deletes and recreates the output directory before writing results.

## Skill Files

- `SKILL.md`: skill metadata and workflow
- `agents/openai.yaml`: display metadata for the Codex app
- `scripts/export_a4_images.py`: batch exporter implementation

## Install As A Local Skill

Copy this folder into:

```bash
~/.codex/skills/mac-a4-image-export
```
