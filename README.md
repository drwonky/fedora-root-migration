# fedora-root-migration

Migrate Fedora boot/root from one storage device (partitions or LVs) to another, while keeping the original source boot path intact.

## What the script does

`fedora_root_migrate.py`:

- Accepts source→destination volume mappings from CLI and/or a JSON/YAML config file.
- Runs preflight checks and supports both:
  - global override: `--force`
  - granular override: `--allow-check <check-name>`
- Rsyncs `/`, `/boot`, `/boot/efi` (as mapped) to destination volumes.
- Rewrites destination `/etc/fstab` to use destination UUIDs.
- Rebuilds initramfs in the destination root (`dracut --regenerate-all --force`).
- Installs GRUB in destination style matching current boot mode:
  - EFI: installs with `--target=x86_64-efi` and `/boot/efi`
  - BIOS/MBR: installs to `--grub-install-disk`
- Generates grub config in the destination root.

The source volumes are not reformatted or deleted; rollback is achieved by switching boot order back to the old disk/entry.

## Usage

### CLI mappings

```bash
sudo ./fedora_root_migrate.py \
  --grub-install-disk /dev/sdb \
  --map /=/dev/mapper/vg0-root:/dev/mapper/vg1-root \
  --map /boot=/dev/sda2:/dev/sdb2 \
  --map /boot/efi=/dev/sda1:/dev/sdb1
```

### Config file mappings

JSON example:

```json
{
  "mappings": [
    {"mountpoint": "/", "source": "/dev/mapper/vg0-root", "destination": "/dev/mapper/vg1-root"},
    {"mountpoint": "/boot", "source": "/dev/sda2", "destination": "/dev/sdb2"},
    {"mountpoint": "/boot/efi", "source": "/dev/sda1", "destination": "/dev/sdb1"}
  ]
}
```

YAML example:

```yaml
mappings:
  - mountpoint: /
    source: /dev/mapper/vg0-root
    destination: /dev/mapper/vg1-root
  - mountpoint: /boot
    source: /dev/sda2
    destination: /dev/sdb2
  - mountpoint: /boot/efi
    source: /dev/sda1
    destination: /dev/sdb1
```

```bash
sudo ./fedora_root_migrate.py --config ./migration.json --grub-install-disk /dev/sdb
sudo ./fedora_root_migrate.py --config ./migration.yaml --grub-install-disk /dev/sdb
```

### Validation before cutover

```bash
sudo ./fedora_root_migrate.py --config ./migration.json --grub-install-disk /dev/sdb --test-only
```

### Overrides

```bash
# allow one specific failed check
sudo ./fedora_root_migrate.py ... --allow-check efi-has-esp

# force all overridable checks
sudo ./fedora_root_migrate.py ... --force
```

## Tests

```bash
pytest -q
```

## Development setup

Use the Makefile to create a virtual environment and install dependencies with `uv` (if available) or `pip` fallback:

```bash
make install
make test
```


### Dry run

```bash
sudo ./fedora_root_migrate.py --config ./migration.yaml --grub-install-disk /dev/sdb --dry-run
```

This prints all mount/rsync/chroot/grub commands without executing them.

You can override the rsync short-option set with `--rsync-args` (default: `alxHAX`), for example:

```bash
sudo ./fedora_root_migrate.py --config ./migration.yaml --grub-install-disk /dev/sdb --rsync-args aHAX --dry-run
```
