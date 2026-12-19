"""Post-process sphinxcontrib-rust RST output via pandoc.

sphinxcontrib-rust dumps rustdoc (markdown) doc-comments verbatim into RST
directive bodies.  This extension runs *after* sphinxcontrib_rust's
``builder-inited`` handler (priority 600 > default 500), walks the generated
``.rst`` files, extracts the markdown content blocks, and converts them to
proper RST through ``pandoc -f markdown -t rst``.
"""

from __future__ import annotations

import bisect
import os
import re
import subprocess
import textwrap
from collections.abc import Iterator
from pathlib import Path

from sphinx.application import Sphinx
from sphinx.util import logging

from sphinx_rustdoc_postprocess._version import (  # noqa: F401
    __version__,
    __version_tuple__,
)

_log = logging.getLogger(__name__)

# Do not follow a symlink on the final path component when reading or writing.
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

# One physical line. ``[ \t]*`` matches the trailing whitespace ``\s*`` could
# consume on that line; the closing fence allows only spaces, matching the
# previous pattern's ``[ ]*``.
_FENCE_OPEN_LINE = re.compile(r"(?P<indent>[ ]+)```(?P<lang>\w*)[ \t]*")
_FENCE_CLOSE_LINE = re.compile(r"(?P<indent>[ ]+)```[ ]*")

# Literal-displaying directives. Their bodies are already code and must not be
# rewritten. Other directives (``.. py:function::`` and friends) stay prose.
_CODE_DIRECTIVE_LINE = re.compile(
    r"(?P<indent>[ ]*)\.\.[ ]+(?:code-block|sourcecode|code)::[^\n]*"
)
_DIRECTIVE_LINE = re.compile(r"[ ]*\.\.[ ]+[\w:.-]+::")
_LITERAL_MARK_LINE = re.compile(r"(?P<indent>[ ]*).*::[ ]*")

_RAW_DIRECTIVE_RE = re.compile(r"(?m)^[ \t]*\.\.[ \t]+raw[ \t]*::")
# Embedded RST URIs whose scheme is not a normal web/mail link.
_BAD_URI_RE = re.compile(
    r"<(?!(?:https?://|mailto:))[A-Za-z][A-Za-z0-9+.-]*:[^>\n]*>",
    re.IGNORECASE,
)
_IMAGE_DIRECTIVE_RE = re.compile(
    r"(?m)^[ \t]*\.\.[ \t]+(?:\|[^|\n]+\|[ \t]+)?"
    r"(?:image|figure)::[ \t]*(?P<target>\S+)"
)

# Matches an indented markdown table (header + separator + rows).
_TABLE_RE = re.compile(
    r"^(?P<indent>[ ]+)\|.+\|[ ]*\n"  # header row
    r"(?P=indent)\|[-| :]+\|[ ]*\n"  # separator row
    r"(?:(?P=indent)\|.+\|[ ]*\n)+",  # data rows
    re.MULTILINE,
)

# Matches an indented markdown ATX heading (## Heading).
_HEADING_RE = re.compile(
    r"^(?P<indent>[ ]+)(?P<hashes>#{1,6})[ ]+(?P<text>.+)$",
    re.MULTILINE,
)

# Matches markdown inline code (`code`) that is NOT already double-backtick RST.
# Handles the common case where `code`<letter> breaks RST inline markup rules.
# Excludes <> so RST links (`text <url>`_) are not mangled.
# Do not treat the closing backtick of an embedded RST reference
# (`` `text <url>`_ ``) as the start of inline code. Otherwise a later
# `` `code` `` on the same line is swallowed and both constructs break.
_INLINE_CODE_RE = re.compile(
    r"(?<![>`])(`)((?!`)(?:[^`\n<>])+)\1(?!`)",
)

# Sphinx role prefix immediately before a backtick: :role:` or :domain:role:`
# (e.g. :rust:any:`path`, :class:`Foo`). Used so inline-code conversion does not
# turn valid roles into double-backtick literals.
_ROLE_PREFIX_RE = re.compile(
    r":[a-zA-Z][\w.-]*(?::[a-zA-Z][\w.-]*)?:$",
)

