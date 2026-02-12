import json
import logging
import time
import re
import bs4
from typing import Any, BinaryIO, Dict, List, Union
from urllib.parse import parse_qs, urlparse, unquote

logger = logging.getLogger(__name__)

from .._base_converter import DocumentConverter, DocumentConverterResult
from .._stream_info import StreamInfo

# Optional YouTube transcription support
try:
    # Suppress some warnings on library import
    import warnings

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=SyntaxWarning)
        # Patch submitted upstream to fix the SyntaxWarning
        from youtube_transcript_api import YouTubeTranscriptApi

    IS_YOUTUBE_TRANSCRIPT_CAPABLE = True
except ModuleNotFoundError:
    IS_YOUTUBE_TRANSCRIPT_CAPABLE = False

# Optional punctuation restoration support
try:
    from deepmultilingualpunctuation import PunctuationModel

    IS_PUNCTUATION_CAPABLE = True
except ModuleNotFoundError:
    IS_PUNCTUATION_CAPABLE = False


ACCEPTED_MIME_TYPE_PREFIXES = [
    "text/html",
    "application/xhtml",
]

ACCEPTED_FILE_EXTENSIONS = [
    ".html",
    ".htm",
]


class YouTubeConverter(DocumentConverter):
    """Handle YouTube specially, focusing on the video title, description, and transcript."""

    def accepts(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,  # Options to pass to the converter
    ) -> bool:
        """
        Make sure we're dealing with HTML content *from* YouTube.
        """
        url = stream_info.url or ""
        mimetype = (stream_info.mimetype or "").lower()
        extension = (stream_info.extension or "").lower()

        url = unquote(url)
        url = url.replace(r"\?", "?").replace(r"\=", "=")

        if not url.startswith("https://www.youtube.com/watch?"):
            # Not a YouTube URL
            return False

        if extension in ACCEPTED_FILE_EXTENSIONS:
            return True

        for prefix in ACCEPTED_MIME_TYPE_PREFIXES:
            if mimetype.startswith(prefix):
                return True

        # Not HTML content
        return False

    def convert(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,  # Options to pass to the converter
    ) -> DocumentConverterResult:
        # Parse the stream
        encoding = "utf-8" if stream_info.charset is None else stream_info.charset
        soup = bs4.BeautifulSoup(file_stream, "html.parser", from_encoding=encoding)

        # Read the meta tags
        metadata: Dict[str, str] = {}

        if soup.title and soup.title.string:
            metadata["title"] = soup.title.string

        for meta in soup(["meta"]):
            if not isinstance(meta, bs4.Tag):
                continue

            for a in meta.attrs:
                if a in ["itemprop", "property", "name"]:
                    key = str(meta.get(a, ""))
                    content = str(meta.get("content", ""))
                    if key and content:  # Only add non-empty content
                        metadata[key] = content
                    break

        # Try reading the description
        try:
            for script in soup(["script"]):
                if not isinstance(script, bs4.Tag):
                    continue
                if not script.string:  # Skip empty scripts
                    continue
                content = script.string
                if "ytInitialData" in content:
                    match = re.search(r"var ytInitialData = ({.*?});", content)
                    if match:
                        data = json.loads(match.group(1))
                        attrdesc = self._findKey(data, "attributedDescriptionBodyText")
                        if attrdesc and isinstance(attrdesc, dict):
                            metadata["description"] = str(attrdesc.get("content", ""))
                    break
        except Exception as e:
            logger.error("Error extracting description: %s", e)

        # Extract structured metadata values
        title = self._get(metadata, ["title", "og:title", "name"]) or ""
        assert isinstance(title, str)
        views = self._get(metadata, ["interactionCount"])
        keywords_str = self._get(metadata, ["keywords"])
        runtime = self._get(metadata, ["duration"])
        description = self._get(metadata, ["description", "og:description"])

        # Parse video ID from URL
        parsed_url = urlparse(stream_info.url)  # type: ignore
        params = parse_qs(parsed_url.query)  # type: ignore
        video_id = str(params["v"][0]) if "v" in params and params["v"][0] else ""

        # Build structured metadata dict for the result
        result_metadata: Dict[str, Any] = {
            "title": title,
            "video_id": video_id,
            "url": stream_info.url,
            "keywords": [k.strip() for k in keywords_str.split(",")] if keywords_str else [],
            "description": description or "",
            "runtime": runtime or "",
            "views": views or "",
        }

        # Get transcript formatting options from kwargs
        # paragraph_gap: fixed override (None = use dynamic percentile instead)
        paragraph_gap_raw = kwargs.get("youtube_transcript_paragraph_gap", None)
        paragraph_gap = float(paragraph_gap_raw) if paragraph_gap_raw is not None else None
        paragraph_percentile = float(kwargs.get("youtube_transcript_paragraph_percentile", 95.0))
        sentence_detection = bool(kwargs.get("youtube_transcript_sentence_detection", False))
        restore_punctuation = bool(kwargs.get("youtube_transcript_restore_punctuation", True))

        # Start preparing the markdown page (backward-compatible full output)
        webpage_text = "# YouTube\n"

        if title:
            webpage_text += f"\n## {title}\n"

        stats = ""
        if views:
            stats += f"- **Views:** {views}\n"
        if keywords_str:
            stats += f"- **Keywords:** {keywords_str}\n"
        if runtime:
            stats += f"- **Runtime:** {runtime}\n"

        if len(stats) > 0:
            webpage_text += f"\n### Video Metadata\n{stats}\n"

        if description:
            webpage_text += f"\n### Description\n{description}\n"

        # Fetch and format transcript
        transcript_text = ""
        if IS_YOUTUBE_TRANSCRIPT_CAPABLE and video_id:
            logger.info("Fetching transcript for video %s...", video_id)
            ytt_api = YouTubeTranscriptApi()
            transcript_list = ytt_api.list(video_id)
            languages = ["en"]
            for transcript in transcript_list:
                languages.append(transcript.language_code)
                break
            try:
                youtube_transcript_languages = kwargs.get(
                    "youtube_transcript_languages", languages
                )
                # Retry the transcript fetching operation
                transcript = self._retry_operation(
                    lambda: ytt_api.fetch(
                        video_id, languages=youtube_transcript_languages
                    ),
                    retries=3,  # Retry 3 times
                    delay=2,  # 2 seconds delay between retries
                )

                if transcript:
                    transcript_text = self._format_transcript(
                        list(transcript),  # type: ignore
                        paragraph_gap=paragraph_gap,
                        paragraph_percentile=paragraph_percentile,
                        sentence_detection=sentence_detection,
                        restore_punctuation=restore_punctuation,
                    )
            except Exception as e:
                logger.error("Error during transcript processing: %s", e, exc_info=True)
                # No transcript available
                if len(languages) == 1:
                    logger.error("Error fetching transcript: %s", e)
                else:
                    # Translate transcript into first kwarg
                    try:
                        transcript = (
                            transcript_list.find_transcript(languages)
                            .translate(youtube_transcript_languages[0])
                            .fetch()
                        )
                        transcript_text = self._format_transcript(
                            list(transcript),
                            paragraph_gap=paragraph_gap,
                            paragraph_percentile=paragraph_percentile,
                            sentence_detection=sentence_detection,
                            restore_punctuation=restore_punctuation,
                        )
                    except Exception as e2:
                        logger.error("Fallback transcript also failed: %s", e2, exc_info=True)

        if transcript_text:
            webpage_text += f"\n### Transcript\n{transcript_text}\n"

        # Store transcript in metadata for structured access by wrapper scripts
        result_metadata["transcript"] = transcript_text

        title = title if title else (soup.title.string if soup.title else "")
        assert isinstance(title, str)

        return DocumentConverterResult(
            markdown=webpage_text,
            title=title,
            metadata=result_metadata,
        )

    def _format_transcript(
        self,
        transcript_parts: list,
        paragraph_gap: Union[float, None] = None,
        paragraph_percentile: float = 95.0,
        sentence_detection: bool = False,
        restore_punctuation: bool = True,
    ) -> str:
        """Format transcript segments into readable paragraphs.

        Pipeline:
        1. Join all segment text into a single string, tracking character
           offsets for each segment boundary.
        2. Optionally restore punctuation and capitalization using a
           pretrained model (deepmultilingualpunctuation).
        3. Analyze start-to-start timing gaps to find candidate paragraph
           break positions (using dynamic percentile or fixed threshold).
        4. Snap each candidate break to the nearest sentence boundary
           in the punctuated text (within a window).
        5. Split the text into paragraphs at the snapped positions.
        6. Optionally apply sentence detection (line breaks within paragraphs).

        Args:
            transcript_parts: List of transcript segments (each has .text, .start, .duration)
            paragraph_gap: Fixed override threshold in seconds. If set, skips
                           dynamic analysis and uses this value directly.
            paragraph_percentile: Percentile of start-to-start gaps to use as
                                  the paragraph break threshold (default 95.0).
                                  Lower = more paragraphs, higher = fewer.
            sentence_detection: Whether to insert line breaks at detected sentence boundaries
            restore_punctuation: Whether to restore punctuation using the ML model
        """
        if not transcript_parts:
            return ""

        logger.info("Received %d transcript segments", len(transcript_parts))

        # Calculate start-to-start gaps
        gaps: List[float] = []
        for i in range(len(transcript_parts) - 1):
            gap = transcript_parts[i + 1].start - transcript_parts[i].start
            gaps.append(gap)

        # Determine threshold
        if paragraph_gap is not None:
            threshold = paragraph_gap
            logger.info("Using fixed paragraph gap threshold: %.2fs", threshold)
        elif gaps:
            threshold = self._percentile(gaps, paragraph_percentile)
            logger.info(
                "Analyzed timing gaps — mean: %.2fs, p%.0f threshold: %.2fs",
                sum(gaps) / len(gaps), paragraph_percentile, threshold,
            )
        else:
            threshold = 3.0  # fallback for single-segment transcripts

        # Build full text and track the character offset where each segment ends
        segment_texts = [part.text.strip() for part in transcript_parts]
        full_parts: List[str] = []
        seg_char_end: Dict[int, int] = {}
        pos = 0
        for i, text in enumerate(segment_texts):
            if not text:
                continue
            if full_parts:
                pos += 1  # account for the space between segments
            seg_char_end[i] = pos + len(text)
            full_parts.append(text)
            pos += len(text)

        full_text = " ".join(full_parts)

        if not full_text:
            return ""

        # Step 1: Restore punctuation and capitalization
        if restore_punctuation and IS_PUNCTUATION_CAPABLE:
            try:
                logger.info("Restoring punctuation (text length: %d chars)...", len(full_text))
                punctuation_model = self._get_punctuation_model()
                full_text = punctuation_model.restore_punctuation(full_text)
                full_text = self._apply_truecasing(full_text)
                logger.info("Punctuation restored (new length: %d chars)", len(full_text))

                # Recalculate segment end positions in the punctuated text.
                # Punctuation restoration may change text length (adding commas,
                # periods, etc.), so we remap by matching original segment words
                # to their positions in the new text.
                seg_char_end = self._remap_segment_positions(
                    segment_texts, full_text
                )
            except Exception as e:
                logger.error(
                    "Punctuation restoration failed, continuing without it: %s",
                    e, exc_info=True,
                )
        elif restore_punctuation and not IS_PUNCTUATION_CAPABLE:
            logger.warning(
                "Punctuation restoration requested but deepmultilingualpunctuation "
                "is not installed — skipping"
            )

        # Step 2: Find candidate break positions based on timing gaps
        candidate_positions: List[int] = []
        for i in range(len(transcript_parts) - 1):
            if i not in seg_char_end:
                continue
            gap = transcript_parts[i + 1].start - transcript_parts[i].start
            if gap >= threshold:
                candidate_positions.append(seg_char_end[i])

        if not candidate_positions:
            result = full_text
            if sentence_detection:
                result = self._apply_sentence_detection(result)
            return result

        # Step 3: Find all sentence boundaries in the (now punctuated) text
        sentence_ends: List[int] = []
        for m in re.finditer(r"[.!?]\s", full_text):
            sentence_ends.append(m.start() + 1)  # position after the punctuation

        # Step 4: Snap each candidate to the nearest sentence boundary
        snap_window = 200  # characters
        break_positions: List[int] = []
        for cand in candidate_positions:
            if sentence_ends:
                nearest = min(sentence_ends, key=lambda se: abs(se - cand))
                if abs(nearest - cand) <= snap_window:
                    break_positions.append(nearest)
                else:
                    break_positions.append(cand)
            else:
                break_positions.append(cand)

        # Deduplicate and sort
        break_positions = sorted(set(break_positions))
        logger.info(
            "Splitting transcript into %d paragraphs (%d sentence boundaries found)",
            len(break_positions) + 1, len(sentence_ends),
        )

        # Step 5: Split text at break positions
        paragraphs: List[str] = []
        prev = 0
        for bp in break_positions:
            chunk = full_text[prev:bp].strip()
            if chunk:
                paragraphs.append(chunk)
            prev = bp
        last = full_text[prev:].strip()
        if last:
            paragraphs.append(last)

        # Step 6: Apply sentence detection if requested
        if sentence_detection:
            paragraphs = [self._apply_sentence_detection(p) for p in paragraphs]

        return "\n\n".join(paragraphs)

    def _get_punctuation_model(self):
        """Lazy-load the punctuation restoration model (loaded once, reused)."""
        if not hasattr(self, "_punctuation_model"):
            logger.info("Loading punctuation model...")

            # Detect compute device
            device = -1  # CPU
            try:
                import torch
                if torch.cuda.is_available():
                    device = 0
                    device_name = torch.cuda.get_device_name(0)
                    logger.info("CUDA available: %s", device_name)
                else:
                    logger.info("CUDA not available, using CPU")
            except ImportError:
                logger.info("PyTorch not found, using CPU")

            try:
                self._punctuation_model = PunctuationModel()
            except TypeError:
                # Workaround: newer transformers versions replaced the
                # deprecated `grouped_entities` parameter with
                # `aggregation_strategy`. PunctuationModel's __init__
                # still uses the old parameter, so we initialize manually.
                logger.info("Applying compatibility fix for newer transformers...")
                from transformers import pipeline as hf_pipeline

                model = PunctuationModel.__new__(PunctuationModel)
                model.pipe = hf_pipeline(
                    "ner",
                    "oliverguhr/fullstop-punctuation-multilang-large",
                    aggregation_strategy="none",
                    device=device,
                )
                self._punctuation_model = model

            logger.info("Punctuation model loaded")
        return self._punctuation_model

    @staticmethod
    def _apply_truecasing(text: str) -> str:
        """Capitalize the first letter of the text and after sentence-ending punctuation."""
        if not text:
            return text
        # Capitalize the very first character
        text = text[0].upper() + text[1:]
        # Capitalize after sentence-ending punctuation
        text = re.sub(
            r"([.!?]\s+)([a-z])",
            lambda m: m.group(1) + m.group(2).upper(),
            text,
        )
        return text

    @staticmethod
    def _remap_segment_positions(
        segment_texts: List[str], punctuated_text: str
    ) -> Dict[int, int]:
        """Remap segment end positions after punctuation restoration.

        Since punctuation restoration changes text length (adding commas,
        periods, etc.), the original character offsets no longer match.
        This walks through the punctuated text word by word, matching
        against each segment's words to find where each segment ends
        in the new text.
        """
        seg_char_end: Dict[int, int] = {}
        punct_words = punctuated_text.split()
        punct_idx = 0

        for seg_i, seg_text in enumerate(segment_texts):
            if not seg_text.strip():
                continue
            seg_words = seg_text.strip().split()
            # Advance past this segment's words in the punctuated text
            punct_idx += len(seg_words)
            # Calculate character position: rejoin words up to punct_idx
            if punct_idx <= len(punct_words):
                rejoined = " ".join(punct_words[:punct_idx])
                seg_char_end[seg_i] = len(rejoined)

        return seg_char_end

    @staticmethod
    def _percentile(data: List[float], percentile: float) -> float:
        """Calculate the given percentile of a list of values."""
        sorted_data = sorted(data)
        index = (percentile / 100.0) * (len(sorted_data) - 1)
        lower = int(index)
        upper = lower + 1
        if upper >= len(sorted_data):
            return sorted_data[-1]
        weight = index - lower
        return sorted_data[lower] * (1.0 - weight) + sorted_data[upper] * weight

    def _apply_sentence_detection(self, text: str) -> str:
        """Insert line breaks at detected sentence boundaries within a paragraph.

        Uses a conservative approach: only breaks on sentence-ending punctuation
        (./?/!) followed by whitespace and an uppercase letter.
        """
        return re.sub(r"([.!?])\s+(?=[A-Z])", r"\1\n", text)

    def _get(
        self,
        metadata: Dict[str, str],
        keys: List[str],
        default: Union[str, None] = None,
    ) -> Union[str, None]:
        """Get first non-empty value from metadata matching given keys."""
        for k in keys:
            if k in metadata:
                return metadata[k]
        return default

    def _findKey(self, json: Any, key: str) -> Union[str, None]:  # TODO: Fix json type
        """Recursively search for a key in nested dictionary/list structures."""
        if isinstance(json, list):
            for elm in json:
                ret = self._findKey(elm, key)
                if ret is not None:
                    return ret
        elif isinstance(json, dict):
            for k, v in json.items():
                if k == key:
                    return json[k]
                if result := self._findKey(v, key):
                    return result
        return None

    def _retry_operation(self, operation, retries=3, delay=2):
        """Retries the operation if it fails."""
        attempt = 0
        while attempt < retries:
            try:
                return operation()  # Attempt the operation
            except Exception as e:
                logger.warning("Attempt %d failed: %s", attempt + 1, e)
                if attempt < retries - 1:
                    time.sleep(delay)  # Wait before retrying
                attempt += 1
        # If all attempts fail, raise the last exception
        raise Exception(f"Operation failed after {retries} attempts.")
