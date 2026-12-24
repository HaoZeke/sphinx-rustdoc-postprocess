"""Sphinx configuration for sphinx-rustdoc-postprocess docs."""

project = "sphinx-rustdoc-postprocess"
author = "Rohit Goswami"
copyright = '2025, <a href="https://rgoswami.me">Rohit Goswami</a>'

extensions = [
    "autoapi.extension",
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
try:
    import sphinx_sitemap  # noqa: F401

    extensions.append("sphinx_sitemap")
except ImportError:
    pass
html_extra_path = ["robots.txt", "llms.txt", "llms-full.txt"]
