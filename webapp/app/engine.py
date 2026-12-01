"""Engine adapter for the web app.

Reuses the pure functions from the existing CLI engine (``scripts/build.py``)
and adds the things the web product needs that the CLI doesn't:

  - .srt / .vtt subtitle normalization
  - custom accent colour and cover
  - extra formats: PDF (WeasyPrint) and Kindle AZW3 (Calibre)

Markdown and EPUB still use the CLI attribution block. The ownership checkbox
is the right to convert; the edition stays unofficial and claims no copyright
over the source.

Format generation is capability-detected and best-effort: EPUB is always
produced. PDF requires a WeasyPrint that actually imports (not merely a
binary on PATH); AZW3 requires a working ``ebook-convert``. Extra formats
are never built on the Generate request path.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from urllib.parse import urlencode

# Import the existing CLI engine as a library for its pure helpers.
_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import build as t2e  # noqa: E402  (clean_transcript, detect_speakers, etc.)

BRAND_ACCENT = "#7F1D1D"
BRAND_INK = "#0C1211"
CONVERTER_TIMEOUT_SECONDS = 120
COVER_TIMEOUT_SECONDS = CONVERTER_TIMEOUT_SECONDS
_COVER_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="t2b-cover")
# Credit is never silently dropped: when no creator can be detected, the byline
# degrades to this rather than vanishing. The author is never user-editable —
# this product credits the original creators of the content.
UNKNOWN_CREATORS = t2e.UNKNOWN_CREATORS

try:
    from PIL import Image, ImageDraw, ImageFont  # noqa: F401
    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False

try:
    from youtube_transcript_api import YouTubeTranscriptApi
    HAS_YOUTUBE_TRANSCRIPT = True
except ImportError:
    YouTubeTranscriptApi = None
    HAS_YOUTUBE_TRANSCRIPT = False


class EngineError(RuntimeError):
    """Raised when a conversion step fails (pandoc/weasyprint/calibre)."""


class TranscriptFetchError(RuntimeError):
    """Raised when a URL transcript cannot be fetched for user-correctable reasons."""


# ---------------------------------------------------------------------------
# Capability detection
# ---------------------------------------------------------------------------

_CAPS: dict | None = None


def reset_capabilities_cache() -> None:
    """Drop the process-level probe cache (tests)."""
    global _CAPS
    _CAPS = None


def _weasyprint_available() -> bool:
    """True only when the weasyprint binary exists *and* the library imports.

    ``shutil.which("weasyprint")`` is a false positive when the CLI is on PATH
    but Pango/Cairo is missing and ``import weasyprint`` raises OSError.
    Probe in a child process: a failed in-process import can SIGSEGV later.
    """
    if not shutil.which("weasyprint"):
        return False
    try:
        proc = subprocess.run(
            [sys.executable, "-c", "import weasyprint"],
            capture_output=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _azw3_available() -> bool:
    exe = shutil.which("ebook-convert")
    if not exe:
        return False
    try:
        proc = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def capabilities() -> dict:
    """Which output formats this host can actually produce, right now."""
    global _CAPS
    if _CAPS is not None:
        return dict(_CAPS)
    _CAPS = {
        "epub": bool(shutil.which("pandoc")),
        "pdf": bool(shutil.which("pandoc") and _weasyprint_available()),
        "azw3": _azw3_available(),
        "cover": HAS_PILLOW,
        "youtube": HAS_YOUTUBE_TRANSCRIPT,
    }
    return dict(_CAPS)


# ---------------------------------------------------------------------------
# Input normalization
# ---------------------------------------------------------------------------

def is_youtube_source(url: str) -> bool:
    """True when the source string is a YouTube URL or video id."""
    return t2e.extract_video_id((url or "").strip()) is not None


def fetch_youtube_source(url: str, language: str = "en") -> dict:
    """Fetch a YouTube transcript and lightweight metadata for web preview builds."""
    source = (url or "").strip()
    video_id = t2e.extract_video_id(source)
    if not video_id:
        raise TranscriptFetchError("Only YouTube URLs are supported right now.")
    if not HAS_YOUTUBE_TRANSCRIPT or YouTubeTranscriptApi is None:
        raise TranscriptFetchError("YouTube transcript fetching is not installed on this server.")

    api = YouTubeTranscriptApi()
    try:
        transcript = api.fetch(video_id, languages=[language])
    except Exception as e:
        if e.__class__.__name__ == "NoTranscriptFound":
            try:
                transcript = api.fetch(video_id)
            except Exception as fallback:
                raise _youtube_fetch_error(fallback) from fallback
        else:
            raise _youtube_fetch_error(e) from e

    raw_text = _format_youtube_transcript(transcript)
    if not raw_text.strip():
        raise TranscriptFetchError("This video returned an empty transcript.")

    canonical = t2e.canonical_youtube_url(video_id)
    title, author = _fetch_youtube_metadata(canonical, video_id)
    return {
        "title": title,
        "author": author,
        "source_url": canonical,
        "raw_text": raw_text,
    }


def _format_youtube_transcript(transcript) -> str:
    lines: list[str] = []
    for entry in transcript:
        if isinstance(entry, dict):
            start = float(entry.get("start") or 0)
            text = str(entry.get("text") or "").strip()
        else:
            start = float(getattr(entry, "start", 0) or 0)
            text = str(getattr(entry, "text", "") or "").strip()
        if not text:
            continue
        minutes = int(start // 60)
        seconds = int(start % 60)
        hours = minutes // 60
        minutes %= 60
        lines.append(f"**{hours:02d}:{minutes:02d}:{seconds:02d}**: {text}")
    return "\n".join(lines)


def _fetch_youtube_metadata(canonical_url: str, video_id: str) -> tuple[str, str | None]:
    """Use YouTube oEmbed for title/channel without requiring a Data API key."""
    try:
        import requests

        resp = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": canonical_url, "format": "json"},
            headers={"User-Agent": "TalkToBook/1.0"},
            timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
        title = (data.get("title") or "").strip() or video_id
        author = (data.get("author_name") or "").strip() or None
        return title, author
    except Exception:
        pass

    try:
        from urllib.request import Request, urlopen

        qs = urlencode({"url": canonical_url, "format": "json"})
        req = Request(
            f"https://www.youtube.com/oembed?{qs}",
            headers={"User-Agent": "TalkToBook/1.0"},
        )
        with urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        title = (data.get("title") or "").strip() or video_id
        author = (data.get("author_name") or "").strip() or None
        return title, author
    except Exception:
        return video_id, None


def _youtube_fetch_error(error: Exception) -> TranscriptFetchError:
    kind = error.__class__.__name__
    if kind == "VideoUnavailable":
        return TranscriptFetchError("That YouTube video is unavailable.")
    if kind == "TranscriptsDisabled":
        return TranscriptFetchError("That video has transcripts disabled. Upload a transcript file instead.")
    if kind == "NoTranscriptFound":
        return TranscriptFetchError("No transcript was found for that video. Upload captions or a transcript file instead.")
    if kind == "RequestBlocked":
        return TranscriptFetchError("YouTube blocked transcript access from this server. Upload a transcript file instead.")
    return TranscriptFetchError("Could not fetch a transcript for that YouTube URL.")

_VTT_TS = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s*-->")
_CUE_NUM = re.compile(r"^\d+$")


def normalize_input(text: str, fmt: str) -> str:
    """Return transcript text the cleaner can consume.

    ``.srt``/``.vtt`` carry cue numbers and ``-->`` timecode lines that aren't
    prose; strip them (and collapse the consecutive duplicate caption lines that
    auto-captioning emits) before handing off to the paragraph cleaner.
    """
    fmt = (fmt or "").lower().lstrip(".")
    if fmt not in ("srt", "vtt"):
        return text

    out: list[str] = []
    last = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("WEBVTT"):
            continue
        if line.startswith(("NOTE", "STYLE", "REGION")):
            continue
        if _VTT_TS.search(line) or "-->" in line:
            continue
        if _CUE_NUM.fullmatch(line):
            continue
        # Drop inline cue tags like <00:00:01.000> and <c> styling.
        line = re.sub(r"<[^>]+>", "", line).strip()
        if not line or line == last:
            continue
        out.append(line)
        last = line
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Book assembly (owned-content framing)
# ---------------------------------------------------------------------------

WATERMARK = (
    "\n\n----\n\n"
    "*Made with **TalkToBook**. Turn one recorded idea into a lead magnet EPUB.*\n"
)


def assemble_book(
    title: str,
    author: str | None,
    source_url: str | None,
    body: str,
    *,
    watermark: bool,
) -> str:
    """Compose the Markdown book with the CLI attribution front-matter.

    The ownership checkbox is the right to convert. The edition itself is
    unofficial and claims no copyright over the source.
    """
    creators = (author or "").strip() or t2e.UNKNOWN_CREATORS
    md = t2e.assemble_book(title, creators, source_url, body)
    if watermark:
        md += WATERMARK
    return md


def preview_markdown(
    raw_text: str,
    fmt: str,
    title: str,
    author: str | None,
    source_url: str | None = None,
    *,
    body: str | None = None,
) -> str:
    """Clean a transcript into the attributed Markdown edition, without pandoc."""
    text = normalize_input(raw_text, fmt)
    if body is None:
        body = t2e.clean_transcript(text)
    if not body.strip():
        raise EngineError("No readable text found in the transcript.")
    return assemble_book(title, author, source_url, body, watermark=False)


# ---------------------------------------------------------------------------
# Stylesheet & cover
# ---------------------------------------------------------------------------

def css_for(accent: str = BRAND_ACCENT) -> str:
    """The engine's reading stylesheet, re-tinted to a custom accent."""
    css = t2e.build_css()
    accent = (accent or BRAND_ACCENT).strip()
    if accent and accent.upper() != BRAND_ACCENT:
        css = css.replace(BRAND_ACCENT, accent)
    return css


