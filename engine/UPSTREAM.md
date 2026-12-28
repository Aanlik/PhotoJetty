# Vendored Download Engine (`icloudpd`)

This directory vendors PhotoJetty's fork of [`icloudpd`](https://github.com/icloud-photos-downloader/icloud_photos_downloader) directly into the main `PhotoJetty` repository so the Universal Docker build and fnOS Native FPK build both run from a single branch.

- **Upstream baseline**: `icloudpd v1.37.0` (`3801d26`)
- **Previous fork baseline**: `b50d788` (`main`)
- **License**: MIT (see [LICENSE.md](LICENSE.md))
- **Excluded**: `.venv/`, `tests/vcr_cassettes/`, and compiled caches

## Opt-in PhotoJetty Additions
- `src/icloudpd/photojetty_session.py`: non-interactive session check JSON contract
- `src/icloudpd/photojetty_albums.py`: read-only library/album discovery CLI
- `--preserve-original-jpeg-extension`: opt-in flag preserving `.JPEG`/`.jpeg` on `public.jpeg` originals (default off)

## Porting the safety changes

The web service constructs an allowlisted download command. Keep application decisions, SMTP and task history in `app/`; do not replace the allowlist with passthrough CLI arguments when updating upstream. The engine adapters `photojetty_inventory.py` and `photojetty_stage.py` attach identity records and private temporary files to the actual media/XMP write. The worker rechecks authorization with its parent before publishing. The bundled standalone CLI is **not** the application's cleanup authorization interface.

For the pinned release, compare [original assertions and intentional differences](../docs/reviews/evidence-icloudpd-137/integrated-engine-tests.md). Run `tests/run_upstream_engine.sh` against the matching upstream Git object and preserve the no-overwrite, no-adoption, bounded-retry and privacy contracts. A newly passing assertion that adopts an old JPG is a regression for PhotoJetty.
