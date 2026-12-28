# Client checks and native releases

## Source checks

Every selected Python version runs the entire test suite. Documentation changes
select Python 3.12. Ordinary Python changes select 3.11 and 3.12. Security,
configuration, runtime, dependency, build and CI changes select all versions in
the matrix. Main builds and unknown paths also select the full matrix.

CI installs the locked development dependencies with uv. Pytest records native
node IDs in JUnit. Collection and execution must match exactly with zero skips.
Allure checks the full inventory for failed and broken cases. Source CI also
tests the release controls without any publishing credentials.

Run the release checks locally from the repository root with Node.js 24 and uv.

```sh
uv run --locked --extra dev python -m unittest discover -s ci -p 'test_*.py'
node --test ci/test-*.cjs
actionlint .github/workflows/*.yml
```

## Preparing a signed candidate

Each release uses three previously tested CPython 3.11 ABI3 wheels, one each for
macOS 14+ arm64, Linux x86-64 with glibc 2.34+ and Windows x64. Keep the
native build evidence and review its origin, installation results, source tree
and wheel digests before signing. An independently controlled release signer
attests to those exact bytes. Keep the private key outside this repository and
its workflows.

Use a clean checkout of the reviewed revision. Copy the three wheels and the
original `CLIENT_TREE` from the approved builder to an empty staging directory.
`CLIENT_TREE` contains the Git tree ID of the client checkout with a trailing
line feed. The same source tree can be transferred without sharing commit
history. Compare the tree to the reviewed client and the three SHA-256 values
to the approved build record. Stop on any difference.

```sh
set -eu
git rev-parse 'HEAD^{tree}' | cmp - candidate/CLIENT_TREE
(cd candidate && export LC_ALL=C && sha256sum -- *.whl CLIENT_TREE > SHA256SUMS)
cat candidate/SHA256SUMS
```

Use a bytewise sort for wheel names and the standard `sha256sum` two-space
separator. Sign the complete four-line `SHA256SUMS` file with Ed25519 to
produce `SHA256SUMS.sig`. For each wheel, also sign just its checksum line,
including the final line feed, to produce `<wheel filename>.sig`. The client
uses these detached signatures for individual wheel verification. All four
signatures are raw 64-byte values.

Verify the nine files against a trusted PEM public key obtained independently
of the candidate. Replace the version and key path as needed.

```sh
uv run --locked python ci/check_release.py candidate --tag v2.0.0 --public-key /path/to/release.pub
```

## Verification and publication

1. Configure the protected `native-wheels` environment with the independently
   verified Ed25519 PEM in `WHEEL_SIGNING_PUBLIC_KEY`. Limit access to the
   protected main branch and release tags. Configure PyPI Trusted Publishing
   for `release.yml` and the protected `pypi` environment.
2. Stage the nine verified files as assets on one unpublished draft with tag
   name `candidate-v2.0.0` for version 2.0.0. Keep this staging draft separate
   from the final release.
3. Run **Release** manually on `main` to validate the candidate. Manual runs
   cannot publish. The workflow requires a successful main CI run for the
   exact commit, verifies all signatures, compares the source tree, checks
   each packaged module and protocol against the checkout and runs Twine.
4. Only after approval, create the release tag for that same commit in the
   public `lightnow-ai/lightnow-proxy` repository. Release Please prepares
   version PRs only. The tag must match the package and Registry versions.
5. The tag workflow repeats verification and forwards the unchanged wheels
   to PyPI. After PyPI succeeds, the remaining jobs publish the signed files
   on GitHub, publish the Registry metadata and request a Homebrew update.
   Verify each downstream result separately.

A missing candidate, signing key, signature or successful main CI blocks
publication. The release workflow never rebuilds packages.
