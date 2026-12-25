# Vendored Download Engine (`icloudpd`)

This directory vendors PhotoJetty's fork of [`icloudpd`](https://github.com/icloud-photos-downloader/icloud_photos_downloader) directly into the main `PhotoJetty` repository so the Universal Docker build and fnOS Native FPK build both run from a single branch.

- **Upstream baseline**: `icloudpd v1.36.2` (`7c6eb78`)
- **Fork commit merged**: `b50d788` (`main`)
- **License**: MIT (see [LICENSE.md](LICENSE.md))
- **Excluded**: `.venv/`, `tests/vcr_cassettes/`, and compiled caches

## Opt-in PhotoJetty Additions
- `src/icloudpd/photojetty_session.py`: non-interactive session check JSON contract
- `src/icloudpd/photojetty_albums.py`: read-only library/album discovery CLI
- `--preserve-original-jpeg-extension`: opt-in flag preserving `.JPEG`/`.jpeg` on `public.jpeg` originals (default off)
