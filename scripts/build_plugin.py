"""Copy the built pure-Python wheel as a ComicTagger local-plugin ZIP.

The loader reads distribution metadata directly from ZIP roots. Dependencies are
provided by the host; never bundle ComicTagger or a second copy of comicapi.
"""

from __future__ import annotations

import argparse
import shutil
import zipfile
from email.parser import BytesParser
from importlib.metadata import PathDistribution
from pathlib import Path

from packaging.utils import parse_wheel_filename
from packaging.version import Version


def build_plugin(wheel: Path) -> Path:
    name, filename_version, _, _ = parse_wheel_filename(wheel.name)
    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
        if len(members) != len(set(members)):
            raise ValueError("Duplicate wheel archive member")
        roots = [p for p in zipfile.Path(archive).iterdir() if p.is_dir() and p.name.endswith(".dist-info")]
        if len(roots) != 1:
            raise ValueError("Expected exactly one distribution at the wheel root")
        (root,) = roots
        headers = BytesParser().parsebytes((root / "WHEEL").read_bytes())
        if headers.get_all("Root-Is-Purelib") != ["true"]:
            raise ValueError("Local ZIP must contain a pure-Python wheel")
        distribution = PathDistribution(root)
        metadata = distribution.metadata
        version = metadata.get("Version", "")
        if (
            metadata.get_all("Name") != ["comictagger-jp-talker"]
            or metadata.get_all("Version") != [version]
            or name != "comictagger-jp-talker"
            or Version(version) != filename_version
            or root.name != f"comictagger_jp_talker-{version}.dist-info"
        ):
            raise ValueError("Distribution metadata does not match the plugin package and version")
        entries = distribution.entry_points.select(group="comictagger.talker", name="jpbooks")
        if [entry.value for entry in entries] != ["comictagger_jp_talker.talker:JapaneseBooksTalker"]:
            raise ValueError("Missing jpbooks entry point")
    target = wheel.parent / f"jpbooks_talker-plugin-{version}.zip"
    shutil.copyfile(wheel, target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    print(build_plugin(parser.parse_args().wheel))
