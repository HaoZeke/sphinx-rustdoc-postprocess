"""Regression tests for rewrite safety, path confinement, and pandoc failures."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from sphinx_rustdoc_postprocess import (
    _convert_fences,
    _convert_headings,
    _convert_inline_code,
    _convert_links,
    _convert_tables,
    inject_rust_toctree,
    postprocess_rst_files,
)


def _pipeline(content: str) -> str:
    """Same converter order as postprocess, for strings with no code regions."""
    content = _convert_fences(content)
    content = _convert_links(content)
    content = _convert_tables(content)
    content = _convert_headings(content)
    content = _convert_inline_code(content)
    return content


def _outside(tmp_srcdir: Path, name: str) -> Path:
    path = tmp_srcdir.parent / f"{name}-{tmp_srcdir.name}"
    path.mkdir()
    return path


def test_fenced_literal_and_code_block_not_rewritten(mock_app, write_rst):
    """Markdown rewrites must not mutate code that RST will display literally."""
    content = """\
.. py:function:: foo()

   Use `bar` outside.

   ```rust
   let x = `foo`;
   ## Title
   [docs](https://example.com)
   ```

   .. code-block:: python

      keep = `single`

Example::

   let y = `literal`;
"""
    path = write_rst("mymod.rst", content)
    postprocess_rst_files(mock_app)
    once = path.read_text(encoding="utf-8")
    postprocess_rst_files(mock_app)
    twice = path.read_text(encoding="utf-8")

    assert "let x = `foo`;" in once
    assert "## Title" in once
    assert "[docs](https://example.com)" in once
    assert "**Title**" not in once
    assert "keep = `single`" in once
    assert "let y = `literal`;" in once
    assert "``bar``" in once
    assert ".. code-block:: rust" in once
    assert once == twice


def test_unclosed_fence_finishes_quickly():
    """An unclosed fence followed by whitespace must not backtrack quadratically."""
    payload = "   ```rust\n" + (" \n" * 20000)
    started = time.perf_counter()
    result = _convert_fences(payload)
    elapsed = time.perf_counter() - started
    assert result == payload
    assert elapsed < 0.5


def test_symlink_rst_not_rewritten(mock_app, tmp_srcdir):
    outside = _outside(tmp_srcdir, "symlink-file")
    secret = outside / "secret.rst"
    original = "   Use `token` here.\n"
    secret.write_text(original, encoding="utf-8")
    (tmp_srcdir / "crates" / "link.rst").symlink_to(secret)
    good = tmp_srcdir / "crates" / "good.rst"
    good.write_text("   Use `bar` here.\n", encoding="utf-8")

    postprocess_rst_files(mock_app)

    assert secret.read_text(encoding="utf-8") == original
    assert "``bar``" in good.read_text(encoding="utf-8")


def test_symlinked_scan_root_not_rewritten(mock_app, tmp_srcdir):
    outside = _outside(tmp_srcdir, "symlink-root")
    secret = outside / "mod.rst"
    original = "   Use `token` here.\n"
    secret.write_text(original, encoding="utf-8")
    crates = tmp_srcdir / "crates"
    crates.rmdir()
    crates.symlink_to(outside, target_is_directory=True)

    postprocess_rst_files(mock_app)

    assert secret.read_text(encoding="utf-8") == original


def test_rst_dir_escape_not_rewritten(mock_app, tmp_srcdir):
    outside = _outside(tmp_srcdir, "escape-dir")
    secret = outside / "secret.rst"
    original = "   Use `token` here.\n"
    secret.write_text(original, encoding="utf-8")
    mock_app.config.rustdoc_postprocess_rst_dir = f"../{outside.name}"

    postprocess_rst_files(mock_app)

    assert secret.read_text(encoding="utf-8") == original


def test_absolute_rst_dir_outside_not_rewritten(mock_app, tmp_srcdir):
    outside = _outside(tmp_srcdir, "escape-abs")
    secret = outside / "secret.rst"
    original = "   Use `token` here.\n"
    secret.write_text(original, encoding="utf-8")
    mock_app.config.rustdoc_postprocess_rst_dir = str(outside)

    postprocess_rst_files(mock_app)

    assert secret.read_text(encoding="utf-8") == original


def test_toctree_escape_not_rewritten(mock_app, tmp_srcdir):
    outside = _outside(tmp_srcdir, "escape-toc")
    secret = outside / "idx.rst"
    original = "Index\n=====\n"
    secret.write_text(original, encoding="utf-8")
    mock_app.config.rustdoc_postprocess_toctree_target = f"../{outside.name}/idx.rst"
    mock_app.config.rustdoc_postprocess_toctree_rst = "\n.. toctree::\n\n   pwned\n"

    inject_rust_toctree(mock_app)

    assert secret.read_text(encoding="utf-8") == original


def test_toctree_symlink_not_rewritten(mock_app, tmp_srcdir):
    outside = _outside(tmp_srcdir, "symlink-toc")
    secret = outside / "idx.rst"
    original = "Index\n=====\n"
    secret.write_text(original, encoding="utf-8")
    link_dir = tmp_srcdir / "api"
    link_dir.mkdir()
    (link_dir / "index.rst").symlink_to(secret)
    mock_app.config.rustdoc_postprocess_toctree_target = "api/index.rst"
    mock_app.config.rustdoc_postprocess_toctree_rst = "\n.. toctree::\n\n   pwned\n"

    inject_rust_toctree(mock_app)

    assert secret.read_text(encoding="utf-8") == original


def test_non_utf8_does_not_abort(mock_app, write_rst):
    good = write_rst("a_good.rst", "   Use `bar` here.\n")
    bad = write_rst("b_bad.rst", "placeholder")
    raw = b"\xff\xfe not utf-8 \x80\n   `code`\n"
    bad.write_bytes(raw)

    postprocess_rst_files(mock_app)

    assert "``bar``" in good.read_text(encoding="utf-8")
    assert bad.read_bytes() == raw


@pytest.mark.pandoc
def test_table_preserves_generics_and_https_links():
    content = (
        "   | A | B |\n   |---|---|\n   | Vec<T> | [docs](https://example.com) |\n"
    )
    result = _convert_tables(content)
    assert "Vec<T>" in result
    assert "https://example.com" in result
    assert ".. raw::" not in result


@pytest.mark.pandoc
def test_table_javascript_link_not_emitted():
    content = "   | H |\n   |---|\n   | [x](javascript:alert`1`) |\n"
    assert _convert_tables(content) == content


@pytest.mark.pandoc
def test_table_image_traversal_not_emitted():
    content = "   | H |\n   |---|\n   | ![](../../../../etc/passwd) |\n"
    assert _convert_tables(content) == content


def test_link_beside_inline_code_stays_a_reference():
    content = "   See [docs](https://example.com) and `code`."
    result = _pipeline(content)
    assert "`docs <https://example.com>`_" in result
    assert "``code``" in result
    assert result == _pipeline(result)


def test_backticked_link_text_stays_a_reference():
    content = "   See [`Foo`](https://docs.rs/foo) here."
    result = _pipeline(content)
    assert "`Foo <https://docs.rs/foo>`_" in result
    assert result == _pipeline(result)


def test_unsafe_url_is_not_rewritten():
    content = "   [ok](https://example.com/>)"
    assert _convert_links(content) == content


def test_heading_keeps_markdown_link():
    content = "   ## See [docs](https://example.com)"
    result = _pipeline(content)
    assert "**See**" in result
    assert "`docs <https://example.com>`_" in result
    assert result == _pipeline(result)


@pytest.mark.parametrize(
    "exc",
    [
        subprocess.TimeoutExpired(cmd="pandoc", timeout=10),
        FileNotFoundError(2, "No such file or directory", "pandoc"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    ],
)
def test_pandoc_failure_keeps_table(monkeypatch, exc):
    def boom(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr("sphinx_rustdoc_postprocess.subprocess.run", boom)
    content = "   | H |\n   |---|\n   | a |\n"
    assert _convert_tables(content) == content
