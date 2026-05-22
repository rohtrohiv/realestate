"""Ingest the LivCor accounting training corpus into a single flat text file.

Reads .docx via python-docx, .xlsx via openpyxl, and .mp4 via OpenAI Whisper.
Caches Whisper transcripts as ``<source>.transcript.txt`` next to each mp4 so
re-runs are free. Emits one combined output file with SOURCE headers so the
agent can cite by filename.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

# Whisper API rejects uploads over 25MB. We transcode the mp4 meeting recordings
# to a low-bitrate mono mp3 first; speech intelligibility holds up fine at
# 32 kbps which lands roughly 14 MB per hour of audio. Files that still exceed
# the limit get chunked into <=25-minute segments.
WHISPER_UPLOAD_LIMIT_BYTES = 24 * 1024 * 1024  # leave a 1 MB safety margin
WHISPER_CHUNK_SECONDS = 25 * 60  # 25 minutes; well under the size limit at 32kbps

DEFAULT_SOURCE = r"A:\EXOEDGE\Training\LivCor"
DEFAULT_OUT = "accounting/livcor_corpus.txt"

# Sonnet has a 200K context window; we cap the corpus at 180K tokens (~720KB
# of text at the rough chars/4 heuristic) to leave headroom for the persona,
# conversation history, and the user's message.
TOKEN_LIMIT = 180_000


def _read_docx(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    parts: list[str] = []
    for para in doc.paragraphs:
        text = (para.text or "").strip()
        if text:
            parts.append(text)
    # Tables are often where SOPs put step-by-step procedures; flatten them.
    for table in doc.tables:
        for row in table.rows:
            cells = [(c.text or "").strip() for c in row.cells]
            row_text = " | ".join(c for c in cells if c)
            if row_text:
                parts.append(row_text)
    return "\n".join(parts)


def _read_xlsx(path: Path, max_rows_per_sheet: int = 60) -> str:
    """Dump an xlsx tab-by-tab as TSV.

    Large reference workbooks (the Lakeline sample reporting package has ~36K
    rows across 38 sheets) blow past Sonnet's context window if dumped raw.
    Capping each sheet to ``max_rows_per_sheet`` non-empty rows preserves the
    sheet name + header row + first chunk of data — enough for the agent to
    answer "what's in this package?" type questions while staying inside the
    180K-token budget.
    """
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)
    out: list[str] = []
    for ws in wb.worksheets:
        out.append(f"Sheet: {ws.title}")
        emitted = 0
        truncated = False
        for row in ws.iter_rows(values_only=True):
            cells = [str(v) if v is not None else "" for v in row]
            # Strip trailing empties so we don't fill rows with empty tabs
            while cells and not cells[-1].strip():
                cells.pop()
            if not cells or not any(c.strip() for c in cells):
                continue
            if emitted >= max_rows_per_sheet:
                truncated = True
                break
            out.append("\t".join(cells))
            emitted += 1
        if truncated:
            out.append(f"... [sheet truncated at {max_rows_per_sheet} rows]")
        out.append("")
    wb.close()
    return "\n".join(out)


def _whisper_cache_path(mp4_path: Path) -> Path:
    return mp4_path.with_suffix(mp4_path.suffix + ".transcript.txt")


def _ffmpeg_exe() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _audio_duration_seconds(ffmpeg: str, path: Path) -> float:
    """Probe duration with ffmpeg (parsing stderr) since we don't ship ffprobe."""
    result = subprocess.run(
        [ffmpeg, "-i", str(path), "-hide_banner"],
        capture_output=True, text=True,
    )
    # ffmpeg prints "Duration: HH:MM:SS.xx" to stderr even with no output file
    for line in result.stderr.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            tok = line.split(",")[0].split(":", 1)[1].strip()
            try:
                h, m, s = tok.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            except Exception:
                pass
    return 0.0


def _extract_audio(ffmpeg: str, mp4_path: Path, out_mp3: Path,
                   start: float | None = None, duration: float | None = None) -> None:
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", str(mp4_path)]
    if duration is not None:
        cmd += ["-t", f"{duration:.2f}"]
    # 32 kbps mono mp3 — voice quality holds, ~14 MB per hour of audio
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", "-f", "mp3", str(out_mp3)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise CommandError(f"ffmpeg failed on {mp4_path.name}: {r.stderr.strip()[:500]}")


def _whisper_transcribe_file(client, mp3_path: Path) -> str:
    with open(mp3_path, "rb") as f:
        resp = client.audio.transcriptions.create(model="whisper-1", file=f)
    return getattr(resp, "text", "") or ""


