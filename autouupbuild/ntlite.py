"""Run the official NTLCLI in the disposable GitHub runner installation."""

import argparse
import base64
import hashlib
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .customize import check_wim


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").digest()


def run_ntlite(directory, wim=None):
    cli = directory / "NTLCLI.exe"
    if not cli.is_file():
        raise FileNotFoundError(f"NTLCLI not installed at {cli}")
    preset = os.environ.pop("NTLITE_PRESET_B64", "").strip()
    if not preset:
        raise ValueError("Set the NTLITE_PRESET_B64 Actions secret to a reviewed NTLite XML preset.")
    xml = base64.b64decode(preset, validate=True)
    if ET.fromstring(xml).tag != "{urn:schemas-nliteos-com:pn.v1}Preset":
        raise ValueError("Invalid NTLite v1 preset.")
    license_data = os.environ.pop("NTLITE_LICENSE_B64", "").strip()
    settings = os.environ.pop("NTLITE_SETTINGS_B64", "").strip()
    if bool(license_data) != bool(settings):
        raise ValueError("Portable activation requires both NTLITE_LICENSE_B64 and NTLITE_SETTINGS_B64.")

    if wim is not None:
        check_wim(wim)
        before = digest(wim)

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "preset.xml"
        path.write_bytes(xml)
        args = ["/Refresh"] if wim is None else [
            f"/Source:{wim.resolve()}", "/Index:1", f"/Preset:{path}", "/Apply", "/Save", "/ImageFormat:wim",
        ]
        # Only ever stage activation files in the fresh, dedicated CI install.
        staged = []
        try:
            if license_data:
                for name, encoded in (("license.dat", license_data), ("settings.xml", settings)):
                    target = directory / name
                    with target.open("xb") as output:
                        staged.append(target)
                        output.write(base64.b64decode(encoded, validate=True))
            result = subprocess.run(
                [cli, *args, "/Exit:WhenDone"], stdin=subprocess.DEVNULL, cwd=directory,
            )
        finally:
            for target in staged:
                target.unlink(missing_ok=True)

    if result.returncode:
        reason = {
            8: "NTLite denied CLI access",
            9: "NTLite asked an interactive question",
            10: "NTLite Free cannot run without a visible desktop; use desktop or a valid portable license",
        }.get(result.returncode, "see https://ntlite.com/docs/cli/")
        raise RuntimeError(f"NTLCLI exit {result.returncode}: {reason}")
    if wim is not None:
        check_wim(wim)
        if digest(wim) == before:
            raise RuntimeError("NTLCLI returned success but the WIM did not change.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wim", type=Path, help="Omit to preflight NTLCLI before conversion.")
    args = parser.parse_args()
    run_ntlite(Path(os.environ["RUNNER_TEMP"]) / "NTLite", args.wim)
