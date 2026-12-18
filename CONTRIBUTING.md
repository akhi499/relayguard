# Contributing

Use mock mode and synthetic data. Run the [test plan](TESTING.md) before submitting changes. Include a focused regression test with billing, authentication or recovery fixes. Never attach secrets, live prompts, customer logs or deployment files to issues. Follow [SECURITY.md](SECURITY.md) for private reports.

## Maintainer release procedure

1. Review dependency changes and image scans. Enable private vulnerability reporting, tag protection and required reviewers on the GitHub release environment. Verify the MIT license, ownership and contact details before public distribution.
2. Set the package version in both frontend package files. Update the changelog and the measured test matrix. Inspect `git ls-files` and run `python scripts/package.py` from a clean checkout. Review the ZIP manifest. The script uses tracked paths by default. Its credential pattern checks are only a secondary safeguard.
3. Run CI from a trusted tag matching the frontend version, for example `v0.2.0-beta.1`. Inspect the mock screenshots artifact. The optional release workflow requires manual dispatch from that tag with publication selected. It rechecks the images, pushes versioned GHCR images and creates a draft GitHub release with a source archive and SHA-256 file. Approve only if you intend to publish the images.
4. Verify the draft from a fresh download on a second host. Publish only after the stated release gates are met. Source builds remain the default.

The offline landing page is in `site/`. It can be served independently as static files. Never serve the repository root, environment files or console as a public demo.
