#!/usr/bin/env bash
#
# Scan the working tree and every reachable Git revision for things that must
# never be published from this repository.
#
# Invoked by `just public-release-scan`, and as the first stage of `just check`.
#
# THE POINT OF SCANNING HISTORY: a banned literal that reaches a commit is not
# fixed by a later commit that removes it. Once this repository is public, the
# blob is fetchable forever and rewriting published history is not an option. So
# the gate has to fail before the commit, not after.
#
# THE TRAP THAT CATCHES AGENTS: absolute local paths. The home-directory prefix
# is rejected case-sensitively, and tooling instructions, pasted command lines
# and generated docs carry one by default. Derive paths from
# `git rev-parse --show-toplevel`, or use relative paths. Never hard-code one -
# in this file included, which is why it excludes itself from its own scan.
set -euo pipefail

if ! command -v rg >/dev/null 2>&1; then
  echo "public-release scan: ripgrep (rg) is required. Without it the working-tree" >&2
  echo "half of every check below silently matches nothing and the scan reports a" >&2
  echo "false pass, which is worse than no scan at all." >&2
  exit 1
fi

repo_root=$(git rev-parse --show-toplevel 2>/dev/null) || {
  status=$?
  echo "public-release scan: a Git working tree is required" >&2
  exit "$status"
}
cd "$repo_root" 2>/dev/null || {
  echo "public-release scan: could not enter the Git working tree" >&2
  exit 1
}

self="scripts/public-release-scan.sh"
failed=0

# Every working-tree search runs with these. Two of them are load-bearing.
#
# `--no-ignore` is here because ripgrep honours ignore files by default, which
# made this scan blind to whole classes of file. It is `--no-ignore` rather than
# the narrower `--no-ignore-vcs` because that one still honours `.ignore` and
# `.rgignore`, neither of which is a VCS ignore - so one `.ignore` file could
# blind this control while leaving `.gitignore` untouched. This repository's .gitignore
# carries a blanket `*.log` from the upstream Python template, so every committed
# log fixture was invisible to the working-tree half of the scan while being
# perfectly publishable - `git add -f` is all it takes, and the history half only
# notices once the commit already exists. An ignore rule is a convenience for the
# developer; it is not a statement that a file cannot be published, so it must not
# decide what gets inspected.
#
# The exclusions below then re-add what the ignore file was usefully doing: the
# build, dependency and state directories. Each is written `**/name/**` rather
# than `name/**`, because a glob containing a slash is anchored to the search
# root - so the unanchored form left every nested build directory scanned. Those are generated, enormous, and not
# publishable content. Anything ignored for any *other* reason is now scanned.
declare -a RG_ARGS=(
  --hidden
  --no-ignore
  --glob '!.git' # Git metadata is a file in linked worktrees.
  --glob '!**/dist/**'
  --glob '!**/build/**'
  --glob '!**/node_modules/**'
  --glob '!**/.venv/**'
  --glob '!**/.tools/**'
  --glob '!**/__pycache__/**'
  --glob '!**/.pytest_cache/**'
  --glob '!**/.mypy_cache/**'
  --glob '!**/.ruff_cache/**'
  --glob '!**/.terraform/**'
  --glob '!uv.lock'
  --glob '!package-lock.json'
  --glob "!${self}"
)

if ! history_list=$(git rev-list --all 2>/dev/null); then
  echo "public-release scan: could not enumerate reachable Git history" >&2
  exit 2
fi
history_revisions=()
revision_count=0
while IFS= read -r revision && [[ -n $revision ]]; do
  history_revisions+=("$revision")
  ((++revision_count))
done <<<"$history_list"

# Call in a plain assignment so an error also exits the parent under set -e.
# Search tools can echo input or patterns on stderr, so report only the status.
search_or_die() {
  local output status=0
  output=$("$@" 2>/dev/null) || status=$?
  if ((status > 1)); then
    echo "public-release scan: search command failed with status $status" >&2
    exit 2
  fi
  printf '%s' "$output"
}

