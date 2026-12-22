# AutoUUPBuild

AutoUUPBuild downloads the latest retail UUP dump package, applies the conversion settings, and builds either an ISO or WIM artifact through GitHub Actions.

## Local Usage

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

Fetch and extract the latest UUP package:

```powershell
python -m autouupbuild fetch --arch amd64 --ring retail --pack zh-cn --edition professional --output .
```

Use Release Preview by passing `rp`:

```powershell
python -m autouupbuild fetch --arch amd64 --ring rp --pack zh-cn --edition professional --output .
```

Fetch the latest full image from a UUP dump category:

```powershell
python -m autouupbuild fetch --arch amd64 --category w11-26h2 --pack zh-cn --edition professional --output .
```

Check the latest build of every configured source and branch:

```powershell
python -m autouupbuild latest --sources retail,rp,category:w11-26h2 --all-branches
```

Configure the extracted UUP conversion files for an ISO:

```powershell
python -m autouupbuild configure --artifact iso --config ConvertConfig.ini --apps-list CustomAppsList.txt
```

Configure for a WIM instead:

```powershell
python -m autouupbuild configure --artifact wim --config ConvertConfig.ini --apps-list CustomAppsList.txt
```

After configuration, run the generated `uup_download_windows.cmd` script on Windows.

## GitHub Actions

The `Build Windows Image` workflow is manually triggered and accepts:

- `artifact`: `iso` or `wim`
- `wim_profile`: `none` (default), `desktop` or `ntlite`, described below
- `arch`: default `amd64`
- `ring`: default `rp`; use `retail` for the Retail channel
- `pack`: default `zh-cn`
- `edition`: default `professional`

The workflow installs Python dependencies, fetches the latest UUP package, configures the conversion, runs `uup_download_windows.cmd`, uploads the artifact, and publishes it to a GitHub release tagged with the detected build version, such as `26200.8328`.

The `Check for Windows Image Updates` workflow runs every hour. It checks the latest full Windows image for every configured source and checks each build branch independently. Sources default to `retail,rp,category:w11-26h2`, so Retail, Release Preview, and Windows 11 26H2 are all checked automatically. For example, if both 24H2 (`26100.x`) and 25H2 (`26200.x`) are available, it can dispatch two independent builds. Each build is pinned to the exact update UUID found by the check, so one branch cannot accidentally download another branch's package. You can also run it manually with the same inputs to force a check without starting a build when the version is already published.

The `sources` input accepts comma-separated ring names such as `retail` or `rp`, plus `category:name` entries such as `category:w11-26h2`. A failure in one source does not suppress builds found in the other sources; the check fails only when every source fails. The source name is used as the channel label in release asset names and release notes.

The `Build Windows Image` workflow accepts optional `uuid` and `version` inputs for exact builds. Leave them empty for a normal latest-build manual run; the scheduled checker fills them when dispatching a branch-specific build.

If UUP dump fails for one source during the scheduled check, the workflow logs the warning and continues with the other sources. If every source fails, it records the failure in the summary and skips dispatching for that run; the next scheduled check retries normally.

Release assets are named with the version and selected inputs, for example:

```text
26200.8328-rp-amd64-zh-cn-professional-iso.iso
26200.8328-rp-amd64-zh-cn-professional-wim.wim
```

When building an ISO, the workflow also copies `sources\install.wim` out of the ISO output and uploads it separately as:

```text
26200.8328.wim
```

Workflow artifacts use `archive: false` so ISO/WIM files are uploaded as plain files instead of being wrapped in an additional archive.

If the release already exists, the workflow reuses it. If the same asset name already exists, the workflow deletes that asset before uploading the new one so reruns of the same version succeed.

GitHub Release assets must be smaller than 2 GiB. Larger ISO/WIM files are still uploaded as Actions artifacts with `archive: false`, but the workflow skips adding them to the Release and records that in the workflow summary and release notes.

## Standalone WIM customization

Select a profile in **Build Windows Image**. Both build types process the standalone
WIM **before upload**: for `wim` it is the primary output; for `iso` it is the
separately extracted copy. **The ISO and its embedded WIM are not modified.**
Customization requires a single image at index 1. A failed customization stops
publication; there is no silent downgrade to a different profile.

| Profile | Processing on windows-latest | Example WIM and release tag |
| --- | --- | --- |
| `none` | Original workflow | `26200.8328.wim`, `26200.8328` |
| `desktop` | Windows DISM and the checked-in [preset](presets/desktop.xml), no secrets | `26200.8328-desktop.wim`, `26200.8328-desktop` |
| `ntlite` | Official NTLCLI and your own preset, subject to licensing | `26200.8328-ntlite.wim`, `26200.8328-ntlite` |

