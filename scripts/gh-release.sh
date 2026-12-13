#!/bin/bash
# GitHub Release Script for ha-velotric
# Usage: ./gh-release.sh <version>
# Example: ./gh-release.sh 0.2.11

set -e

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
    echo "Usage: $0 <version>"
    echo "Example: $0 0.2.11"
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
cat "$SHA_FILE"

echo ""
echo "=== Release package ready ==="
echo "Version: $VERSION"
echo "Zip: $ZIP_FILE"
echo "SHA256: $(cat $SHA_FILE | cut -d' ' -f1)"
echo ""
echo "To publish to GitHub:"
echo "  git push origin main"
echo "  git push origin $VERSION"
echo "  gh release create $VERSION --title \"$VERSION\" --notes \"Release $VERSION\" -p"
echo "  gh release upload $VERSION \"$ZIP_FILE\" \"$SHA_FILE\""
echo ""
echo "Or run: gh release create $VERSION --title \"$VERSION\" --notes \"Release $VERSION\" -p && gh release upload $VERSION \"$ZIP_FILE\" \"$SHA_FILE\""