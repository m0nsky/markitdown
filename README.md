# MarkItDown

Fork of [microsoft/markitdown](https://github.com/microsoft/markitdown) with improved YouTube transcript formatting.

For base markitdown documentation, see the `main` branch or the upstream repository.

## Changes in this branch

### Improved YouTube transcript formatting

The upstream YouTube converter joins all transcript segments into a single unbroken line. This fork replaces that with a multi-step formatting pipeline:

1. **Punctuation restoration** -- Uses `deepmultilingualpunctuation` (an ML model) to restore periods, commas, question marks, and capitalization to the raw transcript text. YouTube auto-generated captions typically have no punctuation at all.

2. **Dynamic paragraph detection** -- Analyzes start-to-start timing gaps between transcript segments. Each speaker has a different cadence, so the threshold is calculated per video using a configurable percentile of the gap distribution. Gaps above the threshold indicate natural pauses in speech and become paragraph breaks.

3. **Sentence-boundary snapping** -- Paragraph breaks are snapped to the nearest sentence boundary (within a 200-character window) so paragraphs don't split mid-sentence. This relies on the punctuation restored in step 1.

4. **Sentence detection (optional)** -- Inserts line breaks at sentence boundaries within paragraphs.

### Structured metadata on results

`DocumentConverterResult` now has an optional `metadata` dict. The YouTube converter populates it with: `title`, `video_id`, `url`, `keywords` (list), `description`, `runtime`, `views`, and `transcript`.

### Dependency fixes

- `youtube-transcript-api` pinned to `==1.2.4` (upstream had `~=1.0.0` which only allowed 1.0.x)
- `deepmultilingualpunctuation` pinned to `==1.0.1`
- `transformers` pinned to `==5.1.0`
- `torch` pinned to `==2.10.0`
- Compatibility fix for newer `transformers` versions where `grouped_entities` was replaced by `aggregation_strategy`

## Converter parameters (kwargs)

These are passed through `MarkItDown().convert(url, **kwargs)`:

| Parameter | Type | Default | Description |
|---|---|---|---|
| `youtube_transcript_paragraph_percentile` | float | `95.0` | Percentile of timing gaps used as the paragraph break threshold. Lower = more paragraphs, higher = fewer. |
| `youtube_transcript_paragraph_gap` | float | None | Fixed paragraph gap override in seconds. When set, disables dynamic percentile detection. |
| `youtube_transcript_sentence_detection` | bool | `False` | Insert line breaks at sentence boundaries within paragraphs. |
| `youtube_transcript_restore_punctuation` | bool | `True` | Restore punctuation and capitalization using the ML model. Requires `deepmultilingualpunctuation`. Falls back gracefully if unavailable. |
| `youtube_transcript_languages` | list | `["en"]` | Language codes for transcript fetching. |

## Wrapper script

`scripts/youtube_to_markdown.py` is a CLI tool that converts YouTube videos and saves the transcript and metadata as separate files.

### Usage

```
python scripts/youtube_to_markdown.py URL [URL...] [options]
python scripts/youtube_to_markdown.py --urls-file urls.txt [options]
```

### Options

```
positional arguments:
  urls                    YouTube video URLs

options:
  --urls-file FILE        File with one URL per line (# comments supported)
  --output-dir, -o DIR    Output directory (default: current directory)
  --paragraph-percentile  Percentile threshold for paragraph breaks (default: 95.0)
  --paragraph-gap SECS    Fixed gap override (disables dynamic detection)
  --sentence-detection    Enable line breaks at sentence boundaries
  --no-punctuation-restoration  Disable ML punctuation/capitalization restoration
  --quiet, -q             Suppress progress logging
```

### Output

For each video, two files are created:

- `{title}.md` -- Formatted transcript with a title heading
- `{title}.json` -- Video metadata (title, video_id, url, keywords, description, runtime, views)

### Examples

```bash
# Default settings (dynamic paragraph detection, punctuation restoration on)
python scripts/youtube_to_markdown.py "https://www.youtube.com/watch?v=VIDEO_ID"

# With sentence-level line breaks
python scripts/youtube_to_markdown.py "https://www.youtube.com/watch?v=VIDEO_ID" --sentence-detection

# More paragraph breaks (lower percentile)
python scripts/youtube_to_markdown.py "https://www.youtube.com/watch?v=VIDEO_ID" --paragraph-percentile 90

# Batch processing from a file
python scripts/youtube_to_markdown.py --urls-file playlist.txt -o ./output

# Without punctuation restoration (raw transcript, paragraphs only)
python scripts/youtube_to_markdown.py "https://www.youtube.com/watch?v=VIDEO_ID" --no-punctuation-restoration
```

## Installation

```bash
git clone https://github.com/<your-username>/markitdown.git
cd markitdown
git checkout feature/improved-youtube-transcript
pip install -e 'packages/markitdown[all]'
pip install deepmultilingualpunctuation
```