def _load_font(size: int):
    for fp in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_cover(
    title: str,
    author: str | None,
    out_path: Path,
    *,
    accent: str = BRAND_ACCENT,
    bg: str = BRAND_INK,
) -> bool:
    """Render a calm plain cover (dark ink, single accent rule, white title).

    Parameterized version of the CLI's Pillow cover so a custom accent can be
    used. Returns False (no cover) if Pillow is unavailable.
    """
    if not HAS_PILLOW:
        return False
    width, height, margin = 1600, 2400, 200
    img = Image.new("RGB", (width, height), color=bg)
    draw = ImageDraw.Draw(img)
    title_font = _load_font(110)
    byline_font = _load_font(46)

    y = 360
    for line in t2e._wrap_text(draw, title, title_font, width - 2 * margin):
        line_w = draw.textlength(line, font=title_font)
        draw.text(((width - line_w) / 2, y), line, fill="#FFFFFF", font=title_font)
        y += 140

    draw.rectangle([margin, y + 30, width - margin, y + 38], fill=accent)

    if author:
        bw = draw.textlength(author, font=byline_font)
        draw.text(((width - bw) / 2, height - 260), author, fill="#8A8F8C", font=byline_font)

    img.save(str(out_path), "PNG")
    return True


def cover_prompt(title: str, author: str | None) -> str:
    """AI image-gen prompt for a custom cover (delegates to the engine)."""
    return t2e.cover_prompt(title, author or "")


