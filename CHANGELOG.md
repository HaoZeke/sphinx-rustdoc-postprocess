# Changelog

All notable changes to this project will be documented in this file.

<!-- towncrier release notes start -->

## [0.1.2](https://github.com/HaoZeke/sphinx-rustdoc-postprocess/releases/tag/v0.1.2) - 2026-12-19

### Bugfixes

- Confine RST writes within the target directory, harden pandoc sanitization, and preserve code blocks during post-processing.

## [0.1.1](https://github.com/HaoZeke/sphinx-rustdoc-postprocess/releases/tag/v0.1.1) - 2026-07-09

### Bugfixes

- Preserve Sphinx roles such as ``:rust:any:`path``` during inline-code conversion so sphinxcontrib-rust re-export lists stay valid. (#11)
