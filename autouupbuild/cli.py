import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

from . import uupdump
from .archive import extract_zip_safe
from .config import configure_convert_config, uncomment_custom_apps
from .customize import customize_wim


def build_parser():
    parser = argparse.ArgumentParser(prog="autouupbuild")
    subparsers = parser.add_subparsers(dest="command", required=True)

    fetch = subparsers.add_parser("fetch", help="Fetch and extract the latest UUP dump package.")
    fetch.add_argument("--arch", default="amd64")
    fetch.add_argument("--ring", default="retail")
    fetch.add_argument("--category", help="UUP dump known-build category, for example w11-26h2.")
    fetch.add_argument("--pack", default="zh-cn")
    fetch.add_argument("--edition", default="professional")
    fetch.add_argument("--output", default=".", type=Path)
    fetch.add_argument("--uuid", help="Download this exact UUP update UUID; requires --build.")
    fetch.add_argument("--build", help="Version paired with --uuid, for example 26100.9278.")
    fetch.set_defaults(func=run_fetch)

    latest = subparsers.add_parser("latest", help="Print the latest build metadata for a UUP dump channel.")
    latest.add_argument("--arch", default="amd64")
    latest.add_argument("--ring", action="append", default=[], help="UUP dump update ring; repeat for multiple rings.")
    latest.add_argument("--category", action="append", default=[], help="UUP dump known-build category; repeat for multiple categories.")
    latest.add_argument("--sources", help="Comma-separated sources: ring names or category:name entries.")
    latest.add_argument("--all-branches", action="store_true", help="Select the latest full image in each build branch.")
    latest.add_argument("--github-output", action="store_true", help="Write version, uuid, and title to GITHUB_OUTPUT.")
    latest.set_defaults(func=run_latest)

    configure = subparsers.add_parser("configure", help="Apply AutoUUPBuild conversion settings.")
    configure.add_argument("--artifact", choices=("iso", "wim"), required=True)
    configure.add_argument("--config", default="ConvertConfig.ini", type=Path)
    configure.add_argument("--apps-list", default="CustomAppsList.txt", type=Path)
    configure.set_defaults(func=run_configure)

    customize = subparsers.add_parser("customize", help="Apply supported NTLite tweaks to an offline WIM in place.")
    customize.add_argument("--wim", required=True, type=Path)
    customize.add_argument("--preset", default=Path("presets/desktop.xml"), type=Path)
    customize.add_argument("--arch", choices=("amd64", "arm64", "x86"), default="amd64")
    customize.set_defaults(func=run_customize)

    return parser


def run_latest(args):
    sources = resolve_sources(args)

    if args.all_branches:
        builds, errors = fetch_source_builds(args.arch, sources)
        for source, error in errors:
            print(f"warning: {source}: {error}", file=sys.stderr)
        if not builds:
            raise uupdump.UupDumpError("; ".join(f"{source}: {error}" for source, error in errors))

        if args.github_output:
            payload = [asdict(build) for build in builds]
            with Path(_require_env("GITHUB_OUTPUT")).open("a", encoding="utf-8") as output:
                write_github_output(output, "builds", json.dumps(payload, ensure_ascii=True))
        else:
            for build in builds:
                print(f"Selected update: {build.title}")
                print(f"Latest build: {build.version}")
                print(f"Latest UUID: {build.uuid}")
                print(f"Channel: {build.channel}")
        return 0

    builds, errors = fetch_source_builds(args.arch, sources)
    for source, error in errors:
        print(f"warning: {source}: {error}", file=sys.stderr)
    if not builds:
        raise uupdump.UupDumpError("; ".join(f"{source}: {error}" for source, error in errors))
    latest = max(builds, key=lambda build: uupdump.build_sort_key(build.version))
    if args.github_output:
        output_path = Path(_require_env("GITHUB_OUTPUT"))
        with output_path.open("a", encoding="utf-8") as output:
            write_github_output(output, "version", latest.version)
            write_github_output(output, "uuid", latest.uuid)
            write_github_output(output, "title", latest.title)
            write_github_output(output, "channel", latest.channel)
    else:
        if latest.title:
            print(f"Selected update: {latest.title}")
        print(f"Latest build: {latest.version}")
        print(f"Latest UUID: {latest.uuid}")
        print(f"Channel: {latest.channel}")
    return 0


