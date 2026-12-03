# Repository settings

GitHub settings of this repository that are not stored in workflow files, with the reason for each, and how to apply and check the rulesets. The decision behind the rulesets is [ADR 0011](adr/0011-repository-rulesets.md); the workflow permissions are [ADR 0010](adr/0010-workflow-permissions.md).

## Visibility

The repository is public since 2026-12-03. Before the switch, the owner checked that:

- gitleaks over all branches (25 commits) found no leaks;
- the history contains no data files, key files or large files;
- commits, issues and pull requests contain nothing that should not be public;
- the default `GITHUB_TOKEN` permission was read-only.

## Security and Actions settings

| Setting | Value | Why |
|---|---|---|
| Private vulnerability reporting | on | Security issues are reported privately instead of in public issues (see `SECURITY.md`). |
| Dependabot alerts and security updates | on | Known vulnerabilities in dependencies are reported and fixed through pull requests. Version updates are configured in `.github/dependabot.yml`. |
| Secret scanning with push protection | on | GitHub rejects pushes that contain recognised secrets; this complements gitleaks in pre-commit and CI. |
| Fork pull request workflows | require approval for all external contributors | Code from a fork does not run in Actions until the owner approves it. |
| Actions must be pinned to a full-length commit SHA | on | Enforces the pinning rule of ADR 0009 for every workflow, not only by convention. |
| Default `GITHUB_TOKEN` permissions | read | A workflow without a `permissions` block gets read access only (ADR 0010). |
| GitHub Actions can create or approve pull requests | off | A workflow cannot approve its own changes into `main`. |

## Environment `nyc-open-data`

- **Deployment branches:** selected branches, `main` only. The deployment branch rule is matched against the run's `GITHUB_REF`, so a run started from any other branch does not get the environment.
- **Secret:** `NYC_OPEN_DATA_APP_TOKEN`, used only by the `measure` job of `measure-source.yml`.
- **Precedence:** when a secret exists at several levels, "the environment-level secret takes precedence" (GitHub docs, Secrets reference). Once the environment secret exists, the job uses it even while the old repository secret still exists.
- **Administrator bypass:** off (`can_admins_bypass` false), because the repository protection has no bypass actors (ADR 0011). GitHub's Actions documentation says: "By default, administrators can bypass the protection rules and force deployments to specific environments", and that environments can be configured "to disallow bypassing the protection rules". The REST documentation for environments does not list `can_admins_bypass`, although the live API returns it (it was `true`, the default, when the environment was created). The verification run on 2026-12-03 was started by an administrator and was still rejected, so even with the default the branch policy was not bypassed automatically.
- **Deployment entries:** by default, a job that references an environment creates a deployment object, so every measurement run adds an entry to the environment's deployment history. This is expected. GitHub also documents `deployment: false`, which uses "an environment's secrets and variables without creating a deployment object", but the documentation does not say whether deployment branch policies still apply in that mode. It is therefore not used: the `main`-only restriction is the reason for the environment.

## Rulesets

The rulesets are stored as JSON in `.github/rulesets/`, exactly as applied through the API. No ruleset has bypass actors, so the rules apply to every actor, including the owner and workflows that push with `GITHUB_TOKEN`. In particular, the `publish` job of `measure-source.yml`, which has `contents: write`, cannot push to `main` (pull request, status check and signature rules) and cannot force-push to or delete `measurements`. This follows from the rule definitions ("only users with bypass permissions can …") and the empty bypass list; the GitHub documentation does not mention `GITHUB_TOKEN` explicitly.

| Ruleset | ID | Target | Rules | Why |
|---|---|---|---|---|
| `main` | 28487833 | default branch (`~DEFAULT_BRANCH`) | restrict deletions; block force pushes; require signed commits; require a pull request (0 approvals, conversations must be resolved); require the status checks "Lint and file checks", "Tests" and "Secret scan (full history)" (not strict) | Every change to `main` goes through a pull request with green CI and signed commits. 0 approvals because the owner works alone and cannot approve their own pull request. |
| `measurements` | 28660658 | `refs/heads/measurements` | restrict deletions; block force pushes | Published measurements cannot be deleted or rewritten. |
| `release tags` | 28660660 | `refs/tags/v*` | restrict deletions; restrict updates | A version tag, once created, always points to the same commit. |

Things to keep in mind:

- The required status checks match CI job names. Renaming a job in `ci.yml` blocks every merge into `main` until the `main` ruleset is updated.
- Never add "require signed commits" or "restrict updates" to `measurements`: the bot commits are unsigned, and the `publish` job must be able to push.
- The `pull_request` rule allows the merge, squash and rebase methods (GitHub's default for `allowed_merge_methods`, visible in the live ruleset). Squash-only merging is a repository merge setting, not part of the ruleset.

### Apply a ruleset

Only a repository admin can apply rulesets. `gh api` fills in `{owner}` and `{repo}` from the current repository.

Create a new ruleset; the response contains the new ID, which belongs in the table above:

```bash
gh api -X POST "repos/{owner}/{repo}/rulesets" --input .github/rulesets/main.json
```

Replace an existing ruleset with the file content:

```bash
gh api -X PUT "repos/{owner}/{repo}/rulesets/28487833" --input .github/rulesets/main.json
```

Change process: edit the JSON file in a pull request, apply it with `PUT` after the merge, then run the drift check.

### Drift check

The live ruleset contains more fields than the file (`id`, `source`, timestamps, and default parameters such as `allowed_merge_methods`). The check therefore compares only the fields that the file contains; a rule or field added in GitHub, or a changed value, is reported as drift.

```bash
cat > "${TMPDIR:-/tmp}/ruleset-drift.jq" <<'EOF'
def shape($w):
  if ($w | type) == "object" and type == "object" then
    . as $v | reduce ($w | keys_unsorted[]) as $k ({}; .[$k] = ($v[$k] | shape($w[$k])))
  elif ($w | type) == "array" and type == "array" and length == ($w | length) then
    . as $v | [range(0; length) as $i | $v[$i] | shape($w[$i])]
  else . end;
$want[0] as $w
| shape($w) as $live
| if $live == $w then "in sync: \($w.name)"
  else "DRIFT: \($w.name)\n  file: \($w | tojson)\n  live: \($live | tojson)" end
EOF

for pair in main:28487833 measurements:28660658 release-tags:28660660; do
  name=${pair%%:*}
  id=${pair##*:}
  gh api "repos/{owner}/{repo}/rulesets/$id" \
    | jq -r --slurpfile want ".github/rulesets/$name.json" -f "${TMPDIR:-/tmp}/ruleset-drift.jq"
done
```

Expected output: `in sync: main`, `in sync: measurements`, `in sync: release tags`.

## Order of operations for the environment (#29)

1. Create the environment `nyc-open-data` with custom deployment branch policies and without administrator bypass (REST "Create or update an environment"; `protected_branches` and `custom_branch_policies` must have opposite values), then add the policy for the branch `main` (REST "Create a deployment branch policy", which requires `custom_branch_policies` to be true). The REST docs do not say what happens to fields left out of the `PUT`, so always send all of these fields with it:

   ```bash
   gh api -X PUT "repos/{owner}/{repo}/environments/nyc-open-data" -F "deployment_branch_policy[protected_branches]=false" -F "deployment_branch_policy[custom_branch_policies]=true" -F can_admins_bypass=false
   gh api -X POST "repos/{owner}/{repo}/environments/nyc-open-data/deployment-branch-policies" -f name=main -f type=branch
   ```

   Verify both. Expected: `can_admins_bypass` is `false`, `custom_branch_policies` is `true` and `protected_branches` is `false`, and there is exactly one policy, with `name` `main` and `type` `branch` (the key order in the output may differ):

   ```bash
   gh api "repos/{owner}/{repo}/environments/nyc-open-data" --jq '{can_admins_bypass, deployment_branch_policy}'
   gh api "repos/{owner}/{repo}/environments/nyc-open-data/deployment-branch-policies" --jq '.branch_policies[] | {name, type}'
   ```

2. Add the secret to the environment. The command prompts for the value without echoing it; the second command lists the environment's secret names (never values):

   ```bash
   gh secret set NYC_OPEN_DATA_APP_TOKEN --env nyc-open-data
   gh secret list --env nyc-open-data
   ```

3. Before merging, check that the branch rule works: `gh workflow run measure-source.yml --ref chore/harden-public-repo`. Observed on 2026-12-03 (run 47142714539, started by the owner, an administrator): the `measure` job failed after 7 seconds, before any step ran, with the two annotations "Branch "chore/harden-public-repo" is not allowed to deploy to nyc-open-data due to environment protection rules." and "The deployment was rejected or didn't satisfy other protection rules."; the `publish` job was skipped and nothing was published (`git fetch origin measurements && git log --oneline -1 origin/measurements` shows no new commit).
4. Merge the pull request.
5. Run once on `main` (`gh workflow run measure-source.yml`) and check it as in [Source measurements](source-measurements.md#check-the-first-run). This run already uses the environment secret, because it takes precedence over the repository secret.
6. Only then delete the repository secret: `gh secret delete NYC_OPEN_DATA_APP_TOKEN`.

What goes wrong in a different order:

- **The workflow runs before the environment exists** (for example a scheduled run right after the merge): GitHub creates the environment automatically, "without any protection rules or secrets". The job then still gets the token from the repository secret, but without the `main`-only restriction. Fix: configure the automatically created environment as in steps 1 and 2.
- **The repository secret is deleted before the environment secret exists:** `${{ secrets.NYC_OPEN_DATA_APP_TOKEN }}` is an empty string, the script exits with code 2, and nothing is measured.
