"""Whether the drive that holds a folder is encrypted, as far as the system tells a normal
program (ADR-007).

Stored mail is plain text, so on a lost laptop the drive's encryption is what protects it.
"on" therefore needs a plain yes from the system. Whatever it doesn't say is "unknown",
and a drive whose key lies readable next to the data counts as "off".

Nothing here needs administrator rights, writes anything or connects to anything.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class Encryption:
    state: Literal["on", "off", "unknown"]
    # What the system says, as a sentence that names the drive.
    says: str
    # How to turn encryption on, or how to find out. "" when it is on.
    advice: str = ""


def encryption(folder: Path) -> Encryption:
    """What the system says about the drive that holds `folder`, which needn't exist yet."""
    try:
        # Through links and mapped drives, to where the files really are.
        folder = folder.resolve()
        if sys.platform == "win32":
            return _on_windows(folder)
        if sys.platform == "darwin":
            return _on_macos(folder)
        if sys.platform.startswith("linux"):
            return _on_linux(folder)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # A check that fails is an answer that wasn't given.
    return Encryption(
        "unknown",
        f"This system doesn't say whether the drive that holds {folder} is encrypted.",
        "Look for disk encryption in the system's own settings.",
    )


# --- Windows ------------------------------------------------------------------------

_WINDOWS_SETTINGS = (
    "In Windows Settings, open Privacy & security, then Device encryption. On the Pro,\n"
    "Enterprise and Education editions, search for Manage BitLocker instead. Keep the\n"
    "recovery key somewhere other than on this computer."
)
_BITLOCKER = "System.Volume.BitLockerProtection"
# The names Windows itself has for the property's values (PSFormatForDisplayAlloc, on
# Windows 11). A drive that BitLocker knows nothing about has no value at all.
_ON, _OFF, _ENCRYPTING, _DECRYPTING, _SUSPENDED, _LOCKED, _NOT_ENCRYPTABLE, _WAITING = range(1, 9)


def _on_windows(folder: Path) -> Encryption:
    root = _windows_volume(folder)
    if root.startswith("\\\\"):
        return Encryption(
            "unknown",
            f"{folder} is on another computer, so Windows doesn't say whether it is encrypted.",
            "Check it on that computer.",
        )
    drive = "drive " + root.rstrip("\\")
    value = _bitlocker(root)
    if value in (_ON, _LOCKED):
        return Encryption("on", f"Windows encrypts {drive}.")
    if value == _ENCRYPTING:
        return Encryption(
            "off",
            f"Windows is still encrypting {drive}.",
            "Leave the computer on until it has finished.",
        )
    if value in (_SUSPENDED, _WAITING):
        found = "is suspended" if value == _SUSPENDED else "hasn't been activated"
        return Encryption(
            "off",
            f"Encryption of {drive} {found}, so the key can be read from the drive.",
            _WINDOWS_SETTINGS,
        )
    if value == _NOT_ENCRYPTABLE:
        return Encryption(
            "off",
            f"Windows can't encrypt {drive}.",
            "Keep the data folder on a drive that it can encrypt.",
        )
    if value in (_OFF, _DECRYPTING):
        return Encryption("off", f"Windows doesn't encrypt {drive}.", _WINDOWS_SETTINGS)
    return Encryption(
        "unknown", f"Windows doesn't say that it encrypts {drive}.", _WINDOWS_SETTINGS
    )