# Matches markdown hyperlinks: [text](url)
_MD_LINK_RE = re.compile(
    r"\[(?P<text>[^\[\]]+)\]\((?P<url>https?://[^)]+)\)",
)
# Characters that terminate an RST embedded URI or the interpreted-text
# delimiters around it. Rewriting those URLs builds a second reference.
_UNSAFE_URL_CHARS = re.compile(r"[\x00-\x20\x7f<>`\\]")
_RST_REF_RE = re.compile(r"`[^`\n]+<[^>\n]+>`_")

# Matches rustdoc intra-doc links: [`code`] or [``code``] (without a URL part).
_INTRADOC_LINK_RE = re.compile(
    r"\[`{1,2}(?P<name>[^`\]]+)`{1,2}\](?!\()",
)


def _unsafe_image_target(target: str) -> bool:
    """Return whether an image path can leave the Sphinx source tree.

    Sphinx resolves ``image::`` targets and copies readable files into the
    build. Absolute paths and ``..`` segments become reads outside ``srcdir``.
    Remote ``http(s)`` URIs are left alone; Sphinx does not fetch them.
    """
    if "\x00" in target:
        return True
    lowered = target.lower()
    if lowered.startswith(("https://", "http://")):
        return False
    if "://" in target or lowered.startswith("file:"):
        return True
    normalized = target.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:/", normalized):
        return True
    return any(part == ".." for part in normalized.split("/"))


def _pandoc_output_unsafe(rendered: str) -> bool:
    """Return whether pandoc RST would introduce an active sink.

    Markdown tables are inert text inside RST. Pandoc can turn the same bytes
    into ``javascript:`` links, ``.. raw::`` blocks, or ``image::`` paths that
    Sphinx will read.
    """
    if _RAW_DIRECTIVE_RE.search(rendered) or _BAD_URI_RE.search(rendered):
        return True
    return any(
        _unsafe_image_target(target) for target in _IMAGE_DIRECTIVE_RE.findall(rendered)
    )


