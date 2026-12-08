# Build time fixture

`town.tar.gz` is a trimmed copy of Nashua, New Hampshire's folder in the
[Publick network](https://github.com/publick-org/publick.org) (`towns/nashua-nh/`),
with the network's `defaults/` it takes its settings from, as copied on
December 8, 2026. It keeps the meetings from October 1, 2026 on (221 of 726),
the summaries and translations they and the recordings name, and the first
2,000 characters of each summary's document text. Nashua has no 311 or
building permits section, so those pages aren't timed; nor are the share
cards, which need a browser. It's built in CI with a pull request's engine and
with its base's, to compare how long the two take (`.github/scripts/build_time.py`).
The data is the town's public record, under the network's CC BY 4.0 license.

Made with:

```sh
python .github/scripts/build_time.py fixture ../publick.org nashua-nh 2026-10-01 2000 tests/fixtures/build_time/town.tar.gz
```