def _windows_volume(folder: Path) -> str:
    r"""The root of the volume that holds `folder`: "C:\", or a folder a drive is mounted in."""
    if sys.platform != "win32":
        raise NotImplementedError
    import ctypes

    buffer = ctypes.create_unicode_buffer(32_768)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel32.GetVolumePathNameW(ctypes.c_wchar_p(str(folder)), buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def _bitlocker(root: str) -> int | None:
    """The value Windows gives File Explorer for its lock icon, or None if it gives none.

    manage-bde and WMI answer administrators only.
    """
    if sys.platform != "win32":
        raise NotImplementedError
    import ctypes
    from ctypes import wintypes
    from uuid import UUID

    ole32, shell32 = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32")
    propsys = ctypes.OleDLL("propsys")
    key = (ctypes.c_ubyte * 20)()  # a PROPERTYKEY: a GUID and a number
    item = ctypes.c_void_p()
    shell_item_2 = UUID("7E9FB0D3-919F-4307-AB2E-9B1860310C93").bytes_le
    apartment_threaded = 0x2
    try:
        ole32.CoInitializeEx(None, apartment_threaded)
        started = True
    except OSError:
        started = False  # COM already runs in this thread, in its other mode.
    try:
        propsys.PSGetPropertyKeyFromName(ctypes.c_wchar_p(_BITLOCKER), key)
        shell32.SHCreateItemFromParsingName(
            ctypes.c_wchar_p(root), None, shell_item_2, ctypes.byref(item)
        )
        methods = ctypes.cast(item, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(methods[2] or 0)
        # IShellItem2::GetInt32, after the methods of IUnknown and IShellItem.
        get_int32 = ctypes.WINFUNCTYPE(
            ctypes.HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )(methods[16] or 0)
        value = ctypes.c_int()
        try:
            get_int32(item, ctypes.addressof(key), ctypes.byref(value))
        finally:
            release(item)
        return value.value
    except OSError:
        return None
    finally:
        if started:
            ole32.CoUninitialize()


# --- macOS --------------------------------------------------------------------------

_FILEVAULT = "Turn on FileVault in System Settings, under Privacy & Security."


def _on_macos(folder: Path) -> Encryption:
    if not _on_startup_disk(folder):
        return Encryption(
            "unknown",
            f"{folder} isn't on the startup disk, and macOS says only whether that one is encrypted.",
            "Disk Utility shows whether the other disk's format is an encrypted one.",
        )
    said = _run("/usr/bin/fdesetup", "status")
    if "FileVault is On" in said and "in progress" not in said:
        return Encryption("on", "FileVault encrypts the startup disk.")
    if "FileVault is On" in said:
        return Encryption(
            "off",
            "FileVault is still encrypting the startup disk.",
            "Leave the computer on until it has finished.",
        )
    if "FileVault is Off" in said:
        # Newer Macs encrypt the disk either way, but without FileVault it opens by itself.
        return Encryption("off", "FileVault is off for the startup disk.", _FILEVAULT)
    return Encryption(
        "unknown", "macOS doesn't say whether FileVault encrypts the startup disk.", _FILEVAULT
    )


def _on_startup_disk(folder: Path) -> bool:
    """macOS keeps its own files and yours on two volumes of the startup disk."""
    device = _nearest(folder).stat().st_dev
    startup = [path for path in (Path("/"), Path("/System/Volumes/Data")) if path.exists()]
    return any(path.stat().st_dev == device for path in startup)


def _run(*command: str) -> str:
    done = subprocess.run(  # noqa: S603 - fixed commands, by their full path
        command, capture_output=True, text=True, timeout=10, check=False
    )
    return done.stdout


# --- Linux --------------------------------------------------------------------------

_LUKS = (
    "Most distributions offer disk encryption (LUKS) only while they are installed. Without\n"
    "installing again, keep the data folder on an encrypted partition."
)
# File systems that encrypt each file themselves.
_ENCRYPTING_FILE_SYSTEMS = {"ecryptfs", "fuse.cryfs", "fuse.encfs", "fuse.gocryptfs"}
_MOUNTS = Path("/proc/self/mountinfo")
_KERNEL = Path("/proc/sys/kernel/osrelease")
_CONTAINER_MARKS = (Path("/.dockerenv"), Path("/run/.containerenv"))
_BTRFS = Path("/sys/fs/btrfs")
# Devices stacked on devices, such as RAID on LVM on LUKS. No real stack is this deep.
_MOST_LAYERS = 10


def _on_linux(folder: Path) -> Encryption:
    mount = _mount(folder)
    if mount is None:
        raise ValueError(f"nothing is mounted at {folder}")
    if mount.kind in _ENCRYPTING_FILE_SYSTEMS:
        return Encryption("on", f"{mount.point} is encrypted ({mount.kind}).")
    if mount.kind == "zfs":
        return Encryption(
            "unknown",
            f"{mount.point} is on ZFS, which has its own encryption.",
            f"To see it, run: zfs get encryption {mount.source}",
        )
    devices = _devices(mount)
    if not devices:
        return Encryption(
            "unknown",
            f"{mount.point} isn't on a drive of this system ({mount.kind}), so Linux doesn't say\n"
            "whether it is encrypted.",
            "Check it where the files are kept.",
        )
    if all(_encrypts(device) for device in devices):
        return Encryption("on", f"The drive that holds {mount.point} is encrypted.")
    if inside := _guest():
        return Encryption(
            "unknown",
            f"This is {inside}, which doesn't see whether the computer's own drive is encrypted.",
            "Check it on the computer itself.",
        )
    return Encryption("off", f"Linux doesn't encrypt the drive that holds {mount.point}.", _LUKS)


@dataclass(frozen=True)
class _Mount:
    device: str  # "8:1"; the first number is 0 when no single drive is behind it
    point: str
    kind: str
    source: str


def _mount(folder: Path) -> _Mount | None:
    """The mount that holds `folder`. A later line hides an earlier one at the same place."""
    found = None
    for line in _MOUNTS.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
        about, _, rest = line.partition(" - ")
        fields, more = about.split(), rest.split()
        if len(fields) < 5 or len(more) < 2:
            continue
        point = _unescaped(fields[4])
        inside = folder.as_posix() == point or folder.as_posix().startswith(point.rstrip("/") + "/")
        if inside and (found is None or len(point) >= len(found.point)):
            found = _Mount(fields[2], point, more[0], _unescaped(more[1]))
    return found


def _unescaped(field: str) -> str:
    r"""mountinfo writes a space as \040, and tabs, line ends and backslashes the same way."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), field)


def _devices(mount: _Mount) -> list[Path]:
    """The sysfs folders of the block devices that hold a file system."""
    if mount.kind == "btrfs":
        # One file system can span several drives, and mountinfo names only one of them.
        name = os.path.basename(os.path.realpath(mount.source))
        for devices in _BTRFS.glob("*/devices"):
            if (devices / name).exists():
                return sorted(devices.iterdir())
        return []
    device = _block(mount.device)
    return [device] if not mount.device.startswith("0:") and device.exists() else []


def _block(device: str) -> Path:
    return Path("/sys/dev/block") / device


def _encrypts(device: Path, layers: int = _MOST_LAYERS) -> bool:
    """Whether everything written to a device ends up encrypted on the drives below it."""
    if layers == 0:
        return False
    try:
        name = (device / "dm" / "uuid").read_text(encoding="utf-8")
    except OSError:
        name = ""  # not a device-mapper device
    # LUKS, BitLocker and VeraCrypt volumes, by dm-crypt. The other three use the same
    # prefix and encrypt nothing.
    if name.startswith("CRYPT-") and not name.startswith(
        ("CRYPT-VERITY-", "CRYPT-INTEGRITY-", "CRYPT-SUBDEV-")
    ):
        return True
    below = list(_below(device))
    return bool(below) and all(_encrypts(lower, layers - 1) for lower in below)


def _below(device: Path) -> Iterator[Path]:
    slaves = device / "slaves"
    if slaves.is_dir():
        yield from slaves.iterdir()


def _guest() -> str | None:
    """What this system runs in, when its drive is a file or a folder of another system."""
    try:
        if "microsoft" in _KERNEL.read_text(encoding="utf-8").lower():
            return "WSL"
    except OSError:
        pass
    return "a container" if any(mark.exists() for mark in _CONTAINER_MARKS) else None


def _nearest(folder: Path) -> Path:
    """`folder`, or the closest one above it that exists."""
    return next(path for path in (folder, *folder.parents) if path.exists())
