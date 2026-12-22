import os
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from autouupbuild.customize import HIVES, customize_wim, mounted_wim, read_preset, write_answer_file


PRESET = Path(__file__).resolve().parents[1] / "presets/desktop.xml"


class CustomizeTests(unittest.TestCase):
    def test_desktop_preset(self):
        changes, oobe, skipped = read_preset(PRESET)
        self.assertEqual(skipped, [])
        self.assertEqual(sum(map(len, changes.values())), 22)
        self.assertEqual(changes["user"][r"Control Panel\Mouse", "MouseSpeed"], "0")
        self.assertEqual(changes["software"][r"Policies\Microsoft\Edge", "StartupBoostEnabled"], 0)
        self.assertEqual(changes["system"][r"Control\FileSystem", "LongPathsEnabled"], 1)
        self.assertEqual(len(oobe), 3)

    def test_unknown_tweaks_and_commands_are_not_interpreted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "preset.xml"
            text = PRESET.read_text(encoding="utf-8").replace(
                "<Settings>", r'<Settings><TweakGroup><Tweak name="System\EnableLUA">0</Tweak></TweakGroup>',
            )
            path.write_text(text.replace("</Preset>", "<Command>ignored</Command></Preset>"), encoding="utf-8")
            changes, oobe, skipped = read_preset(path)
            self.assertEqual((changes, oobe), read_preset(PRESET)[:2])
            self.assertEqual(skipped, [r"System\EnableLUA"])
            path.write_text(text.replace(">506<", ">not-a-number<"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid numeric"):
                read_preset(path)

    def test_answer_file_targets_oobe_only_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp)
            (mount / "Windows").mkdir()
            settings = read_preset(PRESET)[1]
            write_answer_file(mount, "arm64", settings)
            root = ET.parse(mount / "Windows/Panther/unattend.xml").getroot()
            self.assertEqual(root.tag, "{urn:schemas-microsoft-com:unattend}unattend")
            self.assertEqual([phase.get("pass") for phase in root], ["oobeSystem"])
            self.assertEqual(root[0][0].get("processorArchitecture"), "arm64")
            self.assertEqual({e.tag.split("}")[1]: e.text for e in root[0][0][0]}, settings)
            with self.assertRaises(FileExistsError):
                write_answer_file(mount, "amd64", settings)

    @patch("autouupbuild.customize.subprocess.run")
    def test_rejects_multiple_editions_before_mount(self, run):
        run.return_value.stdout = b"Index : 1\r\nIndex : 2\r\n"
        with self.assertRaisesRegex(ValueError, "single-edition"):
            with mounted_wim(PRESET):
                self.fail("Should not mount")
        self.assertEqual(run.call_count, 1)

    @patch("autouupbuild.customize.subprocess.run")
    def test_discard_on_error(self, run):
        run.return_value.stdout = b"Index : 1\r\n"
        with self.assertRaisesRegex(ValueError, "test error"):
            with mounted_wim(PRESET):
                raise ValueError("test error")
        self.assertEqual(run.call_args.args[0][-1], "/Discard")


@unittest.skipUnless(os.name == "nt" and os.getenv("TEST_DISM") == "1", "requires elevated Windows DISM")
class DismTests(unittest.TestCase):
    def test_round_trip_on_synthetic_wim(self):
        import winreg

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            image = Path(tmp) / "test.wim"
            alias = "AutoUUPBuildTest_" + uuid4().hex
            for hive, relative in HIVES.items():
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, alias) as key:
                    if hive == "system":
                        with winreg.CreateKey(key, "Select") as select:
                            winreg.SetValueEx(select, "Default", 0, winreg.REG_DWORD, 2)
                        winreg.CreateKey(key, r"ControlSet002\Control").Close()
                try:
                    subprocess.run(["reg.exe", "save", "HKCU\\" + alias, path], check=True)
                finally:
                    subprocess.run(["reg.exe", "delete", "HKCU\\" + alias, "/f"], check=True)
            subprocess.run([
                "dism.exe", "/Capture-Image", f"/ImageFile:{image}", f"/CaptureDir:{source}", "/Name:Test",
            ], check=True)
            customize_wim(image, PRESET, "amd64")
            with mounted_wim(image) as mount:
                answer = ET.parse(mount / "Windows/Panther/unattend.xml").getroot()
                self.assertEqual({e.tag.split("}")[1]: e.text for e in answer[0][0][0]}, read_preset(PRESET)[1])
                for hive, entries in read_preset(PRESET)[0].items():
                    subprocess.run(["reg.exe", "load", "HKLM\\" + alias, mount / HIVES[hive]], check=True)
                    try:
                        for (key, name), value in entries.items():
                            prefix = "ControlSet002\\" if hive == "system" else ""
                            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, alias + "\\" + prefix + key) as sub:
                                self.assertEqual(winreg.QueryValueEx(sub, name)[0], value)
                    finally:
                        subprocess.run(["reg.exe", "unload", "HKLM\\" + alias], check=True)