def _job_cover(title: str, author: str | None, destination: Path, accent: str) -> Path | None:
    """Publish only a complete PNG; two workers bound cover memory and threads."""
    fd, name = tempfile.mkstemp(prefix=".cover-", suffix=".png", dir=destination.parent)
    os.close(fd)
    staged = Path(name)
    try:
        if not render_cover(title, author, staged, accent=accent):
            return None
        staged.replace(destination)
        return destination
    finally:
        staged.unlink(missing_ok=True)


def _finished_cover(cover: Path | Future[Path | None] | None) -> Path | None:
    """Wait a bounded time for a background cover. A slow or failed cover
    never fails the book: the edition is built without it."""
    if not isinstance(cover, Future):
        return cover
    try:
        return cover.result(timeout=COVER_TIMEOUT_SECONDS)
    except (FutureTimeout, OSError):
        return None


# ---------------------------------------------------------------------------
# Format builders
# ---------------------------------------------------------------------------

def _run(cmd: list[str]) -> None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=CONVERTER_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as e:
        raise EngineError(f"{cmd[0]} timed out") from e
    except FileNotFoundError as e:
        raise EngineError(f"{cmd[0]} not installed") from e
    if r.returncode != 0:
        raise EngineError(f"{cmd[0]} failed: {(r.stderr or r.stdout).strip()[:600]}")


