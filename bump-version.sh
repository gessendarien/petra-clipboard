#!/bin/bash
# Script to easily update the central version of Petra Clipboard
set -e

if [ -z "$1" ]; then
    echo "Usage: ./bump-version.sh <new_version>"
    echo "Example: ./bump-version.sh 0.1.5"
    exit 1
fi

NEW_VERSION="$1"

if ! [[ "$NEW_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Error: Version must use X.Y.Z format without a leading 'v' (e.g. 0.1.5)." >&2
    exit 1
fi

# Update the global-version.txt
echo "$NEW_VERSION" > global-version.txt
echo "Updated global-version.txt to $NEW_VERSION"

# Update main.py
sed -i -E "s/print\(\"Petra Clipboard v[^\"]+\"\)/print(\"Petra Clipboard v$NEW_VERSION\")/" src/main.py
echo "Updated src/main.py"

# Update README.md
sed -i -E "s/Version-Beta%20[^-]+-orange/Version-Beta%20$NEW_VERSION-orange/" README.md
echo "Updated README.md"

# Update index.html
sed -i -E "s/<span id=\"app-version\">[^<]+<\/span>/<span id=\"app-version\">$NEW_VERSION<\/span>/" index.html
echo "Updated index.html"

# Update download links in index.html
sed -i -E "s|releases/download/[0-9]+\.[0-9]+\.[0-9]+/Petra-[0-9]+\.[0-9]+\.[0-9]+-all\.deb|releases/download/$NEW_VERSION/Petra-$NEW_VERSION-all.deb|g" index.html
sed -i -E "s|releases/download/[0-9]+\.[0-9]+\.[0-9]+/Petra-[0-9]+\.[0-9]+\.[0-9]+-x86_64\.AppImage|releases/download/$NEW_VERSION/Petra-$NEW_VERSION-x86_64.AppImage|g" index.html
echo "Updated download links in index.html"

# Update Flatpak MetaInfo (prepend new release, preserving release history)
python3 - "$NEW_VERSION" "io.github.gessendarien.petra-clipboard.metainfo.xml" <<'PY'
import re
import sys
from datetime import date
from pathlib import Path

version, path_str = sys.argv[1], sys.argv[2]
today = date.today().isoformat()
path = Path(path_str)
text = path.read_text(encoding="utf-8")

existing_re = re.compile(
    rf'(<release\s+version="{re.escape(version)}"\s+date=")[^"]+(")'
)
if existing_re.search(text):
    updated = existing_re.sub(rf"\g<1>{today}\g<2>", text, count=1)
    path.write_text(updated, encoding="utf-8")
    print(f"Updated existing release {version} date to {today} in {path_str}")
else:
    entry = (
        f'    <release version="{version}" date="{today}">\n'
        f'      <description>\n'
        f'        <p>Bug fixes and general improvements.</p>\n'
        f'        <p xml:lang="es">Corrección de errores y mejoras generales.</p>\n'
        f'      </description>\n'
        f'    </release>\n'
    )
    if "<releases>\n" not in text:
        sys.exit(f"Error: <releases> block not found in {path_str}")
    updated = text.replace("<releases>\n", f"<releases>\n{entry}", 1)
    path.write_text(updated, encoding="utf-8")
    print(f"Prepended release {version} ({today}) to {path_str}")
PY

if command -v appstreamcli &> /dev/null; then
    appstreamcli validate --no-net io.github.gessendarien.petra-clipboard.metainfo.xml
fi

echo "Version bump complete."
echo "Reminder: edit the <description> for $NEW_VERSION in io.github.gessendarien.petra-clipboard.metainfo.xml if you want custom release notes."
