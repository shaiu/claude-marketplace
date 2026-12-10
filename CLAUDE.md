# claude-marketplace

## Bump the plugin version with every change
Any change under `plugins/<name>/` must bump `version` in
`plugins/<name>/.claude-plugin/plugin.json` in the same PR.
`claude plugin update` compares only that string: a change merged under the
old version never reaches an installed copy (it reports "already at the latest
version"). CI (`.github/workflows/plugin-version.yml`) fails a PR that forgets.

Use semver: a new skill or behaviour change bumps the minor; a fix bumps the patch.

## main is protected by a ruleset
`main` is protected by the GitHub ruleset in `.github/rulesets/main.json`:
every change goes through a pull request, and nobody (admins included) can
push to main directly, force-push it or delete it. Its bypass list is empty on
purpose. To change the protection, edit that file, merge it, then re-run
`scripts/ruleset.sh apply shaiu/claude-marketplace`.
`scripts/ruleset.sh check shaiu/claude-marketplace` exits 0 only when the live
ruleset matches the file. Tests: `python3 -m unittest discover -s tests`.