@contextmanager
def _text_document(md_path: Path, metadata: dict[str, str]):
    """Parse untrusted text in a sandbox before a writer sees trusted assets.

    CommonMark produces no arbitrary style attributes or document metadata.
    Remove raw HTML and image requests from its AST before writing the edition.
    User metadata is inserted as strings, never parsed as Markdown.
    """
    fd, name = tempfile.mkstemp(prefix="t2b-", suffix=".json")
    os.close(fd)
    document = Path(name)
    try:
        _run([
            "pandoc", str(md_path), "--from=commonmark+smart-raw_html", "--to=json",
            "--sandbox", "-o", str(document),
        ])
        ast = _text_ast(json.loads(document.read_text(encoding="utf-8")))
        ast["meta"] = {key: {"t": "MetaString", "c": value} for key, value in metadata.items()}
        document.write_text(json.dumps(ast), encoding="utf-8")
        yield document
    finally:
        document.unlink(missing_ok=True)


def _text_ast(value):
    """Keep text/formatting; never send body resources or raw markup to writers."""
    if isinstance(value, dict):
        return {key: _text_ast(child) for key, child in value.items()}
    if not isinstance(value, list):
        return value
    result = []
    for node in value:
        if isinstance(node, dict):
            kind = node.get("t")
            if kind in {"RawBlock", "RawInline"}:
                continue
            unsafe_link = False
            if kind == "Link":
                target = re.sub(r"[\x00-\x20\x7f]", "", node["c"][2][0])
                scheme = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", target)
                unsafe_link = bool(scheme and scheme[1].lower() not in {"http", "https", "mailto"})
            if kind == "Image" or unsafe_link:
                result.extend(_text_ast(node["c"][1]))
                continue
        result.append(_text_ast(node))
    return result