def _pandoc(markdown: str) -> str:
    """Convert a markdown fragment to RST via pandoc.

    Parameters
    ----------
    markdown : str
        The markdown text to convert.

    Returns
    -------
    str
        The converted RST text, or the original markdown if pandoc fails or
        its output would add a raw HTML block, a non-http(s) URI, or an
        image path that escapes the source tree.

    ``raw_html`` is disabled so Rust generics such as ``Vec<T>`` stay text
    instead of being parsed as HTML and dropped.
    """
    try:
        result = subprocess.run(
            [
                "pandoc",
                "-f",
                "markdown-smart-raw_html",
                "-t",
                "rst",
                "--wrap=none",
            ],
            input=markdown,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        _log.warning("[rustdoc_postprocess] pandoc failed: %s", exc)
        return markdown
    if result.returncode != 0:
        _log.warning("[rustdoc_postprocess] pandoc failed: %s", result.stderr)
        return markdown
    if _pandoc_output_unsafe(result.stdout):
        _log.warning("[rustdoc_postprocess] rejected unsafe pandoc output")
        return markdown
    return result.stdout


def _iter_lines(content: str) -> list[tuple[int, int, str, bool]]:
    """Split *content* into ``(start, end, text, newline)`` rows.

    *end* is the index just after the line, including its newline when present.
    *text* excludes that newline.
    """
    lines: list[tuple[int, int, str, bool]] = []
    start = 0
    n = len(content)
    while start < n:
        nl = content.find("\n", start)
        if nl == -1:
            lines.append((start, n, content[start:], False))
            break
        lines.append((start, nl + 1, content[start:nl], True))
        start = nl + 1
    return lines


def _index_lines(
    content: str,
) -> tuple[list[tuple[int, int, str, bool]], dict[str, list[int]]]:
    """Index lines and the positions of possible closing fences."""
    lines = _iter_lines(content)
    closes: dict[str, list[int]] = {}
    for idx, (_start, _end, text, _nl) in enumerate(lines):
        match = _FENCE_CLOSE_LINE.fullmatch(text)
        if match:
            closes.setdefault(match.group("indent"), []).append(idx)
    return lines, closes


def _format_fence(indent: str, lang: str, body: str) -> str:
    """Render one fenced block the way the old substitution did."""
    lang = lang or "none"
    body_indent = indent + "   "
    formatted: list[str] = []
    for line in body.split("\n"):
        stripped = line.rstrip()
        if stripped:
            if stripped.startswith(indent):
                stripped = stripped[len(indent) :]
            formatted.append(body_indent + stripped)
        else:
            formatted.append("")
    while formatted and not formatted[-1].strip():
        formatted.pop()
    body_text = "\n".join(formatted)
    return f"{indent}.. code-block:: {lang}\n\n{body_text}\n"


def _match_fence(
    content: str,
    lines: list[tuple[int, int, str, bool]],
    closes: dict[str, list[int]],
    index: int,
) -> tuple[int, int, int, str] | None:
    """Return ``(close_index, start, match_end, replacement)`` for a fence.

    The match end excludes the newline after the closing fence, matching the
    ``$`` anchor of the old expression. Leading whitespace-only lines are not
    part of the body, again matching ``\\s*\\n`` before the body.
    """
    start, _end, text, newline = lines[index]
    if not newline:
        return None
    opened = _FENCE_OPEN_LINE.fullmatch(text)
    if not opened:
        return None
    listing = closes.get(opened.group("indent"), [])
    found = bisect.bisect_right(listing, index)
    if found >= len(listing):
        return None
    close_i = listing[found]
    close_start, _close_end, close_text, _close_nl = lines[close_i]
    body_i = index + 1
    while body_i < close_i and lines[body_i][2].strip() == "":
        body_i += 1
    body = "" if body_i >= close_i else content[lines[body_i][0] : close_start]
    match_end = close_start + len(close_text)
    replacement = _format_fence(opened.group("indent"), opened.group("lang"), body)
    return close_i, start, match_end, replacement


def _indent_width(text: str) -> int:
    return len(text) - len(text.lstrip(" "))


def _indented_content_end(
    lines: list[tuple[int, int, str, bool]],
    start_idx: int,
    marker_indent: int,
) -> int | None:
    """Return the line index after a more-indented block, or None if absent.

    Blank lines belong to the block when indented content follows them. The
    block stops at the first non-blank line that is not indented further than
    *marker_indent*.
    """
    i = start_idx
    n = len(lines)
    saw = False
    while i < n:
        text = lines[i][2]
        if text.strip() == "":
            i += 1
            continue
        if _indent_width(text) <= marker_indent:
            break
        saw = True
        i += 1
    if not saw:
        return None
    return i


def _convert_prose(content: str) -> str:
    """Apply markdown conversions to text that is not a literal code region."""
    content = _convert_links(content)
    content = _convert_tables(content)
    content = _convert_headings(content)
    content = _convert_inline_code(content)
    return content


def _postprocess_content(content: str) -> str:
    """Convert markdown fragments, leaving literal code untouched.

    Fenced blocks are converted to ``code-block`` directives without running
    link, table, heading, or inline-code substitutions on their bodies.
    Existing code directives and RST literal blocks are copied through so a
    second pass does not rewrite the code the first pass preserved.
    """
    lines, closes = _index_lines(content)
    parts: list[str] = []
    prose_at = 0
    i = 0
    nlines = len(lines)

    def flush(until: int) -> None:
        nonlocal prose_at
        if until > prose_at:
            parts.append(_convert_prose(content[prose_at:until]))
        prose_at = until

    while i < nlines:
        start, end, text, _nl = lines[i]
        code = _CODE_DIRECTIVE_LINE.fullmatch(text)
        if code:
            end_i = _indented_content_end(lines, i + 1, len(code.group("indent")))
            if end_i is None:
                end_i = i + 1
            flush(start)
            block_end = lines[end_i][0] if end_i < nlines else len(content)
            parts.append(content[start:block_end])
            prose_at = block_end
            i = end_i
            continue

        mark = _LITERAL_MARK_LINE.fullmatch(text)
        if mark and not _DIRECTIVE_LINE.match(text):
            end_i = _indented_content_end(lines, i + 1, len(mark.group("indent")))
            if end_i is not None:
                flush(end)
                block_end = lines[end_i][0] if end_i < nlines else len(content)
                parts.append(content[end:block_end])
                prose_at = block_end
                i = end_i
                continue

        matched = _match_fence(content, lines, closes, i)
        if matched is not None:
            close_i, fence_start, match_end, replacement = matched
            flush(fence_start)
            parts.append(replacement)
            prose_at = match_end
            i = close_i + 1
            continue
        i += 1

    flush(len(content))
    return "".join(parts)


def _convert_fences(content: str) -> str:
    """Convert markdown code fences to RST code-block directives.

    Parameters
    ----------
    content : str
        RST file content potentially containing indented markdown code fences.

    Returns
    -------
    str
        Content with code fences replaced by ``.. code-block::`` directives.
    """

    lines, closes = _index_lines(content)
    out: list[str] = []
    pos = 0
    i = 0
    nlines = len(lines)
    while i < nlines:
        matched = _match_fence(content, lines, closes, i)
        if matched is not None:
            close_i, start, match_end, replacement = matched
            out.append(content[pos:start])
            out.append(replacement)
            pos = match_end
            i = close_i + 1
            continue
        i += 1
    out.append(content[pos:])
    return "".join(out)


def _convert_tables(content: str) -> str:
    """Convert markdown tables to RST tables via pandoc.

    Parameters
    ----------
    content : str
        RST file content potentially containing indented markdown tables.

    Returns
    -------
    str
        Content with markdown tables replaced by RST grid tables.
    """

    def _replace(m: re.Match) -> str:
        indent = m.group("indent")
        raw = m.group(0)
        table_md = textwrap.dedent(raw)
        rst = _pandoc(table_md)
        # Failure and rejected output come back unchanged. Keep the original
        # bytes, including indentation, instead of rebuilding the table.
        if rst == table_md:
            return raw
        rst = rst.rstrip("\n")
        lines = [indent + line if line.strip() else "" for line in rst.split("\n")]
        return "\n".join(lines) + "\n"

    return _TABLE_RE.sub(_replace, content)


def _convert_links(content: str) -> str:
    """Convert markdown links to RST.

    Parameters
    ----------
    content : str
        RST file content potentially containing markdown-style links.

    Returns
    -------
    str
        Content with ``[text](url)`` converted to ```text <url>`_`` and
        rustdoc intra-doc links ``[`name`]`` converted to ````name````.
    """

    def _md_link(m: re.Match[str]) -> str:
        url = m.group("url")
        if _UNSAFE_URL_CHARS.search(url):
            return m.group(0)
        text = m.group("text").replace("`", "")
        text = re.sub(r"[\x00-\x1f\x7f]", "", text)
        text = " ".join(text.split())
        if not text:
            return m.group(0)
        return f"`{text} <{url}>`_"

    def _process_line(line: str) -> str:
        stripped = line.lstrip()
        if stripped.startswith("..") or stripped.startswith(":"):
            return line
        line = _MD_LINK_RE.sub(_md_link, line)
        line = _INTRADOC_LINK_RE.sub(r"``\g<name>``", line)
        return line

    return "\n".join(_process_line(line) for line in content.split("\n"))


def _convert_inline_code(content: str) -> str:
    """Convert markdown inline code to RST double-backtick literals.

    Sphinx interpreted-text roles (``:role:`text```, ``:domain:role:`text```)
    are left unchanged so sphinxcontrib-rust re-export lists like
    ``* :rust:any:`crate::mod::Item``` keep working.

    Parameters
    ----------
    content : str
        RST file content potentially containing markdown single-backtick code.

    Returns
    -------
    str
        Content with single-backtick code converted to double-backtick literals.
    """

    def _repl(m: re.Match[str]) -> str:
        before = m.string[: m.start()]
        if _ROLE_PREFIX_RE.search(before):
            return m.group(0)
        return f"``{m.group(2)}``"

    def _process_line(line: str) -> str:
        stripped = line.lstrip()
        if stripped.startswith("..") or stripped.startswith(":"):
            return line
        return _INLINE_CODE_RE.sub(_repl, line)

    return "\n".join(_process_line(line) for line in content.split("\n"))


def _convert_headings(content: str) -> str:
    """Convert markdown ATX headings to bold labels.

    RST section headings cannot appear inside directive bodies, so we
    convert ``## Heading`` to ``**Heading**`` which renders as bold.

    Parameters
    ----------
    content : str
        RST file content potentially containing markdown ATX headings.

    Returns
    -------
    str
        Content with headings replaced by bold text.
    """

    def _emphasize(text: str) -> str:
        """Bold the heading, leaving embedded RST references outside ``**``."""
        parts: list[str] = []
        pos = 0
        found = False
        for match in _RST_REF_RE.finditer(text):
            found = True
            before = text[pos : match.start()].strip()
            if before:
                parts.append(f"**{before}**")
            parts.append(match.group(0))
            pos = match.end()
        if not found:
            return f"**{text}**"
        after = text[pos:].strip()
        if after:
            parts.append(f"**{after}**")
        return " ".join(parts)

    def _replace(m: re.Match) -> str:
        indent = m.group("indent")
        text = m.group("text").strip()
        return f"{indent}{_emphasize(text)}"

    return _HEADING_RE.sub(_replace, content)


def _is_within(root: Path, path: Path) -> bool:
    """Return whether *path* resolves inside *root* (both should be absolute)."""
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def _confined_directory(srcdir: Path, configured: object) -> Path | None:
    """Resolve a configured directory and refuse one outside *srcdir*."""
    if not isinstance(configured, str) or not configured or "\x00" in configured:
        _log.warning("[rustdoc_postprocess] ignoring invalid rst dir %r", configured)
        return None
    raw = Path(configured)
    candidate = raw if raw.is_absolute() else srcdir / raw
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        _log.warning(
            "[rustdoc_postprocess] cannot resolve rst dir %s: %s", configured, exc
        )
        return None
    if not _is_within(srcdir, resolved):
        _log.warning(
            "[rustdoc_postprocess] rst dir %s escapes the source directory",
            configured,
        )
        return None
    return resolved


def _confined_file(srcdir: Path, configured: object) -> Path | None:
    """Resolve a file and refuse one that lands outside *srcdir*.

    ``Path.resolve`` follows symlinks, so a path inside the tree that points
    at an outside file is rejected. The returned path is the real file.
    """
    if not isinstance(configured, str) or not configured or "\x00" in configured:
        _log.warning("[rustdoc_postprocess] ignoring invalid path %r", configured)
        return None
    raw = Path(configured)
    candidate = raw if raw.is_absolute() else srcdir / raw
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        _log.warning("[rustdoc_postprocess] cannot resolve %s: %s", configured, exc)
        return None
    if not _is_within(srcdir, resolved):
        _log.warning(
            "[rustdoc_postprocess] refusing path outside the source directory: %s",
            configured,
        )
        return None
    if not resolved.is_file():
        return None
    return resolved


def _iter_safe_rst_files(srcdir: Path, root: Path) -> Iterator[Path]:
    """Yield ``.rst`` files under *root* without following symlinks.

    Directory symlinks are not descended into. Symlink files are skipped so a
    link planted in the scan tree cannot redirect a rewrite.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept: list[str] = []
        for dirname in dirnames:
            child = Path(dirpath) / dirname
            if child.is_symlink() or not _is_within(srcdir, child):
                _log.warning(
                    "[rustdoc_postprocess] skipping directory outside the walk: %s",
                    child,
                )
                continue
            kept.append(dirname)
        dirnames[:] = kept
        for name in filenames:
            if not name.endswith(".rst"):
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not _is_within(srcdir, path):
                _log.warning(
                    "[rustdoc_postprocess] skipping rst file outside the walk: %s",
                    path,
                )
                continue
            yield path


def _read_utf8(path: Path) -> str | None:
    """Read *path* as UTF-8 without following a final symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    except OSError as exc:
        _log.warning("[rustdoc_postprocess] cannot read %s: %s", path, exc)
        return None
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        try:
            return handle.read()
        except UnicodeDecodeError:
            _log.warning("[rustdoc_postprocess] skipping non-utf-8 file %s", path)
            return None


def _write_utf8(path: Path, text: str) -> bool:
    """Overwrite *path* without following a final symlink."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC | _NOFOLLOW)
    except OSError as exc:
        _log.warning("[rustdoc_postprocess] cannot write %s: %s", path, exc)
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return True


def postprocess_rst_files(app: Sphinx) -> None:
    """Walk generated RST files and convert markdown fragments.

    Scans the directory specified by the ``rustdoc_postprocess_rst_dir``
    config value (a subdirectory of ``app.srcdir``) for ``.rst`` files and
    applies markdown-to-RST conversions. Paths that resolve outside the
    source directory, symlinks, and files that are not valid UTF-8 are
    skipped.

    Parameters
    ----------
    app : Sphinx
        The Sphinx application instance.
    """
    srcdir = Path(app.srcdir).resolve()
    root = _confined_directory(srcdir, app.config.rustdoc_postprocess_rst_dir)
    if root is None or not root.is_dir():
        return

    for rst_file in sorted(_iter_safe_rst_files(srcdir, root)):
        original = _read_utf8(rst_file)
        if original is None:
            continue
        converted = _postprocess_content(original)
        if converted == original:
            continue
        try:
            display = rst_file.resolve().relative_to(srcdir)
        except ValueError:
            display = rst_file.name
        _log.info("[rustdoc_postprocess] Converted markdown in %s", display)
        _write_utf8(rst_file, converted)


def inject_rust_toctree(app: Sphinx) -> None:
    """Append a toctree snippet to a target RST file.

    Reads the ``rustdoc_postprocess_toctree_target`` and
    ``rustdoc_postprocess_toctree_rst`` config values. If either is empty,
    the injection is skipped. The target must resolve to a real file inside
    the source directory.

    Parameters
    ----------
    app : Sphinx
        The Sphinx application instance.
    """
    target = app.config.rustdoc_postprocess_toctree_target
    toctree_rst = app.config.rustdoc_postprocess_toctree_rst
    if not target or not toctree_rst:
        return

    srcdir = Path(app.srcdir).resolve()
    target_path = _confined_file(srcdir, target)
    if target_path is None:
        return

    content = _read_utf8(target_path)
    if content is None:
        return
    if toctree_rst.strip() in content:
        return

    updated = content.rstrip("\n") + "\n" + toctree_rst
    if _write_utf8(target_path, updated):
        _log.info("[rustdoc_postprocess] Injected toctree into %s", target)


def _on_builder_inited(app: Sphinx) -> None:
    """builder-inited callback: postprocess then inject toctree."""
    postprocess_rst_files(app)
    inject_rust_toctree(app)


def setup(app: Sphinx) -> dict:
    """Register the extension with Sphinx.

    Parameters
    ----------
    app : Sphinx
        The Sphinx application instance.

    Returns
    -------
    dict
        Extension metadata with version and parallel safety flags.
    """
    app.add_config_value("rustdoc_postprocess_rst_dir", "crates", "env")
    app.add_config_value("rustdoc_postprocess_toctree_target", "", "env")
    app.add_config_value("rustdoc_postprocess_toctree_rst", "", "env")
    app.connect("builder-inited", _on_builder_inited, priority=600)
    return {
        "version": __version__,
        "parallel_read_safe": True,
        "parallel_write_safe": True,
    }