# A filter, when supplied, receives the search hits after its own arguments.
scan_pattern() {
  local label=$1 pattern=$2 mode=$3
  shift 3
  local -a tree=(rg --no-config "${RG_ARGS[@]}" --color=never -n)
  local -a history=(git grep -I --no-color --no-column -n)
  local -a history_paths=(-- . ":(exclude)${self}")
  case $mode in
    fixed)
      tree+=(-F)
      history+=(-F)
      ;;
    regex|regex-ignorecase|regex-matches)
      tree+=(--glob '!LICENSE')
      history+=(-E)
      history_paths+=(':(exclude)LICENSE')
      if [[ $mode == regex-ignorecase ]]; then
        tree+=(-i)
        history+=(-i)
      elif [[ $mode == regex-matches ]]; then
        # The allowlist tests one match at a time, without its file or line prefix.
        tree+=(-o --no-filename --no-line-number)
        history+=(-o -h --no-line-number)
      fi
      ;;
    home-path)
      # The fingerprint filter needs case-sensitive, line-numbered hits.
      tree+=(--case-sensitive)
      history+=(-E)
      ;;
    *)
      echo "public-release scan: unknown scan mode $mode" >&2
      exit 2
      ;;
  esac

  local location hits separators
  for location in 'the working tree' 'reachable Git history'; do
    if [[ $location == 'the working tree' ]]; then
      hits=$(search_or_die "${tree[@]}" -- "$pattern" .)
    elif [[ -n $history_list ]]; then
      hits=$(search_or_die "${history[@]}" -- "$pattern" "${history_revisions[@]}" "${history_paths[@]}")
    else
      continue
    fi
    if [[ -n $hits && $# -gt 0 ]]; then
      hits=$("$@" "$hits")
    fi
    if [[ -n $hits ]]; then
      separators=${hits//[!$'\n']/}
      printf 'public-release scan: found %s in %s (matches: %d)\n' \
        "$label" "$location" "$((${#separators} + 1))" >&2
      failed=1
    fi
  done
}

# --- Credential material -----------------------------------------------------
#
# Token prefixes are matched with a LENGTH BOUND rather than as a bare prefix,
# because this repository documents its credentials and therefore contains
# placeholders on purpose: `glc_fake` in tests, `glc_eyJ...` in a README.
# A length bound distinguishes a real secret from a placeholder without an
# allowlist that has to be maintained every time the docs change.
#
# The prefixes are written split so this control does not itself put a
# greppable token prefix into a public repository.

scan_pattern "a Grafana Cloud access policy token" "gl""c_[A-Za-z0-9+/=_-]{32,}" regex
scan_pattern "a Grafana service account token" "gl""sa_[A-Za-z0-9+/=_-]{32,}" regex
scan_pattern "a GitHub token" "(gh""p|gh""o|gh""u|gh""s|gh""r)_[A-Za-z0-9]{30,}|github""_pat_[A-Za-z0-9_]{20,}" regex
scan_pattern "an AWS access key id" "(AKIA|ASIA)[A-Z0-9]{16}" regex
scan_pattern "an AWS secret access key assignment" \
  "aws_secret_access_key[[:space:]]*[=:][[:space:]]*[\"']?[A-Za-z0-9/+=]{40}" regex
scan_pattern "a Slack token" "xox[abprs]-[A-Za-z0-9-]{10,}" regex
scan_pattern "a JWT" "eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\." regex
key_header="-----""BEGIN"
scan_pattern "private key material" "$key_header PRIVATE KEY-----" fixed
scan_pattern "RSA private key material" "$key_header RSA PRIVATE KEY-----" fixed
scan_pattern "OpenSSH private key material" "$key_header OPENSSH PRIVATE KEY-----" fixed
scan_pattern "an encrypted private key" "$key_header ENCRYPTED PRIVATE KEY-----" fixed

# --- Environment identity ----------------------------------------------------
#
# None of these are secret on their own. They are rejected because together they
# map out a private estate, and because a reference example that names one is
# telling every reader to copy it.

# Environment identity comes from an ERE passed IN BY ENVIRONMENT, never from
# this file. The pattern set names specific customers, accounts, stacks and
# tenant ids, so committing it to a public repository would disclose exactly
# what it protects. Split string literals are not a substitute: they defeat
# grep, not a reader.
#
# Accepted, in order of precedence:
#   --patterns-file <path>                      a file holding the ERE
#   GCRE_IDENTIFIER_PATTERN                     this repository's override
#   CUSTOMER_IDENTIFIER_PATTERN                 the shared set, and what CI provides
#   GCINSIGHT_CUSTOMER_IDENTIFIER_PATTERN       the existing local export
#
# Absent all four this exits 2 rather than passing, because a scan that silently
# skips its identity half is worse than no scan. Extend the pattern set when a
# new engagement starts: a missing identifier means the gate quietly passes.
identity_pattern=""
patterns_file=""
allow_missing="${GCRE_SCAN_ALLOW_MISSING_PATTERNS:-0}"

while (($# > 0)); do
  case $1 in
    --patterns-file)
      patterns_file=${2:?--patterns-file needs a path}
      shift 2
      ;;
    --allow-missing-patterns)
      allow_missing=1
      shift
      ;;
    *)
      echo "public-release scan: unknown argument" >&2
      exit 2
      ;;
  esac
done

if [[ -n $patterns_file ]]; then
  if ! identity_pattern=$(tr -d '\n' 2>/dev/null <"$patterns_file"); then
    echo "public-release scan: --patterns-file is not readable" >&2
    exit 2
  fi
else
  identity_pattern="${GCRE_IDENTIFIER_PATTERN:-${CUSTOMER_IDENTIFIER_PATTERN:-${GCINSIGHT_CUSTOMER_IDENTIFIER_PATTERN:-}}}"
fi

if [[ -z $identity_pattern ]]; then
  if [[ $allow_missing == 1 ]]; then
    echo "public-release scan: WARNING - no identity pattern set, so the identity half" >&2
    echo "of this scan did not run. Only the credential and structural checks did." >&2
    echo "This is only acceptable where secrets are genuinely unavailable, such as a" >&2
    echo "pull request from a fork. It is never acceptable before a visibility change." >&2
  else
    echo "public-release scan: no identity pattern available." >&2
    echo >&2
    echo "Set one of GCRE_IDENTIFIER_PATTERN, CUSTOMER_IDENTIFIER_PATTERN or" >&2
    echo "GCINSIGHT_CUSTOMER_IDENTIFIER_PATTERN, or pass --patterns-file <path>." >&2
    echo >&2
    echo "Exiting 2 rather than passing: a scan that skips its identity half while" >&2
    echo "reporting success is worse than no scan at all." >&2
    exit 2
  fi
else
  scan_pattern "source-environment identity" "$identity_pattern" regex-ignorecase
fi

scan_pattern "a private IPv4 endpoint" \
  "https?://(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)" regex

filter_home_path_hits() {
  local aem='examples/adobe-aem/fixtures/author_aemerror.log'
  local legacy='backlog/docs/doc-0001 - Agent-fan-out-protocol-canonical.md'
  local aem_line="^(\./|[0-9a-f]+:)(${aem//./\\.}):[0-9]+:"
  local legacy_line="^([0-9a-f]+:)(${legacy//./\\.}):[0-9]+:"
  local hit fingerprint
  while IFS= read -r hit; do
    if [[ $hit =~ $aem_line || $hit =~ $legacy_line ]]; then
      # Fingerprint the complete line, without its search prefix or newline.
      if ! fingerprint=$(printf '%s' "${hit:${#BASH_REMATCH[0]}}" | git hash-object --stdin 2>/dev/null); then
        echo "public-release scan: could not fingerprint a home path match" >&2
        return 2
      fi
      case "${BASH_REMATCH[2]}:$fingerprint" in
        # The URL and two repository paths in the AEM fixture, not local paths.
        "$aem:eb6033189d205cf138112373d62fb7fbb1e1bf8a" | \
          "$aem:549b135bd831b5b63c2408e8cc714ed08d6d56ed" | \
          "$aem:ced6b89cc8fd0b9b9e8cedcb03677d6a54514e83") continue ;;
        # One line in the retired backlog document, in history only.
        "$legacy:7f5f115416bad863405147e7d20956d561d45a8d") continue ;;
      esac
    fi
    printf '%s\n' "$hit"
  done <<<"$1"
}

