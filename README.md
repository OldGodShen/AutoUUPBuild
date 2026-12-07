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

## Tests

Run the local regression suite:

```powershell
python -m unittest discover -s tests
python -m compileall -q autouupbuild tests
python -m autouupbuild --help
```
