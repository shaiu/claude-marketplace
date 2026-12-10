# claude-marketplace

## Bump the plugin version with every change
Any change under `plugins/<name>/` must bump `version` in
`plugins/<name>/.claude-plugin/plugin.json` in the same PR.
`claude plugin update` compares only that string: a change merged under the
old version never reaches an installed copy (it reports "already at the latest
version"). CI (`.github/workflows/plugin-version.yml`) fails a PR that forgets.

Use semver: a new skill or behaviour change bumps the minor; a fix bumps the patch.