scan_pattern "an absolute home path" '/(Users|home)/' home-path filter_home_path_hits

# Each input record is a candidate match, not the source line containing it.
filter_allowed_matches() {
  search_or_die rg -v --no-config -- "$1" <<<"$2"
}

# 123456789012 is the account id AWS itself uses in documentation, and every
# example here uses it, so it is the one allowed form.
scan_pattern "a real AWS account id in an ARN" \
  "arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:[0-9]{12}:" regex-matches \
  filter_allowed_matches ':123456789012:$'

# 123456 is the placeholder tenant id used throughout the examples.
scan_pattern "a real Grafana Cloud tenant id" \
  "GRAFANA_CLOUD_LOKI_TENANT_ID[[:space:]]*[=:][[:space:]]*[\"']?[0-9]{5,}" regex-matches \
  filter_allowed_matches '[^0-9]123456$'

# --- Forbidden filenames -----------------------------------------------------
#
# Checked in the tree and in history. A file that was committed once and deleted
# is still fetchable from a public repository.

forbidden_names=(
  terraform.tfvars
  terraform.tfvars.json
  .env
  .envrc
  parameters.json
  credentials
  id_rsa
  id_ed25519
  kubeconfig
  .netrc
  .npmrc
  .pypirc
)

# Consume the entire NUL-delimited list: a quiet search could close the pipe
# early and interrupt Git. Inspect both statuses so Git's failure (even 1) is
# never confused with ripgrep's ordinary no-match status.
scan_names() {
  local label=$1 pattern=$2
  shift 2
  local -a statuses
  if "$@" 2>/dev/null | rg --null-data --no-config -- "$pattern" >/dev/null 2>&1; then
    echo "public-release scan: found $label" >&2
    failed=1
  else
    statuses=("${PIPESTATUS[@]}")
    if ((statuses[0] != 0 || statuses[1] != 1)); then
      printf 'public-release scan: could not check for %s (git: %d, rg: %d)\n' \
        "$label" "${statuses[0]}" "${statuses[1]}" >&2
      exit 2
    fi
  fi
}

