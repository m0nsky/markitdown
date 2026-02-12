#!/usr/bin/env python3
"""YouTube to Markdown converter.

Converts YouTube video transcripts to well-formatted markdown with proper
paragraph breaks and punctuation. Outputs a .md file (formatted transcript)
and a .json file (video metadata) for each video.

Transcript formatting pipeline:
  1. Fetch transcript segments via youtube-transcript-api
  2. Restore punctuation and capitalization via deepmultilingualpunctuation
  3. Detect paragraph breaks from timing gaps (dynamic per-speaker cadence)
  4. Snap break points to nearest sentence boundary
  5. Optionally add line breaks at sentence boundaries within paragraphs

Usage:
    python youtube_to_markdown.py URL [URL...] [options]
    python youtube_to_markdown.py --urls-file urls.txt [options]

Examples:
    # Single video, default settings (dynamic paragraphs at 95th percentile)
    python youtube_to_markdown.py "https://www.youtube.com/watch?v=abc123"

    # More paragraphs (lower percentile = more breaks)
    python youtube_to_markdown.py "https://www.youtube.com/watch?v=abc123" \\
        --sentence-detection --paragraph-percentile 90

    # Fixed threshold override instead of dynamic
    python youtube_to_markdown.py "https://www.youtube.com/watch?v=abc123" \\
        --paragraph-gap 4.0

    # Batch from file
    python youtube_to_markdown.py --urls-file playlist_urls.txt -o ./output
"""

import argparse
import json
import logging
import os
import re
import sys

from markitdown import MarkItDown


def sanitize_filename(name: str, max_length: int = 100) -> str:
    """Create a filesystem-safe filename from a string."""
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = name.strip(". ")
    if len(name) > max_length:
        name = name[:max_length].rstrip(". ")
    return name or "untitled"


def process_video(
    url: str,
    output_dir: str,
    paragraph_gap: float | None = None,
    paragraph_percentile: float = 95.0,
    sentence_detection: bool = False,
    restore_punctuation: bool = True,
) -> tuple[str, str]:
    """Process a single YouTube video URL into .md and .json files.

    Returns:
        Tuple of (md_path, json_path) for the created files.
    """
    kwargs: dict = {
        "youtube_transcript_paragraph_percentile": paragraph_percentile,
        "youtube_transcript_sentence_detection": sentence_detection,
        "youtube_transcript_restore_punctuation": restore_punctuation,
    }
    if paragraph_gap is not None:
        kwargs["youtube_transcript_paragraph_gap"] = paragraph_gap

    md = MarkItDown()
    result = md.convert(url, **kwargs)

    result_metadata = result.metadata or {}
    title = result_metadata.get("title", "untitled")
    transcript = result_metadata.get("transcript", "")
    video_id = result_metadata.get("video_id", "")

    # Build safe filename using title, fall back to video ID
    safe_name = sanitize_filename(title) if title else video_id or "untitled"

    # Save transcript as .md
    md_path = os.path.join(output_dir, f"{safe_name}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n{transcript}\n")

    # Save metadata as .json (exclude transcript — that's in the .md)
    json_metadata = {k: v for k, v in result_metadata.items() if k != "transcript"}
    json_path = os.path.join(output_dir, f"{safe_name}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(json_metadata, f, indent=2, ensure_ascii=False)

    return md_path, json_path


def main():
    parser = argparse.ArgumentParser(
        description="Convert YouTube video transcripts to formatted markdown (.md) and metadata (.json)"
    )
    parser.add_argument("urls", nargs="*", help="YouTube video URLs")
    parser.add_argument(
        "--urls-file",
        help="File with one YouTube URL per line (lines starting with # are ignored)",
    )
    parser.add_argument(
        "--output-dir", "-o", default=".", help="Output directory (default: current directory)"
    )
    parser.add_argument(
        "--paragraph-percentile",
        type=float,
        default=95.0,
        help="Percentile of timing gaps to use as paragraph break threshold (default: 95.0). "
             "Lower = more paragraphs, higher = fewer. Adapts to each speaker's cadence.",
    )
    parser.add_argument(
        "--paragraph-gap",
        type=float,
        default=None,
        help="Fixed paragraph gap override in seconds. When set, disables dynamic percentile detection.",
    )
    parser.add_argument(
        "--sentence-detection",
        action="store_true",
        help="Enable sentence boundary detection for line breaks within paragraphs",
    )
    parser.add_argument(
        "--no-punctuation-restoration",
        action="store_true",
        help="Disable ML-based punctuation and capitalization restoration",
    )
    parser.add_argument(
        "--quiet", "-q",
        action="store_true",
        help="Suppress progress logging (only show errors and output paths)",
    )

    args = parser.parse_args()

    # Configure logging
    log_level = logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="  [%(levelname)s] %(message)s",
    )

    urls = list(args.urls)
    if args.urls_file:
        with open(args.urls_file) as f:
            urls.extend(
                line.strip()
                for line in f
                if line.strip() and not line.strip().startswith("#")
            )

    if not urls:
        parser.error("No URLs provided. Pass URLs as arguments or use --urls-file.")

    os.makedirs(args.output_dir, exist_ok=True)

    success_count = 0
    fail_count = 0

    for url in urls:
        try:
            print(f"Processing: {url}")
            md_path, json_path = process_video(
                url,
                args.output_dir,
                paragraph_gap=args.paragraph_gap,
                paragraph_percentile=args.paragraph_percentile,
                sentence_detection=args.sentence_detection,
                restore_punctuation=not args.no_punctuation_restoration,
            )
            print(f"  -> {md_path}")
            print(f"  -> {json_path}")
            success_count += 1
        except Exception as e:
            print(f"  ERROR: {e}", file=sys.stderr)
            fail_count += 1

    print(f"\nDone: {success_count} succeeded, {fail_count} failed")


if __name__ == "__main__":
    main()
