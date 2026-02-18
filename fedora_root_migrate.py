#!/usr/bin/env python3
"""Migrate Fedora boot/root volumes to new partitions/LVs without destroying source bootability."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence


SUPPORTED_MOUNTS = {"/", "/boot", "/boot/efi"}


@dataclass(frozen=True)
class VolumeMapping:
    mountpoint: str
    source: str
    destination: str


@dataclass
class CheckResult:
    name: str
    ok: bool
    message: str
    overridable: bool = True


class MigrationError(RuntimeError):
    pass


class CommandRunner:
    def __init__(self, dry_run: bool = False, verbose: bool = False):
        self.dry_run = dry_run
        self.verbose = verbose

    def run(self, cmd: Sequence[str], check: bool = True, capture_output: bool = False) -> subprocess.CompletedProcess:
        printable = " ".join(shlex.quote(c) for c in cmd)
        if self.verbose or self.dry_run:
            print(f"[cmd] {printable}")
        if self.dry_run:
            return subprocess.CompletedProcess(cmd, 0, "" if capture_output else None, "")
        return subprocess.run(cmd, check=check, text=True, capture_output=capture_output)


class FedoraRootMigrator:
    def __init__(
        self,
        mappings: List[VolumeMapping],
        grub_install_disk: str,
        runner: CommandRunner,
        force: bool = False,
        allowed_checks: Optional[Iterable[str]] = None,
        rsync_args: str = "alxHAX",
    ):
        self.mappings = mappings
        self.grub_install_disk = grub_install_disk
        self.runner = runner
        self.force = force
        self.allowed_checks = set(allowed_checks or [])
        self.rsync_args = rsync_args

    def preflight_checks(self) -> List[CheckResult]:
        checks: List[CheckResult] = []
        mounts = {m.mountpoint for m in self.mappings}

        checks.append(
            CheckResult(
                name="has-root-mapping",
                ok="/" in mounts,
                message="Mapping for / is required.",
                overridable=False,
            )
        )

        for mapping in self.mappings:
            checks.append(
                CheckResult(
                    name=f"source-exists:{mapping.mountpoint}",
                    ok=Path(mapping.source).exists(),
                    message=f"Source device {mapping.source} does not exist for {mapping.mountpoint}.",
                )
            )
            checks.append(
                CheckResult(
                    name=f"destination-exists:{mapping.mountpoint}",
                    ok=Path(mapping.destination).exists(),
                    message=f"Destination device {mapping.destination} does not exist for {mapping.mountpoint}.",
                )
            )

        boot_mode = detect_boot_mode()
        if boot_mode == "efi":
            checks.append(
                CheckResult(
                    name="efi-has-esp",
                    ok="/boot/efi" in mounts,
                    message="EFI systems require /boot/efi mapping for safe migration.",
                )
            )
        else:
            checks.append(
                CheckResult(
                    name="mbr-grub-install-disk-exists",
                    ok=Path(self.grub_install_disk).exists(),
                    message=f"GRUB install disk {self.grub_install_disk} does not exist for GRUB installation.",
                    overridable=False,
                )
            )

        # Basic safety: prevent source and destination collisions.
        for mapping in self.mappings:
            checks.append(
                CheckResult(
                    name=f"src-dst-different:{mapping.mountpoint}",
                    ok=os.path.realpath(mapping.source) != os.path.realpath(mapping.destination),
                    message=f"Source and destination are the same device for {mapping.mountpoint}.",
                    overridable=False,
                )
            )

        return checks

    def enforce_checks(self, checks: List[CheckResult]) -> None:
        failures = [c for c in checks if not c.ok]
        blocking = []
        for failure in failures:
            if self.force:
                continue
            if failure.name in self.allowed_checks and failure.overridable:
                continue
            blocking.append(failure)

        if blocking:
            details = "\n".join(f"- {c.name}: {c.message}" for c in blocking)
            raise MigrationError(
                "Preflight checks failed. Use --force to override all overridable checks "
                "or --allow-check <name> for targeted overrides.\n"
                f"{details}"
            )

    def migrate(self) -> None:
        checks = self.preflight_checks()
        self.report_checks(checks)
        self.enforce_checks(checks)

        with tempfile.TemporaryDirectory(prefix="fedora-migrate-") as td:
            root_mount = Path(td) / "newroot"
            self.mount_destination_tree(root_mount)
            try:
                self.sync_all(root_mount)
                self.rewrite_fstab(root_mount)
                self.rebuild_initramfs(root_mount)
                self.install_grub(root_mount)
            finally:
                self.unmount_destination_tree(root_mount)

    def report_checks(self, checks: List[CheckResult]) -> None:
        for check in checks:
            status = "PASS" if check.ok else "FAIL"
            suffix = " (overridable)" if (not check.ok and check.overridable) else ""
            print(f"[{status}] {check.name}: {check.message if not check.ok else 'ok'}{suffix}")

    def mount_destination_tree(self, root_mount: Path) -> None:
        root_mapping = next(m for m in self.mappings if m.mountpoint == "/")
        root_mount.mkdir(parents=True, exist_ok=True)
        self.runner.run(["mount", root_mapping.destination, str(root_mount)])

        for mp in sorted((m for m in self.mappings if m.mountpoint != "/"), key=lambda m: len(m.mountpoint)):
            target = root_mount / mp.mountpoint.lstrip("/")
            target.mkdir(parents=True, exist_ok=True)
            self.runner.run(["mount", mp.destination, str(target)])

        for bind in ["dev", "proc", "sys", "run"]:
            target = root_mount / bind
            target.mkdir(parents=True, exist_ok=True)
            self.runner.run(["mount", "--bind", f"/{bind}", str(target)])

    def unmount_destination_tree(self, root_mount: Path) -> None:
        # Reverse order for safe unmount.
        mountpoints = ["run", "sys", "proc", "dev"] + sorted(
            [m.mountpoint.lstrip("/") for m in self.mappings if m.mountpoint != "/"],
            key=len,
            reverse=True,
        )
        for rel in mountpoints:
            target = root_mount / rel
            if target.exists():
                self.runner.run(["umount", "-l", str(target)], check=False)
        self.runner.run(["umount", "-l", str(root_mount)], check=False)

    def sync_all(self, root_mount: Path) -> None:
        for mapping in self.mappings:
            if mapping.mountpoint == "/":
                src = "/"
                dst = str(root_mount)
                excludes = ["/dev/*", "/proc/*", "/sys/*", "/run/*", "/tmp/*", "/mnt/*", "/media/*", "/lost+found"]
            else:
                src = mapping.mountpoint
                dst = str(root_mount / mapping.mountpoint.lstrip("/"))
                excludes = []

            cmd = ["rsync", f"-{self.rsync_args}", "--numeric-ids", "--delete"]
            for ex in excludes:
                cmd.extend(["--exclude", ex])
            cmd.extend([f"{src.rstrip('/')}/", f"{dst.rstrip('/')}/"])
            self.runner.run(cmd)

    def rewrite_fstab(self, root_mount: Path) -> None:
        fstab = root_mount / "etc/fstab"
        if not fstab.exists():
            raise MigrationError("Destination root is missing /etc/fstab after rsync.")

        uuid_by_dst = {m.mountpoint: get_uuid(m.destination, self.runner) for m in self.mappings}
        lines = fstab.read_text().splitlines()
        new_lines: List[str] = []

        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                new_lines.append(line)
                continue

            parts = line.split()
            if len(parts) < 2:
                new_lines.append(line)
                continue

            mountpoint = parts[1]
            if mountpoint in uuid_by_dst and uuid_by_dst[mountpoint]:
                parts[0] = f"UUID={uuid_by_dst[mountpoint]}"
                line = "\t".join(parts)
            new_lines.append(line)

        fstab.write_text("\n".join(new_lines) + "\n")

    def rebuild_initramfs(self, root_mount: Path) -> None:
        self.runner.run(["chroot", str(root_mount), "dracut", "--regenerate-all", "--force"])

    def install_grub(self, root_mount: Path) -> None:
        boot_mode = detect_boot_mode()
        if boot_mode == "efi":
            self.runner.run([
                "chroot",
                str(root_mount),
                "grub2-install",
                "--target=x86_64-efi",
                "--efi-directory=/boot/efi",
                "--bootloader-id=fedora",
                "--recheck",
            ])
        else:
            self.runner.run([
                "chroot",
                str(root_mount),
                "grub2-install",
                "--target=i386-pc",
                "--recheck",
                self.grub_install_disk,
            ])

        self.runner.run(["chroot", str(root_mount), "grub2-mkconfig", "-o", "/boot/grub2/grub.cfg"])


def detect_boot_mode() -> str:
    return "efi" if Path("/sys/firmware/efi").exists() else "bios"


def get_uuid(device: str, runner: CommandRunner) -> str:
    cp = runner.run(["blkid", "-s", "UUID", "-o", "value", device], capture_output=True)
    return (cp.stdout or "").strip()


def parse_mapping(mapping_arg: str) -> VolumeMapping:
    # mountpoint=source:destination
    if "=" not in mapping_arg or ":" not in mapping_arg:
        raise ValueError(f"Invalid mapping format: {mapping_arg}")
    mountpoint, payload = mapping_arg.split("=", 1)
    source, destination = payload.split(":", 1)
    mountpoint = mountpoint.strip()
    if mountpoint not in SUPPORTED_MOUNTS:
        raise ValueError(f"Unsupported mountpoint {mountpoint}; supported: {sorted(SUPPORTED_MOUNTS)}")
    return VolumeMapping(mountpoint=mountpoint, source=source.strip(), destination=destination.strip())




def load_config(config_path: str) -> Dict[str, Any]:
    path = Path(config_path)
    raw = path.read_text()
    suffix = path.suffix.lower()

    if suffix in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise ValueError("YAML config requested but PyYAML is not installed.") from exc
        data = yaml.safe_load(raw)
        return data or {}

    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Configuration must be a JSON/YAML object with a 'mappings' key.")
        return data
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise ValueError("Config is not valid JSON, and YAML parsing requires PyYAML.") from exc
        data = yaml.safe_load(raw)
        if not isinstance(data, dict):
            raise ValueError("Configuration must be a JSON/YAML object with a 'mappings' key.")
        return data

def load_mappings(mapping_args: Sequence[str], config_path: Optional[str]) -> List[VolumeMapping]:
    mappings: Dict[str, VolumeMapping] = {}

    if config_path:
        config = load_config(config_path)
        for item in config.get("mappings", []):
            vm = VolumeMapping(
                mountpoint=item["mountpoint"],
                source=item["source"],
                destination=item["destination"],
            )
            mappings[vm.mountpoint] = vm

    for arg in mapping_args:
        vm = parse_mapping(arg)
        mappings[vm.mountpoint] = vm

    if not mappings:
        raise ValueError("No mappings supplied. Use --map or --config.")

    return sorted(mappings.values(), key=lambda m: len(m.mountpoint))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--map", action="append", default=[], help="Mapping: mountpoint=source:destination")
    p.add_argument("--config", help="Path to JSON or YAML config file containing mappings list")
    p.add_argument("--grub-install-disk", required=True, help="Disk for grub install in BIOS mode (e.g. /dev/sdb)")
    p.add_argument("--allow-check", action="append", default=[], help="Override one failed check by name")
    p.add_argument("--force", action="store_true", help="Override all overridable preflight check failures")
    p.add_argument("--test-only", action="store_true", help="Run preflight checks but do not make changes")
    p.add_argument("--dry-run", action="store_true", help="Print commands without executing")
    p.add_argument("--rsync-args", default="alxHAX", help="Override rsync short options string (default: alxHAX)")
    p.add_argument("--verbose", action="store_true", help="Verbose command output")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if not args.rsync_args.isalpha():
            raise ValueError("--rsync-args must contain only short-option letters, e.g. alxHAX")
        mappings = load_mappings(args.map, args.config)
        migrator = FedoraRootMigrator(
            mappings=mappings,
            grub_install_disk=args.grub_install_disk,
            runner=CommandRunner(dry_run=args.dry_run, verbose=args.verbose),
            force=args.force,
            allowed_checks=args.allow_check,
            rsync_args=args.rsync_args,
        )

        if args.test_only:
            checks = migrator.preflight_checks()
            migrator.report_checks(checks)
            migrator.enforce_checks(checks)
            print("Preflight checks passed (or were overridden); test-only requested, exiting.")
            return 0

        migrator.migrate()
        print("Migration complete. Old source volumes were not modified; update firmware/boot order to test new boot path.")
        return 0
    except (MigrationError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
