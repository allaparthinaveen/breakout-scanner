#!/usr/bin/env bash
set -euo pipefail

BASE_TAG="${OPTIONS_ISOLATION_BASE_TAG:-main-pre-options}"

if ! git rev-parse --verify --quiet "refs/tags/${BASE_TAG}" >/dev/null; then
  echo "FAIL: git tag '${BASE_TAG}' does not exist." >&2
  exit 1
fi

CURRENT_BRANCH="$(git branch --show-current)"
if [[ "${CURRENT_BRANCH}" == "main" ]]; then
  echo "FAIL: current branch is 'main'. Never work or commit on main." >&2
  exit 1
fi

REPO_ROOT="$(git rev-parse --show-toplevel)"
DATA_DIR_REL=""
if [[ -n "${OPTIONS_DATA_DIR:-}" ]]; then
  raw_dir="${OPTIONS_DATA_DIR%/}"
  if [[ "${raw_dir}" == "${REPO_ROOT}"/* ]]; then
    DATA_DIR_REL="${raw_dir#${REPO_ROOT}/}"
  elif [[ "${raw_dir}" != /* ]]; then
    DATA_DIR_REL="${raw_dir#./}"
  fi
fi

is_runtime_data_path() {
  local p="$1"
  if [[ "${p}" == "options/var" || "${p}" == options/var/* ]]; then
    return 0
  fi
  if [[ -n "${DATA_DIR_REL}" && ( "${p}" == "${DATA_DIR_REL}" || "${p}" == "${DATA_DIR_REL}/"* ) ]]; then
    return 0
  fi
  return 1
}

VIOLATIONS=""
add_violation() {
  local msg="$1"
  if [[ -z "${VIOLATIONS}" ]]; then
    VIOLATIONS="${msg}"
  else
    VIOLATIONS="${VIOLATIONS}"$'\n'"${msg}"
  fi
}

# 1. Committed, staged, and unstaged tracked changes (--no-renames exposes rename sources)
while IFS= read -r path; do
  [[ -z "${path}" ]] && continue
  if [[ "${path}" != options/* ]]; then
    add_violation "outside options/ (tracked): ${path}"
  fi
done < <(
  {
    git diff --no-renames --name-only "${BASE_TAG}..HEAD"
    git diff --cached --no-renames --name-only
    git diff --no-renames --name-only
  } | sort -u
)

# 2. Untracked files (excluding runtime data under OPTIONS_DATA_DIR / options/var)
while IFS= read -r path; do
  [[ -z "${path}" ]] && continue
  if is_runtime_data_path "${path}"; then
    continue
  fi
  if [[ "${path}" != options/* ]]; then
    add_violation "outside options/ (untracked): ${path}"
  fi
  if [[ -L "${REPO_ROOT}/${path}" ]]; then
    add_violation "symlink (untracked): ${path}"
  fi
done < <(git ls-files --others --exclude-standard)

# 3. Symlinks introduced in committed, staged, or unstaged diffs (git mode 120000)
while IFS= read -r raw_line; do
  [[ -z "${raw_line}" ]] && continue
  # Format: :<oldmode> <newmode> <oldhash> <newhash> <status>\t<path>
  meta="${raw_line%%$'\t'*}"
  path="${raw_line#*$'\t'}"
  if [[ "${meta}" == *" 120000 "* ]]; then
    add_violation "symlink (git diff): ${path}"
  fi
done < <(
  {
    git diff --no-renames --raw "${BASE_TAG}..HEAD"
    git diff --cached --no-renames --raw
    git diff --no-renames --raw
  } | sort -u
)

# 4. Any symlink anywhere under options/ (excluding runtime data options/var)
if [[ -d "${REPO_ROOT}/options" ]]; then
  while IFS= read -r sym; do
    [[ -z "${sym}" ]] && continue
    rel="${sym#${REPO_ROOT}/}"
    if is_runtime_data_path "${rel}"; then
      continue
    fi
    add_violation "symlink under options/: ${rel}"
  done < <(find "${REPO_ROOT}/options" -path "${REPO_ROOT}/options/var" -prune -o -type l -print)
fi

if [[ -n "${VIOLATIONS}" ]]; then
  echo "FAIL: isolation check failed:" >&2
  printf '%s\n' "${VIOLATIONS}" | sort -u | sed 's/^/  - /' >&2
  exit 1
fi

echo "OK: isolation check passed (branch=${CURRENT_BRANCH}, base=${BASE_TAG})."
