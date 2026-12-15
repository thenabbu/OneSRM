# Releases

[GitHub Releases](https://github.com/thenabbu/OneSRM/releases) holds release notes
and each published release's `release.json` record.

1. Update `VERSION`, `pyproject.toml`, and `uv.lock` together before promoting.
   Use patch for fixes, minor for new capabilities, and major for a breaking
   change. Pure documentation changes need no release.
2. Merge the green promotion PR into `main`.
3. Delivery builds native images, tests and scans the platform digests, and
   assembles the OCI index. It deploys that digest to staging and then
   production, then publishes the release version, source SHA, manifest
   digest, platform digests, and Actions URL in `release.json`.
4. Run `bash scripts/post_deploy.sh vX.Y.Z` to compare the actual running image
   with the release record.

The release notes come from commit subjects. Write subjects for readers.
Resume a partial release by rerunning failed jobs in its Delivery run to use
the same candidate. See [the runbook](runbook.md) for recovery procedures.
