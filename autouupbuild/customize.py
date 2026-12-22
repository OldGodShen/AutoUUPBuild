"""Apply a limited NTLite preset to a single-edition offline WIM."""

import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


PRESET = {"": "urn:schemas-nliteos-com:pn.v1"}
OOBE = ("HideEULAPage", "HideOnlineAccountScreens", "HideWirelessSetupInOOBE")
HIVES = {
    "software": "Windows/System32/config/SOFTWARE",
    "system": "Windows/System32/config/SYSTEM",
    "user": "Users/Default/NTUSER.DAT",
}

# Only these exact keys and value names can be written. Never interpret XML as
# a registry path, command, or a reference to a file on the build host.
KEYS = {
    "software": {
        r"Policies\Microsoft\Edge": ("BackgroundModeEnabled", "StartupBoostEnabled"),
        r"Policies\Microsoft\WindowsStore": ("AutoDownload",),
        r"Policies\Microsoft\MRT": ("DontOfferThroughWUAU",),
        r"Microsoft\WindowsUpdate\UX\Settings": (
            "IsContinuousInnovationOptedIn", "RestartNotificationsAllowed2", "AllowMUUpdateService",
        ),
        r"Policies\Microsoft\Windows\WindowsUpdate\AU": ("AUOptions",),
        r"Policies\Microsoft\Dsh": ("AllowNewsAndInterests",),
        r"Policies\Microsoft\Windows\CloudContent": ("DisableWindowsConsumerFeatures",),
    },
    "system": {
        r"Control\GraphicsDrivers": ("HwSchMode",),
        r"Control\FileSystem": ("LongPathsEnabled",),
    },
    "user": {
        r"Software\Policies\Microsoft\Windows\WindowsCopilot": ("TurnOffWindowsCopilot",),
        r"Software\Policies\Microsoft\Windows\Explorer": ("NoPinningStoreToTaskbar",),
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced\TaskbarDeveloperSettings": ("TaskbarEndTask",),
        r"Software\Microsoft\Windows\CurrentVersion\StorageSense\Parameters\StoragePolicy": ("04", "01", "2048"),
        r"System\GameConfigStore": ("GameDVR_FSEBehavior",),
        r"Software\Microsoft\Windows\CurrentVersion\UserProfileEngagement": ("ScoobeSystemSettingEnabled",),
        r"Control Panel\Accessibility\StickyKeys": ("Flags",),
        r"Control Panel\Mouse": ("MouseSpeed",),
    },
}
TARGETS = {
    key.split("\\")[-1] + "\\" + name: (hive, key, name)
    for hive, keys in KEYS.items()
    for key, names in keys.items()
    for name in names
}


def read_preset(path):
    root = ET.parse(path).getroot()
    if root.tag != f"{{{PRESET['']}}}Preset":
        raise ValueError("Expected an NTLite v1 preset.")
    changes = {}
    skipped = []
    for tweak in root.findall("Tweaks/*/TweakGroup/Tweak", PRESET):
        label = tweak.get("name")
        if label not in TARGETS:
            skipped.append(label)
            continue
        hive, key, name = TARGETS[label]
        value = (tweak.text or "").strip()
        if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > 0xFFFFFFFF:
            raise ValueError(f"Invalid numeric value for {label}")
        if name not in ("Flags", "MouseSpeed"):
            value = int(value)
        changes.setdefault(hive, {})[key, name] = value

    oobe = {}
    section = root.find(
        "Unattended[@mode='1']/settings[@pass='oobeSystem']/"
        "component[@name='Microsoft-Windows-Shell-Setup']/OOBE", PRESET,
    )
    if section is not None:
        for name in OOBE:
            value = section.findtext(name, namespaces=PRESET)
            if value is not None:
                if value not in ("true", "false"):
                    raise ValueError(f"Invalid boolean for {name}")
                oobe[name] = value
    if not changes and not oobe:
        raise ValueError("No supported settings found in preset.")
    return changes, oobe, skipped


def write_answer_file(mount, arch, settings):
    panther = mount / "Windows/Panther"
    panther.mkdir(exist_ok=True)
    root = ET.Element("unattend", xmlns="urn:schemas-microsoft-com:unattend")
    phase = ET.SubElement(root, "settings", {"pass": "oobeSystem"})
    component = ET.SubElement(
        phase, "component", name="Microsoft-Windows-Shell-Setup", processorArchitecture=arch,
        publicKeyToken="31bf3856ad364e35", language="neutral", versionScope="nonSxS",
    )
    oobe = ET.SubElement(component, "OOBE")
    for name, value in settings.items():
        ET.SubElement(oobe, name).text = value
    with (panther / "unattend.xml").open("xb") as output:
        ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)


def update_hive(mount, hive, entries):
    import winreg

    alias = "AutoUUPBuild_" + uuid4().hex
    subprocess.run(["reg.exe", "load", "HKLM\\" + alias, mount / HIVES[hive]], check=True)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, alias, 0, winreg.KEY_ALL_ACCESS) as root:
            prefix = ""
            if hive == "system":
                with winreg.OpenKey(root, "Select") as select:
                    control_set = winreg.QueryValueEx(select, "Default")[0]
                prefix = f"ControlSet{control_set:03d}\\"
                with winreg.OpenKey(root, prefix + "Control"):
                    pass
            for (key, name), value in entries.items():
                kind = winreg.REG_SZ if isinstance(value, str) else winreg.REG_DWORD
                with winreg.CreateKeyEx(root, prefix + key, 0, winreg.KEY_WRITE | winreg.KEY_READ) as target:
                    winreg.SetValueEx(target, name, 0, kind, value)
                    if winreg.QueryValueEx(target, name) != (value, kind):
                        raise OSError(f"Failed to verify {hive}\\{key}\\{name}")
    finally:
        subprocess.run(["reg.exe", "unload", "HKLM\\" + alias], check=True)


def check_wim(wim):
    image = f"/ImageFile:{Path(wim).resolve(strict=True)}"
    info = subprocess.run(
        ["dism.exe", "/English", "/Get-ImageInfo", image], check=True, stdout=subprocess.PIPE,
    )
    if re.findall(rb"(?m)^Index\s*:\s*(\d+)", info.stdout) != [b"1"]:
        raise ValueError("Expected a single-edition WIM with index 1.")
    return image


@contextmanager
def mounted_wim(wim):
    image = check_wim(wim)
    # Never recursively delete a mount directory, even if DISM fails to unmount.
    mount = Path(tempfile.mkdtemp(prefix="AutoUUPBuild-"))
    directory = f"/MountDir:{mount}"
    try:
        subprocess.run(["dism.exe", "/Mount-Image", image, "/Index:1", directory, "/CheckIntegrity"], check=True)
        try:
            yield mount
            subprocess.run(["dism.exe", "/Unmount-Image", directory, "/Commit"], check=True)
        except BaseException:
            subprocess.run(["dism.exe", "/Unmount-Image", directory, "/Discard"], check=True)
            raise
    finally:
        if not any(mount.iterdir()):
            mount.rmdir()


def customize_wim(wim, preset, arch):
    changes, oobe, skipped = read_preset(preset)
    if skipped:
        print(f"Ignoring {len(skipped)} unsupported tweaks.")
    with mounted_wim(wim) as mount:
        if oobe:
            write_answer_file(mount, arch, oobe)
        for hive, entries in changes.items():
            update_hive(mount, hive, entries)
    print(f"Committed {sum(map(len, changes.values()))} registry values and {len(oobe)} OOBE settings.")