For hourly checks set the repository **Actions variable** `WIM_PROFILE` to
`desktop` or `ntlite` after a successful manual build. Unset means `none`.
Manual checks use the selected input. The checker looks up the profile-specific
tag but passes the original numeric version to UUP. Changing a preset without
changing the profile or version requires a manual rebuild.

### desktop: native subset

The [allowlist](autouupbuild/customize.py) maps 22 NTLite tweak names to the
offline SOFTWARE, SYSTEM and Default User hives: Edge, Windows Update and Store,
Copilot, taskbar, GPU scheduling, Storage Sense, long paths, Game DVR, consumer
content, Sticky Keys and mouse acceleration. Three oobeSystem flags hide the
EULA, online account and wireless setup screens via Windows/Panther/unattend.xml.
An existing answer file is never replaced. Windows may ignore settings depending
on build, edition, hardware and setup method. This does not create a local account.

This is not a general NTLite engine. Unsupported tweaks are counted and skipped;
other XML sections (including windowsPE, component removal, power schemes,
commands and WinRE processing) are ignored. This profile leaves security, UAC,
system restore and installation requirements unchanged.

To apply the subset locally, use elevated PowerShell on a **writable copy**.
It commits in place. Match `--arch` to the image, not the host.

```powershell
python -m autouupbuild customize --wim .\copy.wim --arch amd64 --preset .\presets\desktop.xml
```

### ntlite: official CLI

Use a reviewed, self-contained preset for an offline WIM. Do not include passwords,
product keys, host-only paths or commands you do not trust. The output image and
CLI logs may expose preset contents even if the input is a secret. A standalone
WIM cannot carry every installation-media setting (e.g. a root AutoUnattend.xml).

Set the **Actions secret** `NTLITE_PRESET_B64` to the single-line Base64 of
your XML. For example, from this repository with an authenticated GitHub CLI:

```powershell
$preset = (Resolve-Path '.\my-reviewed-preset.xml').Path
[Convert]::ToBase64String([IO.File]::ReadAllBytes($preset)) | gh secret set NTLITE_PRESET_B64
```

The workflow downloads the [official x64 installer](https://ntlite.com/download/),
checks its pinned SHA-256, installs NTLCLI and runs a non-interactive refresh
before downloading UUP. A new installer requires reviewing and updating the hash
in build.yml. After conversion it applies the XML with `/Apply /Save` and checks
that the WIM changed and DISM can still read its metadata.

To restore Free preferences, optionally set `NTLITE_SETTINGS_B64` alone to
Base64-encoded NTLite settings.xml (`GeneralOptions`, empty `LicenseKey`).
Remove machine paths, history and proxy details before uploading. The runner
stages it beside NTLCLI for preflight and again for image processing. This is
not activation and does not guarantee that the first-run dialog is dismissed.
Exit 2 means busy; check the preceding CLI output for a license window.

The [CLI reference](https://ntlite.com/docs/cli/) documents exit 9 for an
unanswered prompt and 10 for Free without a visible desktop. Installing NTLCLI
does not activate it. Hosted VMs are disposable; Home and Professional are
[machine-bound](https://ntlite.com/pricing/). Only if you already have a valid
portable activation suitable for this runner, you can also supply a matched
pair of Base64 Actions secrets: `NTLITE_LICENSE_B64` (license.dat) and
`NTLITE_SETTINGS_B64` (settings.xml). No key is registered by the workflow.
Use trusted branches and review build scripts before making secrets available.
Restoring portable activation on a fresh hosted VM must be verified on your
runner. If the preflight fails, use `desktop` for an unattended native build.

After the WIM checks pass, **Actions → Summary → NTLite 配置明细** and
the matching collapsible log group list the completed adjustments by category,
plus power plan, unattended setup, save and rebuild tasks when reported.
The summary uses the Simplified Chinese CLI completion messages, not the preset
XML. Other languages or log formats may require reading the live CLI log.
These are task names, not installed OS verification or on/off values.

## Tests

Run the local regression suite:

```powershell
python -m unittest discover -s tests
node --test tests/test_dispatch.cjs
python -m compileall -q autouupbuild tests
python -m autouupbuild --help
```

On an elevated Windows machine set `$env:TEST_DISM = '1'` before running
the Python suite to also capture, customize and remount a synthetic WIM.
