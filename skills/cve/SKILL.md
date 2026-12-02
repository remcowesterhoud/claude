---
name: cve
description: Use when invoked as /cve <CVE-ID> [<component> <version>...] — per-component exploitability, CVE registry form, fix PRs and next patch release date. Only for explicit /cve invocations.
---

# CVE Assessment per Version

Assess one CVE against specific component versions: is it exploitable on each, is a fix merged, and which patch release ships it when.

This skill is self-learning: it keeps run history, lessons and example reports in `~/.claude/skills/cve/state/` (git-ignored); the protocol is in `learning.md` next to this file.

## Step 0 — Load Learning State

Read `~/.claude/skills/cve/learning.md` (the protocol) and the state files in `~/.claude/skills/cve/state/` (`runs.json`, `lessons.md`, `examples/`). Bootstrap any missing file as described in `learning.md`. The state dir is git-ignored because it holds CVE verdicts on unpatched versions.

Hold `lessons` and `examples` in mind silently; do not print them. Initialize the correction ledger: `corrections = []`, `clarifications = 0`, `followups = []`. A lesson that conflicts with this file loses; report the conflict in Step 8.

## Input

`/cve <CVE-ID> <component> <version> [<version>...][, <component> <version>...]` — e.g. `/cve CVE-2026-118259 zeebe 8.8.48 8.7.46, identity 8.6.36`. Component names are case-insensitive; separate with commas or whitespace; `zeebe+tasklist+operate 8.8.48` expands to three units. Each `<version>` is a minor (`8.8`) or a patch (`8.8.3`).

Components are shipped artifacts (the image or jar a scanner reports), not source modules: Camunda, Zeebe, Operate, Tasklist, Identity, Optimize. Each component + version is one **unit**; units are analysed separately (Camunda 8.8 and Zeebe 8.8 have separate verdicts).

- **Version validation, per unit**: first resolve it. A patch `X.Y.Z` must exist as a tag in the unit's repo (with the component's tag pattern, `gh api repos/<repo>/git/ref/tags/<tag>`); a bare minor `X.Y` must exist as the fix-ref branch (`gh api repos/<repo>/branches/<fix ref>`). A token that is not `X.Y` / `X.Y.Z` does not resolve. If it does not resolve and looks like a typo of an existing version (e.g. `8.848` → `8.8.48` / `8.4.8`), ask one confirming `AskUserQuestion` whose options are up to 3 nearest existing tags for that component plus `Skip` (`Skip` = row `Unknown version`); never guess. Otherwise row `Unknown version`. Only after it resolves, apply the `No standalone artifact` rule.
- **Bare version without a component**: one `AskUserQuestion` asking for both component and version (options as `<Component> <version>` pairs). Each such confirmation increments `clarifications`; the CVE-ID-only version questions below do not.
- **Only the CVE ID**: ask which versions are affected, in two `AskUserQuestion` calls (Camunda, Zeebe, Operate, Tasklist; then Identity, Optimize). One `multiSelect` question per component, header = component name, question `Which <component> versions are affected?`. Options: the latest patch tag of each of the 3 newest released minors that ship that artifact, plus `Not affected`; "Other" takes free-text versions, which go through the same validation as args. If a question has `Not affected` ticked together with versions, ask one confirming question (counts as a clarification). Never offer Zeebe, Operate or Tasklist for a minor without a standalone image (see the table). Latest patch per minor: `gh api 'repos/<repo>/git/matching-refs/tags/X.Y.' --paginate -q '.[].ref'`, filter with the component's tag pattern, `sort -V | tail -1`; a component with no tags for a minor falls back to offering the bare minor.
- **Zeebe, Operate or Tasklist on ≥ 8.9** passed as args (once resolved): row `No standalone artifact` in Per version.
- Units with row `Unknown version` or `No standalone artifact` are not analysed and do not form or join a fix line.

The user has stated that the vulnerable release exists in every version they pass in. Do not verify version ranges; assess only whether it is exploitable.

## Component resolution

| Component | Repo | Analysis ref | Fix ref / PR base | Next patch source |
|---|---|---|---|---|
| Camunda, Zeebe, Operate, Tasklist, Optimize ≥ 8.8 | `camunda/camunda` | tag `X.Y.Z` (bare minor: `origin/stable/X.Y`) | `stable/X.Y` | root `pom.xml` SNAPSHOT |
| Optimize < 8.8 | `camunda/camunda` | tag `X.Y.Z-optimize` (plain `X.Y.Z` may exist and is the wrong code) | `stable/optimize-X.Y` | `optimize/pom.xml` on that branch |
| Identity | `camunda/identity` (never the monorepo, even if the tag number also exists there) | tag `X.Y.Z` (bare minor: `origin/vX.Y`) | `vX.Y` | latest `X.Y.*` tag + 1 (its pom keeps `<revision>X.Y.0-SNAPSHOT</revision>`, never bumped) |

