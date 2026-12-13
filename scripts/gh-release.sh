#!/bin/bash
# GitHub Release Script for ha-velotric
# Usage: ./gh-release.sh <version> ["release notes"]
# Example: ./gh-release.sh 0.2.11 "Fix cell voltage reporting"

set -e

VERSION="${1:-}"
NOTES="${2:-Release $VERSION}"

if [ -z "$VERSION" ]; then
    echo "Usage: $0 <version> [\"release notes\"]"
    echo "Example: $0 0.2.11 \"Fix cell voltage reporting\""
    exit 1
fi

# Ensure version starts with 'v'
if [[ "$VERSION" != v* ]]; then
    VERSION="v$VERSION"
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RELEASE_DIR="$PROJECT_DIR/releases"
ZIP_FILE="$RELEASE_DIR/ha-velotric.zip"
SHA_FILE="$RELEASE_DIR/ha-velotric.zip.sha256"

echo "=== Building release $VERSION ==="

cd "$PROJECT_DIR"

# Build the zip
echo "Building release zip..."
rm -f "$ZIP_FILE"
bash scripts/build-release.sh "$VERSION" 2>&1

# Verify the archive
echo "Verifying archive..."
python3 -B scripts/package.py --source . --verify-archive "$ZIP_FILE"

# Generate SHA256
echo "Generating SHA256..."
sha256sum "$ZIP_FILE" > "$SHA_FILE"
SHA256=$(cat "$SHA_FILE" | cut -d' ' -f1)

echo ""
echo "=== Release package ready ==="
echo "Version: $VERSION"
echo "Notes: $NOTES"
echo "Zip: $ZIP_FILE"
echo "SHA256: $SHA256"
echo ""

# Check if gh CLI is available
if ! command -v gh &> /dev/null; then
    echo "ERROR: gh CLI not found. Install it first:"
    echo "  https://cli.github.com/"
    exit 1
fi

# Check if authenticated
if ! gh auth status &> /dev/null; then
    echo "ERROR: Not authenticated with gh. Run:"
    echo "  gh auth login"
    exit 1
fi

# Push tags and main branch
echo "Pushing to GitHub..."
git push origin main
git push origin "$VERSION"

# Create release
echo "Creating GitHub release..."
gh release create "$VERSION" --title "$VERSION" --notes "$NOTES" -p

# Upload assets
echo "Uploading assets..."
gh release upload "$VERSION" "./releases/ha-velotric.zip" "./releases/ha-velotric.zip.sha256"

echo ""
echo "=== Release $VERSION published successfully! ==="
echo "View at: https://github.com/AutomateMyLifee/ha-velotric/releases/tag/$VERSION"