"""Settings of the manual. CITATION.cff and meerkat.toml give the rest."""

extensions = ["autoapi.extension", "meerkat.sphinx_site"]

autoapi_dirs = ["../../src"]
autoapi_type = "python"
intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "sphinx": ("https://www.sphinx-doc.org/en/master", None),
}

meerkat_nav_links = [
    {
        "title": "PyPI",
        "url": "https://pypi.org/project/sphinx-rustdoc-postprocess/",
        "external": True,
    },
]