- Optimize ≥ 8.8 uses the plain `X.Y.Z` tags; ignore `X.Y.Z-optimize` tags (they exist for 8.8.0–8.8.8 and alphas) when resolving or offering ≥ 8.8 Optimize versions. Alpha/rc tags are never offered (filter `X\.Y\.[0-9]+$`).
- Unit scope = everything that artifact's image ships, per its Dockerfile. E.g. the 8.8 Zeebe image (`Dockerfile`) ships `dist`, which bundles the Operate and Tasklist webapps; those are in scope for the Zeebe 8.8 unit.
- Standalone images: Zeebe (`Dockerfile`), Operate and Tasklist exist up to 8.8 only; 8.9+ ships only `camunda.Dockerfile` and `optimize.Dockerfile`.
- Units sharing repo and fix ref form a **fix line** (`8.8`, `Optimize 8.7`, `Identity 8.10`). Fix PRs, next patch and shipped-in are computed per fix line; release date and support per minor.

## Step 1 — CVE facts

**REQUIRED SUB-SKILL:** Use `eng-kit:cve-assessor` for its data sources (OSV.dev, GHSA, NVD) and its exploit-precondition reasoning. Use it only to learn: affected library or component, vulnerable class/feature, CVSS vector, attack preconditions, and upstream fixed version. Skip its dependency/version scan and its report template; this skill's output replaces it.

## Step 2 — Exploitable per unit

