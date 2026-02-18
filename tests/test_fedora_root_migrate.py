import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from fedora_root_migrate import (
    CheckResult,
    FedoraRootMigrator,
    MigrationError,
    VolumeMapping,
    load_mappings,
    parse_mapping,
    build_parser,
)


class DummyRunner:
    dry_run = True
    verbose = False

    def run(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("Runner should not be called in these unit tests")


def test_parse_mapping_valid():
    vm = parse_mapping('/=/dev/vg0/root_old:/dev/vg1/root_new')
    assert vm.mountpoint == '/'
    assert vm.source == '/dev/vg0/root_old'
    assert vm.destination == '/dev/vg1/root_new'


def test_parse_mapping_invalid_mountpoint():
    with pytest.raises(ValueError):
        parse_mapping('/var=/dev/a:/dev/b')


def test_load_mappings_cli_overrides_config(tmp_path: Path):
    config = tmp_path / 'config.json'
    config.write_text(
        '{"mappings": ['
        '{"mountpoint": "/", "source": "/dev/oldroot", "destination": "/dev/newroot"},'
        '{"mountpoint": "/boot", "source": "/dev/oldboot", "destination": "/dev/newboot"}'
        ']}'
    )
    mappings = load_mappings(['/boot=/dev/s1:/dev/s2'], str(config))
    by_mount = {m.mountpoint: m for m in mappings}
    assert by_mount['/'].destination == '/dev/newroot'
    assert by_mount['/boot'].source == '/dev/s1'


def test_enforce_checks_with_granular_override():
    migrator = FedoraRootMigrator(
        mappings=[VolumeMapping('/', '/dev/src', '/dev/dst')],
        grub_install_disk='/dev/sdb',
        runner=DummyRunner(),
        force=False,
        allowed_checks=['check-a'],
    )
    checks = [
        CheckResult(name='check-a', ok=False, message='overridable fail', overridable=True),
        CheckResult(name='check-b', ok=True, message='ok', overridable=True),
    ]
    migrator.enforce_checks(checks)


def test_enforce_checks_blocks_non_overridden_failure():
    migrator = FedoraRootMigrator(
        mappings=[VolumeMapping('/', '/dev/src', '/dev/dst')],
        grub_install_disk='/dev/sdb',
        runner=DummyRunner(),
        force=False,
        allowed_checks=[],
    )
    checks = [CheckResult(name='check-a', ok=False, message='bad', overridable=True)]
    with pytest.raises(MigrationError):
        migrator.enforce_checks(checks)


def test_enforce_checks_force_overrides_failures():
    migrator = FedoraRootMigrator(
        mappings=[VolumeMapping('/', '/dev/src', '/dev/dst')],
        grub_install_disk='/dev/sdb',
        runner=DummyRunner(),
        force=True,
        allowed_checks=[],
    )
    checks = [CheckResult(name='required', ok=False, message='bad', overridable=False)]
    
    migrator.enforce_checks(checks)



def test_load_mappings_from_yaml(tmp_path: Path):
    pytest.importorskip("yaml")
    config = tmp_path / "config.yaml"
    config.write_text(
        "mappings:\n"
        "  - mountpoint: /\n"
        "    source: /dev/oldroot\n"
        "    destination: /dev/newroot\n"
    )
    mappings = load_mappings([], str(config))
    assert len(mappings) == 1
    assert mappings[0].mountpoint == "/"



def test_parser_default_rsync_args():
    parser = build_parser()
    args = parser.parse_args(["--grub-install-disk", "/dev/sdb", "--map", "/=/dev/a:/dev/b", "--test-only"])
    assert args.rsync_args == "alxHAX"


def test_parser_override_rsync_args():
    parser = build_parser()
    args = parser.parse_args(["--grub-install-disk", "/dev/sdb", "--map", "/=/dev/a:/dev/b", "--rsync-args", "aH", "--test-only"])
    assert args.rsync_args == "aH"
