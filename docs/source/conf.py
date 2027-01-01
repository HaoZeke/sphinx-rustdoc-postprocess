"""Sphinx configuration for sphinx-rustdoc-postprocess docs."""

project = "sphinx-rustdoc-postprocess"
author = "Rohit Goswami"
copyright = '2025, <a href="https://rgoswami.me">Rohit Goswami</a>'

extensions = [
    "autoapi.extension",
    "sphinx_sitemap",
    "sphinx.ext.intersphinx",
]

autoapi_dirs = ["../../src"]
autoapi_type = "python"

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "sphinx": ("https://www.sphinx-doc.org/en/master", None),
}

templates_path = ["_templates"]

html_static_path = ["_static"]
html_theme = "shibuya"
html_theme_options = {
    "github_url": "https://github.com/HaoZeke/sphinx-rustdoc-postprocess",
    "nav_links": [
        {
            "title": "PyPI",
            "url": "https://pypi.org/project/sphinx-rustdoc-postprocess/",
            "external": True,
        },
    ],
}

# -- Discoverability and SEO -------------------------------------------------
html_baseurl = "https://haozeke.github.io/sphinx-rustdoc-postprocess/"
sitemap_url_scheme = "{link}"
html_extra_path = ["robots.txt", "llms.txt", "llms-full.txt"]


def _page_metadata(app, pagename, templatename, context, doctree):
    """Use a page summary or a named manual entry for reference pages."""
    from docutils import nodes

    meta = dict(context.get("meta") or {})
    if not meta.get("image") and not meta.get("cover"):
        meta["cover"] = html_baseurl + "_static/preview.png"
    if not meta.get("description"):
        summary = (
            "Render Markdown tables, links and code blocks from Rust doc "
            "comments as reStructuredText in Sphinx using "
            "sphinx-rustdoc-postprocess."
        )
        if pagename != "index" and doctree is not None:
            for node in doctree.findall(nodes.paragraph):
                text = " ".join(node.astext().split())
                if len(text) >= 45:
                    if len(text) <= 170:
                        summary = text
                    else:
                        summary = text[:167].rsplit(" ", 1)[0] + "..."
                    break
        meta["description"] = summary
    context["meta"] = meta


def _publish_well_known(app, exception):
    """Copy .well-known discovery assets and .nojekyll into the HTML output."""
    if exception is not None or app.builder.name not in ("html", "dirhtml"):
        return
    import shutil
    from pathlib import Path as _Path

    src_dir = _Path(app.confdir) / ".well-known"
    out_dir = _Path(app.outdir)
    if src_dir.is_dir():
        shutil.copytree(src_dir, out_dir / ".well-known", dirs_exist_ok=True)
    (out_dir / ".nojekyll").touch()


exclude_patterns = [".well-known"]


def setup(app):
    app.connect("html-page-context", _page_metadata, priority=450)
    app.connect("build-finished", _publish_well_known)