name_pattern=$(IFS='|'; printf '%s' "${forbidden_names[*]}")
name_pattern="(^|/)(${name_pattern//./\\.})$"
scan_names 'a forbidden file name in the working tree' "$name_pattern" \
  git ls-files -z --cached --others --exclude-standard
scan_names 'a forbidden file name in reachable Git history' "$name_pattern" \
  git log --all --format= --name-only -z --diff-filter=A

# --- Binaries, archives and key containers -----------------------------------
#
# Not a security rule on its own, but an opaque blob is exactly where a
# credential hides from every scan above.

archive_pattern='(?i)\.(7z|bin|db|dmg|exe|gz|jks|key|kubeconfig|p12|pem|pfx|pkg|sqlite|tar|tgz|zip)$'
scan_names 'an archive, binary or key container in the working tree' "$archive_pattern" \
  git ls-files -z --cached --others --exclude-standard
scan_names 'an archive, binary or key container in reachable Git history' "$archive_pattern" \
  git log --all --format= --name-only -z

if ((failed != 0)); then
  echo >&2
  echo "public-release scan FAILED. Nothing above is fixed by a later commit: once this" >&2
  echo "repository is public, every reachable blob stays fetchable. Fix it before the" >&2
  echo "commit, or rewrite history while the repository is still private." >&2
  exit 1
fi

echo "Public-release scan passed: $revision_count revisions, working tree clean."
