"""Create a ZIP from the separately built unpacked extension."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent
DIST = (ROOT / "dist").resolve()
ARCHIVE = DIST / "mjobs-browser-companion.zip"

if DIST.parent != ROOT or not (DIST / "manifest.json").is_file():
    raise SystemExit("Run the extension build before packaging it.")

files = sorted(path for path in DIST.iterdir() if path.is_file() and path != ARCHIVE)
if not files:
    raise SystemExit("The built extension is empty.")

with ZipFile(ARCHIVE, "w", compression=ZIP_DEFLATED) as package:
    for path in files:
        package.write(path, arcname=path.name)

print(f"Packaged {len(files)} extension files as {ARCHIVE.name}.")
