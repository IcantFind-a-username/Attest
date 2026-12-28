# R-01 startup diagnostic

The sample comprises the four distinct base revisions of attrs whose historical
runs in D-286 and D-288 reported missing JUnit. Keep the previous results.
The only subject of this new experiment is startup of one constant passing
test. Preserve the original conftest.py, project configuration, driver,
interpreter, pytest and read-only no-network production adapter.

Require both a literal hypothesis test dependency under pyproject.toml
and a direct import in the merge base's root conftest.py. No automatic
installation or reading dependencies from the reviewed head. Use exactly
Hypothesis 6.179.0 and sortedcontainers 2.4.0 in the extended environment.
All rows use fresh trees. Each arm runs once on all four, no partial selection.

1. Copy package directories and metadata from the pinned D-286 observer image.
   Retain the layout failures. Three top-level files were absent.
2. Copy all seven entries under site-packages. Validate their installed file
   digests. Retain the compatibility failure. The donor holds a 3.13 extension.
3. Use the same two versions from the [wheel inventory](wheelhouse.json).
   Verify each SHA-256. Build from local images and a wheel-only context with
   network disabled. The 3.12 runtime uses the cp311-abi3 wheel. The 3.13
   runtime uses the cp313 wheel. Inspect the layer prefix, RECORD and WHEEL.
   This arm supersedes neither the earlier startup results nor any review.

Each correction is a new development measurement. No historical behavioral
probe is bought, replaced or credited. No model, service charge or remote write.
See the [report](../../../docs/acceptance/2026-12-28-runtime-extra.md).
