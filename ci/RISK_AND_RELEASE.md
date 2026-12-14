# Client source gates and release reuse

CLI and Proxy remain native FeatureStack `clientArtifacts`; their PR wheel
manifest, Actions run/attempt, exact head/checkout revisions and wheel digest
remain unchanged. FeatureStack baseline integration and Kargo native acceptance
continue to consume those immutable tested distributions.

Every selected Python version executes the entire source suite. Documentation
changes select Python 3.12, ordinary Python changes select 3.11 and 3.12, and
security/configuration/runtime/dependency/build/CI changes select all three
supported versions. Unknown paths and main builds select all three. This reduces
compatibility duplication without weakening the principal source suite.

All selected source suites use `uv run --locked` with uv 0.11.26. The runtime
Docker image uses the same committed lock with `uv sync --locked --no-dev
--no-editable` and the official digest-pinned uv binary. It keeps the installed
entry point, Tini and non-root identity; a lock update cannot silently resolve a
different environment for the image. Runtime startup still belongs to Jenkins.

The release resolver's existing fixtures additionally run under the exact
github-script 9.0.0 action in normal source CI, without release permissions or
real API calls. The action supplies native Octokit/context/core; the fixture
replaces only the workflow-run response and checks the same exact-source
success/wait/failure cases. Package publication waits for this contract too.
Only this tested 8-to-9.0.0 release-action update and root uv lock maintenance
gain automerge; all other existing review boundaries remain.

Pytest's public collection hook records native node IDs in independent JUnit.
Collection and execution must match exactly; the current reviewed skip baseline
is empty. Native Allure 3.33 gates zero failed/broken cases and requires the
entire discovered required count to pass. Raw pytest errors also block package
publication. Original results use Allure's native ZIP packer; report HTML is
compressed once and uploaded with collection and JUnit evidence.

A tag release waits for successful main CI at exactly the tag commit, downloads
that run's checked wheel and sdist, checks tag/package identity and forwards the
same bytes to GitHub and PyPI. There is no tag test/build fallback. Expired or
missing source artifacts require an explicit source CI rerun. Keep successful
main artifacts retained until release publication; this uses the repository's
Actions artifact retention policy. PR artifacts retain their existing schema.

Proxy Jenkins separately builds its actual runtime Docker image and executes
its installed entry point smoke. Source pytest belongs to Actions; it previously
copied source into the runtime image and installed a separate dev environment,
so that duplicate suite did not validate the installed image distribution.

Before building that image, Jenkins archives `checkout-source-v1.json` with
`schemaVersion: 1`, `repository`, native `jobFullName` and integer `buildNumber`,
plus the actual Git `revision` and ordered `parents`. It records the checkout's
commit object, including a locally created merge, rather than a current remote
merge reference. The receipt is written and archived in an owned Jenkins
temporary subdirectory outside the Docker context and removed afterwards.
Only builds that publish this artifact provide this parent evidence; historical
builds without it remain unverified.
