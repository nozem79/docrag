#!/usr/bin/env bash
# Push and release docrag in one go.
#
#   ./release.sh                      release the version in VERSION (tag + push)
#   ./release.sh 1.7.1                set version 1.7.1, commit, tag and push
#   ./release.sh --bundle FILE        first take the commits and tags from a git bundle,
#                                     then release the version in VERSION
#   ./release.sh --bundle FILE 1.7.1  both
#   -y / --yes                        do not ask for confirmation
#
# Run it inside the docrag repository, or from anywhere if it is in ~/github/docrag.
# GitHub Actions then builds the deb and rpm packages and creates the release.
# With the GitHub CLI (gh) installed and logged in, the script waits for the build
# and shows the result.
set -euo pipefail

BUNDLE=""
NEWVER=""
YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --bundle) BUNDLE="${2:?--bundle needs a file}"; shift 2 ;;
        -y|--yes) YES=1; shift ;;
        -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) echo "Unknown option: $1" >&2; exit 2 ;;
        *) NEWVER="$1"; shift ;;
    esac
done

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }
ask()  {
    [ "$YES" = 1 ] && return 0
    read -r -p "$1 [y/N] " a
    [ "$a" = y ] || [ "$a" = Y ] || [ "$a" = j ] || [ "$a" = J ] || fail "cancelled"
}

if [ -n "$NEWVER" ] && ! [[ "$NEWVER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    fail "version must look like 1.7.1 (got '$NEWVER')"
fi

# ---- find the repository ----
[ -n "$BUNDLE" ] && BUNDLE="$(realpath "$BUNDLE")"
if ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" && [ -f "$ROOT/src/docrag.py" ]; then
    cd "$ROOT"
elif [ -f "$HOME/github/docrag/src/docrag.py" ]; then
    cd "$HOME/github/docrag"
else
    fail "no docrag repository here or in ~/github/docrag"
fi
say "Repository: $(pwd)"

git remote get-url origin >/dev/null 2>&1 || fail "no remote 'origin'"
BRANCH="$(git symbolic-ref --short HEAD 2>/dev/null || true)"
[ "$BRANCH" = main ] || fail "you are on '$BRANCH'; switch to main first (git switch main)"
if [ -n "$(git status --porcelain)" ]; then
    git status --short
    fail "there are uncommitted changes; commit or stash them first"
fi

say "Fetching from GitHub..."
git fetch --quiet --tags origin
if git rev-parse --verify --quiet origin/main >/dev/null; then
    if [ -n "$(git rev-list main..origin/main)" ]; then
        fail "GitHub has commits you do not have yet; run 'git pull' first"
    fi
fi

# ---- take commits and tags from a bundle ----
if [ -n "$BUNDLE" ]; then
    [ -f "$BUNDLE" ] || fail "bundle not found: $BUNDLE"
    git bundle verify --quiet "$BUNDLE" 2>/dev/null || git bundle verify "$BUNDLE" || fail "bundle does not fit this repository"
    say "Taking commits and tags from $(basename "$BUNDLE")..."
    git fetch --quiet "$BUNDLE" "main:refs/remotes/bundle/main" "refs/tags/*:refs/tags/*"
    git merge --ff-only --quiet refs/remotes/bundle/main || fail "the bundle does not continue your main branch"
    git update-ref -d refs/remotes/bundle/main
fi

# ---- quick checks before changing anything ----
say "Checking..."
python3 -m py_compile src/docrag.py src/docrag_web.py src/docrag_i18n.py
python3 - <<'EOF'
import json, re, sys
cat = json.load(open("src/i18n/en.json"))
ph = lambda s: sorted(re.findall(r"\{(\w+)[^}]*\}", s))
bad = [k for k, v in cat.items() if ph(k) != ph(v)]
if bad:
    sys.exit("translation placeholders differ: %s" % bad[:5])
EOF
find src -name __pycache__ -prune -exec rm -rf {} +

# ---- version ----
version_py() { sed -n 's/^VERSION = "\(.*\)"/\1/p' src/docrag.py; }
if [ -n "$NEWVER" ]; then
    [[ "$NEWVER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "version must look like 1.7.1"
    git rev-parse --verify --quiet "refs/tags/v$NEWVER" >/dev/null && fail "tag v$NEWVER already exists"
    if [ "$(cat VERSION)" != "$NEWVER" ] || [ "$(version_py)" != "$NEWVER" ]; then
        echo "$NEWVER" > VERSION
        sed -i "s/^VERSION = \".*\"/VERSION = \"$NEWVER\"/" src/docrag.py
        git add VERSION src/docrag.py
        git commit --quiet -m "Release $NEWVER"
        say "Version set to $NEWVER"
    fi
fi
VER="$(cat VERSION)"
[ "$(version_py)" = "$VER" ] || fail "VERSION ($VER) and src/docrag.py ($(version_py)) differ"
TAG="v$VER"

if git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null 2>&1; then
    fail "$TAG is already on GitHub. Choose a new version: ./release.sh <version>"
fi

# ---- tag ----
if git rev-parse --verify --quiet "refs/tags/$TAG" >/dev/null; then
    [ "$(git rev-list -n1 "$TAG")" = "$(git rev-parse HEAD)" ] || \
        say "Note: $TAG already exists locally and points to an earlier commit; that commit is released."
else
    git tag -a "$TAG" -m "docrag $VER"
fi

# ---- summary and push ----
echo
say "About to push to $(git remote get-url origin):"
if git rev-parse --verify --quiet origin/main >/dev/null; then
    git --no-pager log --oneline origin/main..main | sed 's/^/  /'
else
    git --no-pager log --oneline -5 main | sed 's/^/  /'
fi
echo "  tag $TAG -> GitHub builds the packages and creates release $TAG"
OLD_TAGS="$(git tag -l 'v*' | while read -r t; do
    [ "$t" = "$TAG" ] && continue
    git ls-remote --exit-code --tags origin "refs/tags/$t" >/dev/null 2>&1 || echo "$t"
done)"
[ -n "$OLD_TAGS" ] && echo "  (not pushed, already included in $TAG: $(echo $OLD_TAGS))"
echo
ask "Push and release $TAG?"

git push --quiet origin main
git push --quiet origin "refs/tags/$TAG"
say "Pushed main and $TAG."

# ---- follow the build ----
URL="$(git remote get-url origin | sed -E 's#^git@github.com:#https://github.com/#; s#\.git$##')"
if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
    say "Waiting for GitHub Actions..."
    RUN=""
    for _ in $(seq 1 30); do
        RUN="$(gh run list --branch "$TAG" --limit 1 --json databaseId --jq '.[0].databaseId' 2>/dev/null || true)"
        [ -n "$RUN" ] && break
        sleep 4
    done
    if [ -n "$RUN" ]; then
        if gh run watch "$RUN" --exit-status; then
            say "Release ready: $URL/releases/tag/$TAG"
        else
            fail "the build failed; see $URL/actions/runs/$RUN"
        fi
    else
        echo "Build not found yet; follow it at $URL/actions"
    fi
else
    echo "Follow the build at:  $URL/actions"
    echo "The release appears at: $URL/releases/tag/$TAG"
    echo "(Install the GitHub CLI 'gh' and run 'gh auth login' to let this script wait for it.)"
fi