Verdicts are per unit (component + version) because architecture, config defaults and exposed endpoints differ between minors and between artifacts. Analyse each unit at its analysis ref in its repo (see Component resolution), scoped to the unit scope (see Component resolution: what that artifact's image ships), not the whole distribution.

`gh search code` only indexes the default branch, so it says nothing about `stable/*`. Read the code at each unit's ref, cheapest route first. Never `git grep` a blobless clone: it fetches every blob under the pathspec and hangs.

1. **Manifests and single files** (poms, `application.properties`, one class): `gh api -H 'Accept: application/vnd.github.raw' 'repos/<repo>/contents/<path>?ref=<branch-or-tag>'`.
2. **Locating files**: save `gh api 'repos/<repo>/git/trees/<ref>?recursive=1'` to a file in the scratchpad, confirm `.truncated` is `false` (otherwise paths are missing), then `jq -r '.tree[].path'` and grep it; fetch the hits with step 1.
3. **Content grep across sources**: if the current directory is a clone of `<repo>` (`git remote -v`), `git fetch origin <fix ref>` and `git grep -n -E '<pattern>' origin/<fix ref> -- <paths>`. Otherwise `git clone --depth 1 --single-branch --branch <fix ref or tag> --no-tags https://github.com/<repo>.git <scratchpad>/<repo-name>-X.Y` per unit, and run `git config gc.auto 0` inside the clone. These API routes usually make a clone unnecessary. No builds.

For each unit, decide from the code at its ref:

- Is the library or feature present and used in a way that reaches the vulnerable path? A library that is only version-pinned in the BOM does not count until a shipped component (the `dist` module, a component pom) consumes it and feeds it attacker-reachable input.
- Does the CVE's precondition hold: endpoint exposed to untrusted callers, config enabled by default or commonly, auth required, gateway in front, input actually attacker-controlled?
- **JDK or OS-package CVEs** have no library to grep: read the base images at the ref (`Dockerfile`, `camunda.Dockerfile`, per-component Dockerfiles, `apk add` lines) and compare the shipped JDK/package version with the CVE's affected versions. Add this reading to the verdict, and note which inbound or outbound paths (TLS, XML parsing, …) reach the vulnerable component.
- Artifacts in scope per unit: Zeebe (broker/gateway), Operate, Tasklist, Identity, Optimize, and the `camunda` image (all of the above bundled, ≥ 8.8), plus distributions (Helm, C8Run, Docker image OS layer).

Every verdict names the concrete precondition that makes it exploitable or not, e.g. "REST `/v2/…` accepts multipart upload unauthenticated" or "JDBC pool only used with `JdbcJobStore`, which Camunda never configures". "Library present" alone is not a verdict.

## Step 3 — Fix PRs

Per fix line, with that line's `<repo>`:

```bash
gh pr list -R <repo> --state all --search "<CVE-ID>" --json number,title,baseRefName,state,mergedAt,url,mergeCommit
gh pr list -R <repo> --state all --limit 50 --search "<library> in:title" --json number,title,baseRefName,state,mergedAt,url,mergeCommit
```

Run both, using the library's short name (e.g. `opentelemetry`; for a JDK CVE, `temurin` or `jdk` with `--base <fix ref>` to cut Renovate noise from other branches): Renovate and backport PRs often omit the CVE ID. Keep only PRs that bump to the CVE's fixed version or patch the affected code path; earlier bumps of the same library, or PRs for a different CVE, are not fixes. A PR on the same fix ref that bumps to the fixed version but in an artifact the unit does not ship is likewise not a fix. Put those in the *Fix PR(s)* cell as `None (related, not a fix: #<n>)` so a reader does not mistake them for one. Map each to a fix line by `baseRefName` (the fix ref: `stable/X.Y`, `stable/optimize-X.Y` or `vX.Y`); a PR into `main` maps to no released version. Record each PR as `#<n> (merged|open|closed)`.

## Step 4 — Next patch version

Per fix line, per the Component resolution table. Monorepo lines (the fix ref's root `pom.xml` carries the next unreleased patch; Optimize < 8.8 reads `optimize/pom.xml` instead):

```bash
gh api -H 'Accept: application/vnd.github.raw' 'repos/camunda/camunda/contents/pom.xml?ref=stable/X.Y' | grep -m1 -E '<version>[0-9]+\.[0-9]+\.[0-9]+-SNAPSHOT</version>'
gh api 'repos/camunda/camunda/git/matching-refs/tags/X.Y.' --paginate -q '.[].ref' | grep -E '/X\.Y\.[0-9]+$' | sort -V | tail -1
```

Next patch = the SNAPSHOT version without the suffix; if a tag with that exact number already exists, use tag + 1. For Optimize < 8.8 the branch is `stable/optimize-X.Y`, the pom is `optimize/pom.xml`, and the tag pattern is `X.Y.Z-optimize` (`/X\.Y\.[0-9]+-optimize$`).

**Identity** has no usable SNAPSHOT: next patch = latest `X.Y.*` tag in `camunda/identity` + 1.

```bash
gh api 'repos/camunda/identity/git/matching-refs/tags/X.Y.' --paginate -q '.[].ref' | grep -E '/X\.Y\.[0-9]+$' | sort -V | tail -1
```

If a fix PR is merged, find the patch that already shipped it, using the unit's tag pattern: `git tag --contains <mergeCommit> | grep -E '^X\.Y\.[0-9]+$' | sort -V | head -1` (`-optimize$` for Optimize < 8.8; needs a clone; with the API only, `gh api repos/<repo>/compare/<tag>...<mergeCommit> -q .status` returns `behind` or `identical` when the tag contains it). An empty result means the fix has not shipped yet.

## Step 5 — Release date (fetch live, never hardcode)

Release train and support are per minor; apply them to each fix line's minor.

```bash
gh api 'repos/camunda/company-handbook/contents/departments/products/product-management/product-operations/products-processes/release-management-process/c8-release-train/index.md' -q .content | base64 -d
```

Read only the `### Upcoming releases` table. Patch releases ship on every row's **Official Release** date (second Tuesday of the month), alongside the alpha/minor.

- **Next release row**: the first row whose Official Release date is on or after today.
- **Cut-off**: the patch Monorepo train starts on that row's **C8 Release Train Start** date. A fix merged on or before that date is in the next patch; merged after it, it lands in the following month's patch (take the next row). Treat this as an estimate and say so.
- **Table footnotes**: ignore the `*` markers; they only explain early feature freezes.
- **Support** (decide per version):
  1. The three newest *released* minors (excluding the in-development alpha line) are in standard support and get the monthly patch.
  2. An older minor is in extended support only if it appears in the ESUP case registry (`departments/products/engineering/processes-technical-processes-and-standards/standard-and-extended-support-periods/esup-case-registry/index.md`, same repo and `gh api` form). Show the patch number with `ESUP until <date>` in the Next patch cell, using the latest `Until` date among that version's rows, and note that the scope is per customer. ESUP versions are not on the release train: they have no scheduled patch releases, so the Release date cell is `Ad-hoc (not scheduled)` and the cut-off logic does not apply.
  3. Otherwise the version is `EOL`: put `EOL` in the Next patch and Release date columns and do not invent a patch.

## Step 6 — Output

Give exactly these three sections, in this order. No other sections; the Step 7 question and the Step 8 summary follow the report.

```text
**CVE Registry form**

Additional Description
<what the vulnerability is and what an attacker needs; customer-facing>

Affected: Yes|No
<reasoning: what was assessed, where, and the concrete precondition that makes it (not) exploitable>

Impact
<Minimal|Low|Medium|High|Critical> — <what an attacker could do>

Likelihood
<Minimal|Low|Medium|High|Critical> — <how likely exploitation is>

**Per version**
| Component | Version | Exploitable |
|---|---|---|
Different reason — <Component> <version>: <one line>

**Fix targets**
| Minor | Fix PR(s) | Next patch | Release date | Fix in next patch? |
|---|---|---|---|---|
```

(The fenced block shows the layout only; print the real report outside code fences.)

**CVE Registry form** — the user copies it into the CVE registry, so print it as plain text outside code fences: bold label per field, text on its own line.

- `Affected` is `Yes` if any unit is exploitable, otherwise `No`; exploitable, not just present by version.
- The text may be shared with customers: complete, deterministic wording ("I assessed <code/config> at <ref>, searching for <X>"), never "I believe" (CVE Playbook).
- Impact and Likelihood always carry a rating and text. When `Affected: No`, the text starts `If affected:` and describes the hypothetical, derived from the CVSS vector and preconditions from Step 1; never leave them empty or marked not applicable. Rate with `eng-kit:cve-assessor`'s impact/likelihood rubric, also for the hypothetical case.

**Per version** — one row per unit; *Exploitable* is `Yes` / `No`, or `No standalone artifact` / `Unknown version` for units skipped in Input. The shared reason lives in the form's Affected reasoning; add a `Different reason — <Component> <version>: <one line>` only for units whose concrete precondition differs from it.

**Fix targets** — one row per fix line (`8.8`, `Optimize 8.7`, `Identity 8.10`):

- *Fix PR(s)*: linked PRs as `#<n> (merged|open|closed)`, `None`, or `None (related, not a fix: #<n>)`.
- *Fix in next patch?*: `Already in X.Y.Z` / `Yes` / `No — merged after cut-off` / `No fix`. For ESUP versions with a merged, unreleased fix: `Yes, in next ad-hoc patch`. For `EOL` versions: `No fix`.
- *Release date*: the Official Release date; for an `Already in X.Y.Z` row, the next patch's Official Release date, without `(estimate)`. Otherwise suffixed `(estimate)` when it comes from the table cut-off logic; `Ad-hoc (not scheduled)` for ESUP versions; `EOL` for EOL versions.

Note any check that could not be completed (API failure, ref not fetchable) under the last table in one line.

## Step 7 — Review

Right after the report, ask one single-select `AskUserQuestion`: `Looks right` / `Something's wrong` / `Missing something` ("Other" for free text). Any other answer: add one ledger entry per distinct point (kinds in `learning.md`), fix the report in chat, and ask again until `Looks right` or the user stops.

Any later user message in this session that corrects or questions the report is logged the same way; if Step 8 already ran, append to the last `runs.json` entry (see `learning.md`, "Correction ledger"). Requests for follow-up work (fix PRs, Slack post, PR monitoring) go in `followups`; they are not corrections.

## Step 8 — Evaluate the Run and Learn

Runs after Step 7 ends (or the user aborts). Follow "End-of-run evaluation" in `learning.md` (8a–8e): build the run entry, evaluate it against the examples and lessons, update the examples, `lessons.md` and `runs.json` in `~/.claude/skills/cve/state/`, propose a `SKILL.md` edit only when the same correction `kind` + topic or the same `followups` action repeats across runs (apply only with the user's approval), then print a summary of at most 5 lines.

## Quick reference

| Need | Source |
|---|---|
| CVE data | `eng-kit:cve-assessor` sources |
| Code per unit | `git grep`/`git show` on the unit's analysis ref in its repo (see Component resolution) |
| Fix PRs | `gh pr list -R <repo> --search` |
| Next patch | root `pom.xml` SNAPSHOT on `stable/X.Y`; Optimize < 8.8: `optimize/pom.xml` on `stable/optimize-X.Y`; Identity: latest `X.Y.*` tag in `camunda/identity` + 1 |
| Dates, cut-off | company-handbook `c8-release-train/index.md` |
| Support status | three newest released minors; else ESUP case registry |
