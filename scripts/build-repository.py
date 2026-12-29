#!/usr/bin/env python3

import hashlib
import re
import shutil
import subprocess
import zipfile

from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PLUGINS_DIR = ROOT / "plugins"
PACKAGES_DIR = ROOT / "packages"
INDEX_FILE = ROOT / "index.yml"

# ZIP timestamps are normalised so identical plugin contents
# always produce identical archives and checksums.
ZIP_TIMESTAMP = (2020, 1, 1, 0, 0, 0)


def git_date(directory):
    try:
        result = subprocess.check_output(
            ["git", "log", "-1", "--format=%cI", "--", str(directory)],
            cwd=ROOT,
            text=True
        ).strip()

        if result:
            commit_date = datetime.fromisoformat(result)
            return commit_date.astimezone(timezone.utc).strftime(
                "%Y-%m-%d %H:%M:%S"
            )

    except (subprocess.CalledProcessError, FileNotFoundError):
        pass

    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_dependencies(config):
    text = config.read_text(encoding="utf-8")

    match = re.search(
        r"^#\s*requires:\s*(.+)$",
        text,
        re.MULTILINE
    )

    if not match:
        return []

    return [
        item.strip()
        for item in match.group(1).split(",")
        if item.strip()
    ]


def create_package(directory, archive):
    with zipfile.ZipFile(
        archive,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9
    ) as zf:

        for file in sorted(directory.rglob("*")):
            if not file.is_file():
                continue

            if "__pycache__" in file.parts:
                continue

            if file.suffix == ".pyc":
                continue

            if file.is_symlink():
                raise ValueError(
                    f"Symlinks are not supported: {file}"
                )

            relative = file.relative_to(directory)

            info = zipfile.ZipInfo(
                relative.as_posix(),
                date_time=ZIP_TIMESTAMP
            )

            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16

            zf.writestr(
                info,
                file.read_bytes(),
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9
            )


def sha256(file):
    digest = hashlib.sha256()

    with file.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)

    return digest.hexdigest()


def build():
    if not PLUGINS_DIR.exists():
        raise RuntimeError("Missing plugins directory")

    PACKAGES_DIR.mkdir(exist_ok=True)

    entries = []
    expected_packages = set()

    for directory in sorted(PLUGINS_DIR.iterdir()):
        if not directory.is_dir():
            continue

        plugin_id = directory.name
        config = directory / f"{plugin_id}.yml"

        if not config.is_file():
            raise ValueError(
                f"{plugin_id}: missing {config.name}"
            )

        with config.open(encoding="utf-8") as f:
            plugin = yaml.safe_load(f)

        if not isinstance(plugin, dict):
            raise ValueError(
                f"{config}: invalid YAML configuration"
            )

        for field in ("name", "version"):
            if not plugin.get(field):
                raise ValueError(
                    f"{config}: missing required field '{field}'"
                )

        version = str(plugin["version"])

        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9.+_-]*",
            version
        ):
            raise ValueError(
                f"{config}: invalid version '{version}'"
            )

        archive = PACKAGES_DIR / f"{plugin_id}.zip"
        expected_packages.add(archive.name)

        create_package(directory, archive)

        entry = {
            "id": plugin_id,
            "name": plugin["name"],
            "version": version,
            "date": git_date(directory),
            "path": f"packages/{archive.name}",
            "sha256": sha256(archive),
        }

        dependencies = get_dependencies(config)

        if dependencies:
            entry["requires"] = dependencies

        # Preserve any additional index metadata explicitly
        # declared in the plugin configuration.
        metadata = {}

        if plugin.get("description"):
            metadata["description"] = plugin["description"]

        if isinstance(plugin.get("metadata"), dict):
            metadata.update(plugin["metadata"])

        if metadata:
            entry["metadata"] = metadata

        entries.append(entry)

        print(
            f"Built {plugin_id} "
            f"v{version} "
            f"SHA256: {entry['sha256'][:12]}..."
        )

    if not entries:
        raise RuntimeError("No plugins found")

    # Remove old archives for plugins that have been deleted.
    for archive in PACKAGES_DIR.glob("*.zip"):
        if archive.name not in expected_packages:
            archive.unlink()
            print(f"Removed obsolete package: {archive.name}")

    INDEX_FILE.write_text(
        yaml.safe_dump(
            entries,
            sort_keys=False,
            allow_unicode=True,
            width=1000
        ),
        encoding="utf-8"
    )

    print()
    print(f"Successfully packaged {len(entries)} plugins.")
    print(f"Index generated: {INDEX_FILE}")
    print(f"Packages directory: {PACKAGES_DIR}")


if __name__ == "__main__":
    build()