def build_epub(md_path: Path, out_path: Path, css_path: Path, title: str,
               author: str | None, cover_path: Path | Future[Path | None] | None,
               source_url: str | None = None) -> None:
    src_md = md_path.read_text(encoding="utf-8")
    pandoc_md = "\n".join(
        line for line in src_md.split("\n")
        if line.strip() not in (t2e.ATTRIBUTION_START, t2e.ATTRIBUTION_END)
    )
    rights = t2e.build_rights(author or t2e.UNKNOWN_CREATORS, source_url)
    fd, tmp_md = tempfile.mkstemp(prefix="t2b-", suffix=".md")
    fd_out, staged_name = tempfile.mkstemp(prefix=".book-", suffix=".epub", dir=out_path.parent)
    os.close(fd_out)
    staged = Path(staged_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(pandoc_md)
        metadata = {"title": title, "author": author or t2e.UNKNOWN_CREATORS,
                    "lang": "en", "rights": rights, "description": rights}
        with _text_document(Path(tmp_md), metadata) as document:
            cover = _finished_cover(cover_path)
            cmd = [
                "pandoc", str(document), "--from=json", "-o", str(staged),
                "--epub-title-page=false", "--toc", "--toc-depth=1", "--split-level=2",
                "--css", str(css_path),
            ]
            if cover:
                cmd += ["--epub-cover-image", str(cover)]
            _run(cmd)
        if staged.stat().st_size == 0:
            raise EngineError("pandoc produced an empty EPUB")
        staged.replace(out_path)
    finally:
        Path(tmp_md).unlink(missing_ok=True)
        staged.unlink(missing_ok=True)


def build_pdf(md_path: Path, out_path: Path, css_path: Path, title: str,
              author: str | None) -> None:
    with _text_document(md_path, {"title": title, "author": author or ""}) as document:
        _run([
            "pandoc", str(document), "--from=json", "-o", str(out_path),
            "--pdf-engine=weasyprint", "--css", str(css_path),
        ])


def build_azw3(epub_path: Path, out_path: Path) -> None:
    # Calibre converts the finished EPUB to Kindle AZW3 (modern Kindle format).
    _run(["ebook-convert", str(epub_path), str(out_path)])


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def derive_metadata(raw_text: str, fmt: str, title: str | None,
                    author: str | None) -> tuple[str, str | None]:
    """Fill in a missing title/author from the transcript itself."""
    text = normalize_input(raw_text, fmt)
    title = (title or "").strip() or t2e.extract_title(text, "your-book")
    if not (author or "").strip():
        detected = t2e.detect_speakers(text)
        author = None if detected == "Various Speakers" else detected
    return title, ((author or "").strip() or None)


def write_preview(
    job_dir: Path,
    *,
    raw_text: str,
    fmt: str,
    title: str,
    author: str | None,
    source_url: str | None,
) -> dict:
    """Normalize, clean, and write attributed ``book.md``. No pandoc."""
    job_dir.mkdir(parents=True, exist_ok=True)
    text = normalize_input(raw_text, fmt)
    if not text.strip():
        raise EngineError("Transcript is empty after cleaning.")

    body = t2e.clean_transcript(text)
    if not body.strip():
        raise EngineError("No readable text found in the transcript.")

    md = preview_markdown(
        raw_text, fmt, title, author, source_url, body=body,
    )
    md_path = job_dir / "book.md"
    md_path.write_text(md, encoding="utf-8")
    return {
        "title": title,
        "author": author,
        "markdown": md,
        "cover_prompt": cover_prompt(title, author),
        "word_count": len(body.split()),
    }


def write_epub(
    job_dir: Path,
    *,
    title: str,
    author: str | None,
    source_url: str | None,
    accent: str = BRAND_ACCENT,
    cover_image: Path | None = None,
) -> dict:
    """Write CSS, cover, and EPUB from an existing ``book.md``."""
    job_dir = Path(job_dir)
    md_path = job_dir / "book.md"
    if not md_path.exists():
        raise EngineError("Preview Markdown is missing; cannot build EPUB.")

    css_path = job_dir / "style.css"
    css_path.write_text(css_for(accent), encoding="utf-8")

    cover_path: Path | Future[Path | None] | None = None
    if cover_image and Path(cover_image).exists():
        cover_path = Path(cover_image)
    else:
        cp = job_dir / "cover.png"
        # Render while the independent sandboxed parser runs. The writer waits
        # for a complete cover before it builds the EPUB.
        cover_path = _COVER_WORKERS.submit(_job_cover, title, author, cp, accent)

    epub_path = job_dir / "book.epub"
    try:
        build_epub(
            md_path, epub_path, css_path, title, author, cover_path, source_url,
        )
    except EngineError:
        # A bad/unreadable custom cover shouldn't fail the whole build — retry
        # without it. Re-raise if it wasn't the cover.
        if cover_path is not None:
            build_epub(
                md_path, epub_path, css_path, title, author, None, source_url,
            )
        else:
            raise
    return {"outputs": {"epub": epub_path.name}}


def write_extra_formats(
    job_dir: Path,
    *,
    title: str,
    author: str | None,
) -> dict:
    """Best-effort PDF/AZW3. Never call this on the Generate request path."""
    job_dir = Path(job_dir)
    md_path = job_dir / "book.md"
    css_path = job_dir / "style.css"
    epub_path = job_dir / "book.epub"
    outputs: dict[str, str] = {}
    caps = capabilities()
    if caps["pdf"] and md_path.exists() and css_path.exists():
        try:
            pdf_path = job_dir / "book.pdf"
            build_pdf(md_path, pdf_path, css_path, title, author)
            outputs["pdf"] = pdf_path.name
        except EngineError:
            pass
    if caps["azw3"] and epub_path.exists():
        try:
            azw3_path = job_dir / "book.azw3"
            build_azw3(epub_path, azw3_path)
            outputs["azw3"] = azw3_path.name
        except EngineError:
            pass
    return outputs


def generate(
    job_dir: Path,
    *,
    raw_text: str,
    fmt: str,
    title: str,
    author: str | None,
    source_url: str | None,
    accent: str = BRAND_ACCENT,
    cover_image: Path | None = None,
) -> dict:
    """Build Markdown + cover + EPUB. PDF/AZW3 are not on this path.

    Optional extra formats belong off the request thread via
    ``write_extra_formats`` after EPUB is persisted.
    """
    preview = write_preview(
        job_dir,
        raw_text=raw_text,
        fmt=fmt,
        title=title,
        author=author,
        source_url=source_url,
    )
    built = write_epub(
        job_dir,
        title=title,
        author=author,
        source_url=source_url,
        accent=accent,
        cover_image=cover_image,
    )
    return {
        "title": preview["title"],
        "author": preview["author"],
        "outputs": built["outputs"],
        "cover_prompt": preview["cover_prompt"],
        "word_count": preview["word_count"],
        "markdown": preview["markdown"],
    }