def _read_mp4(path: Path, stdout) -> tuple[str, bool]:
    """Returns (transcript_text, used_cache).

    For each .mp4: extract a 32 kbps mono mp3 with ffmpeg; if the result is under
    the Whisper upload limit, send it whole. Otherwise split into 25-minute
    chunks (probing duration via ffmpeg stderr) and concatenate the transcripts.
    """
    cache = _whisper_cache_path(path)
    if cache.exists():
        return cache.read_text(encoding="utf-8"), True

    api_key = os.environ.get("OPENAI_API_KEY") or settings.OPENAI_API_KEY
    if not api_key:
        raise CommandError(
            "OPENAI_API_KEY not set; cannot transcribe mp4 files. "
            "Set the env var or pre-populate <file>.transcript.txt caches."
        )

    from openai import OpenAI

    client = OpenAI(api_key=api_key)
    ffmpeg = _ffmpeg_exe()
    stdout.write(f"    [whisper] preparing {path.name} ...\n")

    with tempfile.TemporaryDirectory(prefix="livcor_whisper_") as tmpdir:
        tmp = Path(tmpdir)
        full_mp3 = tmp / "audio.mp3"
        _extract_audio(ffmpeg, path, full_mp3)

        if full_mp3.stat().st_size <= WHISPER_UPLOAD_LIMIT_BYTES:
            stdout.write(f"    [whisper] transcribing {full_mp3.stat().st_size // 1024} KB single-shot\n")
            text = _whisper_transcribe_file(client, full_mp3)
        else:
            duration = _audio_duration_seconds(ffmpeg, path)
            if duration <= 0:
                raise CommandError(
                    f"Could not determine duration for {path.name}; cannot chunk."
                )
            parts: list[str] = []
            n_chunks = int(duration // WHISPER_CHUNK_SECONDS) + 1
            stdout.write(f"    [whisper] {duration/60:.1f} min -> {n_chunks} chunk(s)\n")
            start = 0.0
            idx = 0
            while start < duration:
                idx += 1
                chunk_path = tmp / f"chunk_{idx:02d}.mp3"
                _extract_audio(ffmpeg, path, chunk_path,
                               start=start, duration=WHISPER_CHUNK_SECONDS)
                stdout.write(
                    f"    [whisper] chunk {idx}/{n_chunks} ({chunk_path.stat().st_size // 1024} KB)\n"
                )
                parts.append(_whisper_transcribe_file(client, chunk_path))
                chunk_path.unlink(missing_ok=True)
                start += WHISPER_CHUNK_SECONDS
            text = "\n".join(parts)

    cache.write_text(text, encoding="utf-8")
    return text, False


class Command(BaseCommand):
    help = "Ingest the LivCor accounting training corpus into a single text file."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=DEFAULT_SOURCE,
                            help=f"Source directory (default: {DEFAULT_SOURCE})")
        parser.add_argument("--out", default=DEFAULT_OUT,
                            help=f"Output file path (default: {DEFAULT_OUT})")
        parser.add_argument("--skip-mp4", action="store_true",
                            help="Skip mp4 files entirely (for quick docx-only test runs).")

    def handle(self, *args, **opts):
        source = Path(opts["source"])
        out_path = Path(opts["out"])
        if not out_path.is_absolute():
            out_path = settings.BASE_DIR / out_path
        skip_mp4 = opts["skip_mp4"]

        if not source.exists():
            raise CommandError(f"Source directory does not exist: {source}")

        files = sorted(source.iterdir())
        if not files:
            raise CommandError(f"No files found in {source}")

        self.stdout.write(f"Reading {len(files)} files from {source}")
        blocks: list[str] = []
        per_file_sizes: list[tuple[str, str, int]] = []
        whisper_cached = 0
        whisper_transcribed = 0
        skipped: list[str] = []

        for path in files:
            if not path.is_file():
                continue
            name = path.name
            ext = path.suffix.lower()
            self.stdout.write(f"  {name}")
            try:
                if ext == ".docx":
                    body = _read_docx(path)
                    type_label = "docx"
                elif ext == ".xlsx":
                    body = _read_xlsx(path)
                    type_label = "xlsx"
                elif ext == ".mp4":
                    if skip_mp4:
                        skipped.append(name)
                        continue
                    body, used_cache = _read_mp4(path, self.stdout)
                    type_label = "mp4-transcript"
                    if used_cache:
                        whisper_cached += 1
                        self.stdout.write(f"    [cache hit] {name}")
                    else:
                        whisper_transcribed += 1
                else:
                    skipped.append(name)
                    continue
            except Exception as exc:
                raise CommandError(f"Failed to read {name}: {exc}") from exc

            body = body.strip()
            block = (
                f"SOURCE: {name}\n"
                f"TYPE: {type_label}\n"
                f"{body}\n\n---\n\n"
            )
            blocks.append(block)
            per_file_sizes.append((name, type_label, len(body)))

        if not blocks:
            raise CommandError("No content was harvested from any file.")

        combined = "".join(blocks)
        approx_tokens = len(combined) // 4

        if approx_tokens > TOKEN_LIMIT:
            raise CommandError(
                f"Corpus is too large: ~{approx_tokens:,} tokens "
                f"(limit {TOKEN_LIMIT:,}). Trim source files or switch to RAG."
            )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(combined, encoding="utf-8")

        self.stdout.write("")
        self.stdout.write(f"Wrote {out_path}")
        self.stdout.write(f"  bytes:        {len(combined):,}")
        self.stdout.write(f"  ~tokens:      {approx_tokens:,}")
        self.stdout.write(f"  files used:   {len(per_file_sizes)}")
        self.stdout.write(f"  mp4 cached:   {whisper_cached}")
        self.stdout.write(f"  mp4 fresh:    {whisper_transcribed}")
        if skipped:
            self.stdout.write(f"  skipped:      {len(skipped)} ({', '.join(skipped)})")

        self.stdout.write("")
        self.stdout.write("Per-file content sizes (chars):")
        for name, kind, n in per_file_sizes:
            self.stdout.write(f"  {n:>10,}  [{kind}]  {name}")