@dataclass(frozen=True)
class SelectedBuild:
    uuid: str
    version: str
    title: str
    channel: str


def resolve_sources(args):
    sources = []
    for item in (args.sources or "").split(","):
        item = item.strip()
        if not item:
            continue
        if item.lower().startswith("category:"):
            sources.append(("category", item.split(":", 1)[1].strip()))
        else:
            sources.append(("ring", item))
    for ring in args.ring:
        ring = ring.strip()
        if ring:
            sources.append(("ring", ring))
    for category in args.category:
        category = category.strip()
        if category:
            sources.append(("category", category))
    if not sources:
        sources.append(("ring", "rp"))

    deduplicated = []
    seen = set()
    for source in sources:
        if source in seen:
            continue
        seen.add(source)
        deduplicated.append(source)
    return deduplicated


def fetch_source_builds(arch, sources):
    candidates = []
    errors = []
    seen_uuids = set()
    for kind, value in sources:
        label = value if kind == "ring" else f"category:{value}"
        try:
            if kind == "ring":
                fetched = uupdump.fetch_latest_builds(arch=arch, ring=value)
            else:
                fetched = uupdump.fetch_latest_builds(arch=arch, category=value)
        except Exception as exc:
            errors.append((label, str(exc)))
            continue
        for build in fetched:
            if build.uuid in seen_uuids:
                continue
            seen_uuids.add(build.uuid)
            candidates.append(SelectedBuild(
                uuid=build.uuid,
                version=build.build,
                title=build.title,
                channel=value,
            ))

    builds_by_branch = {}
    for build in candidates:
        branch = build.version.split(".", 1)[0]
        current = builds_by_branch.get(branch)
        if current is None or uupdump.build_sort_key(build.version) > uupdump.build_sort_key(current.version):
            builds_by_branch[branch] = build
    builds = list(builds_by_branch.values())
    builds.sort(key=lambda build: uupdump.build_sort_key(build.version), reverse=True)
    return builds, errors


def run_fetch(args):
    if args.uuid is not None or args.build is not None:
        if not args.uuid or not args.build:
            raise ValueError("--uuid and --build must be provided together")
        if str(UUID(args.uuid)) != args.uuid.lower():
            raise ValueError("--uuid must be a canonical UUP update UUID")
        if not re.fullmatch(r"\d+\.\d+", args.build, flags=re.ASCII):
            raise ValueError("--build must be a version such as 26100.9278")
        latest = uupdump.BuildMetadata(uuid=args.uuid, build=args.build)
    else:
        latest = uupdump.fetch_latest_build(arch=args.arch, ring=args.ring, category=args.category)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    if latest.title:
        print(f"Selected update: {latest.title}")
    print(f"Latest build: {latest.build}")
    print(f"Latest UUID: {latest.uuid}")

    package = uupdump.download_package(
        latest.uuid,
        output_dir=output,
        pack=args.pack,
        edition=args.edition,
    )
    print(f"Downloaded package: {package}")
    extract_zip_safe(package, output)
    (output / "version").write_text(latest.build, encoding="utf-8")
    print(f"Extracted package to: {output}")
    return 0


def run_customize(args):
    customize_wim(args.wim, args.preset, args.arch)
    return 0


def run_configure(args):
    configure_convert_config(args.config, args.artifact)
    changed = uncomment_custom_apps(args.apps_list)
    print(f"Configured {args.config} for {args.artifact.upper()} output.")
    print(f"Enabled {changed} custom app entries in {args.apps_list}.")
    return 0


def _require_env(name):
    import os

    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


def write_github_output(output, name, value):
    value = value or ""
    if "\n" in value or "\r" in value:
        delimiter = f"EOF_{name.upper()}"
        output.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")
    else:
        output.write(f"{name}={value}\n")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
