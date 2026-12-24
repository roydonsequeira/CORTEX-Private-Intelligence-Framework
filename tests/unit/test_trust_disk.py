"""Whether the drive that holds the data is encrypted (trust/disk.py).

Every system's answers are faked, so all three are tested on each. Two tests ask the real
system: Windows about drive C:, and Linux about an encrypted volume made for the test.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from quietpost.trust import disk
from quietpost.trust.disk import Encryption, encryption

# --- Windows ------------------------------------------------------------------------


def windows(monkeypatch: pytest.MonkeyPatch, value: int | None, root: str = "C:\\") -> Encryption:
    monkeypatch.setattr(disk, "_windows_volume", lambda folder: root)
    monkeypatch.setattr(disk, "_bitlocker", lambda asked: value if asked == root else None)
    return disk._on_windows(Path("data"))


@pytest.mark.parametrize(
    ("value", "state", "says"),
    [
        (1, "on", "Windows encrypts drive C:."),
        (2, "off", "Windows doesn't encrypt drive C:."),
        (3, "off", "Windows is still encrypting drive C:."),
        (4, "off", "Windows doesn't encrypt drive C:."),
        (5, "off", "Encryption of drive C: is suspended, so the key can be read from the drive."),
        (6, "on", "Windows encrypts drive C:."),
        (7, "off", "Windows can't encrypt drive C:."),
        (
            8,
            "off",
            "Encryption of drive C: hasn't been activated, so the key can be read from the drive.",
        ),
        # No answer, the 0 that a script gets for it, and a value nobody knows yet.
        (None, "unknown", "Windows doesn't say that it encrypts drive C:."),
        (0, "unknown", "Windows doesn't say that it encrypts drive C:."),
        (9, "unknown", "Windows doesn't say that it encrypts drive C:."),
    ],
)
def test_windows_is_on_only_when_it_says_so(
    monkeypatch: pytest.MonkeyPatch, value: int | None, state: str, says: str
) -> None:
    found = windows(monkeypatch, value)
    assert (found.state, found.says) == (state, says)
    assert bool(found.advice) == (state != "on")


def test_a_folder_on_another_computer_is_not_this_computers_to_judge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = windows(monkeypatch, 1, "\\\\nas\\share\\")
    assert found.state == "unknown"
    assert "on another computer" in found.says


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows")
def test_the_values_are_the_ones_windows_names() -> None:
    """Windows' own list of the property's values, so a change in it fails here."""
    if sys.platform != "win32":
        return
    import ctypes

    class Value(ctypes.Structure):
        _fields_ = (
            ("kind", ctypes.c_ushort),
            ("reserved", ctypes.c_ushort * 3),
            ("number", ctypes.c_longlong),
            ("more", ctypes.c_longlong),
        )

    propsys = ctypes.OleDLL("propsys")
    key = (ctypes.c_ubyte * 20)()

    def shown(number: int) -> str | None:
        """In the language of this Windows, so only whether there is a name counts."""
        text = ctypes.c_wchar_p()
        signed_32_bit = 3
        value = Value(kind=signed_32_bit, number=number)
        try:
            propsys.PSFormatForDisplayAlloc(key, ctypes.byref(value), 0, ctypes.byref(text))
        except OSError:
            return None
        return text.value

    ole32 = ctypes.WinDLL("ole32")
    started = ole32.CoInitialize(None) >= 0
    try:
        propsys.PSGetPropertyKeyFromName(ctypes.c_wchar_p(disk._BITLOCKER), key)
        names = [shown(number) for number in range(10)]
    finally:
        if started:
            ole32.CoUninitialize()
    if names[1] is None:
        pytest.skip("this edition of Windows has no names for them")
    assert names[0] is None and names[9] is None
    assert None not in names[1:9]
    if names[1] == "On":
        assert names[disk._OFF] == "Off"
        assert names[disk._ENCRYPTING] == "Encrypting"
        assert names[disk._DECRYPTING] == "Decrypting"
        assert names[disk._SUSPENDED] == "Suspended"
        assert names[disk._LOCKED] == "Locked"
        assert names[disk._NOT_ENCRYPTABLE] == "Not encryptable"
        assert names[disk._WAITING] == "Waiting for activation"


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows")
def test_windows_answers_about_a_real_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = disk._windows_volume(tmp_path / "not" / "there" / "yet")
    assert root == tmp_path.anchor
    assert disk._bitlocker(root) in (None, *range(9))
    assert disk._bitlocker("Q:\\no such drive\\") is None
    # A property that every drive has goes the same way, so None above isn't a broken call.
    monkeypatch.setattr(disk, "_BITLOCKER", "System.PercentFull")
    value = disk._bitlocker(root)
    assert value is not None and 0 <= value <= 100


# --- macOS --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "state", "says"),
    [
        ("FileVault is On.\n", "on", "FileVault encrypts the startup disk."),
        (
            "FileVault is On.\nEncryption in progress: Percent completed = 44.48\n",
            "off",
            "FileVault is still encrypting the startup disk.",
        ),
        ("FileVault is Off.\n", "off", "FileVault is off for the startup disk."),
        (
            "FileVault is Off.\nDecryption in progress: Percent completed = 3\n",
            "off",
            "FileVault is off for the startup disk.",
        ),
        ("", "unknown", "macOS doesn't say whether FileVault encrypts the startup disk."),
    ],
)
def test_macos_answers_for_the_startup_disk(
    monkeypatch: pytest.MonkeyPatch, said: str, state: str, says: str
) -> None:
    ran = []

    def run(*command: str) -> str:
        ran.append(command)
        return said

    monkeypatch.setattr(disk, "_run", run)
    monkeypatch.setattr(disk, "_on_startup_disk", lambda folder: True)
    found = disk._on_macos(Path("/Users/me/data"))
    assert (found.state, found.says) == (state, says)
    assert bool(found.advice) == (state != "on")
    # By its full path: a program of that name elsewhere on PATH is never run.
    assert ran == [("/usr/bin/fdesetup", "status")]


def test_filevault_says_nothing_about_another_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disk, "_run", lambda *command: pytest.fail("asked about the wrong disk"))
    monkeypatch.setattr(disk, "_on_startup_disk", lambda folder: False)
    assert disk._on_macos(Path("/Volumes/usb/data")).state == "unknown"


def test_the_startup_disk_is_told_apart_by_its_device(tmp_path: Path) -> None:
    root = Path(tmp_path.anchor)
    same = root.stat().st_dev == tmp_path.stat().st_dev
    assert disk._on_startup_disk(tmp_path / "not there yet") == same


# --- Linux --------------------------------------------------------------------------


class Machine:
    """A made-up Linux: its mounts, and its devices as sysfs shows them."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.mounts: list[str] = []
        (folder / "osrelease").write_text("6.8.0-51-generic\n", encoding="utf-8")

    def device(self, name: str, uuid: str = "", on: tuple[str, ...] = ()) -> None:
        """`name` is "8:1". `on` names the devices it lies on."""
        made = self.block(name)
        made.mkdir(parents=True)
        if uuid:
            (made / "dm").mkdir()
            (made / "dm" / "uuid").write_text(uuid + "\n", encoding="utf-8")
        self.stack(made, on)

    def stack(self, made: Path, on: tuple[str, ...]) -> None:
        # In sysfs these are links to the lower devices' folders. Windows makes no links
        # without asking, so here they are copies, and the lower devices come first.
        for lower in on:
            shutil.copytree(self.block(lower), made / "slaves" / lower.replace(":", "-"))

    def block(self, name: str) -> Path:
        return self.folder / "block" / name.replace(":", "-")

    def mount(self, device: str, point: str, kind: str = "ext4", source: str = "/dev/x") -> None:
        self.mounts.append(f"36 35 {device} / {point} rw,noatime shared:1 - {kind} {source} rw")
        (self.folder / "mountinfo").write_text("\n".join(self.mounts) + "\n", encoding="utf-8")

    def says(self, folder: str = "/home/me/data") -> Encryption:
        return disk._on_linux(Path(folder))


@pytest.fixture
def linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    machine = Machine(tmp_path)
    monkeypatch.setattr(disk, "_MOUNTS", tmp_path / "mountinfo")
    monkeypatch.setattr(disk, "_KERNEL", tmp_path / "osrelease")
    monkeypatch.setattr(disk, "_CONTAINER_MARKS", (tmp_path / "dockerenv",))
    monkeypatch.setattr(disk, "_BTRFS", tmp_path / "btrfs")
    monkeypatch.setattr(disk, "_block", machine.block)
    return machine


LUKS = "CRYPT-LUKS2-0123456789abcdef-luks-root"


def test_linux_finds_luks_and_its_absence(linux: Machine) -> None:
    linux.device("8:1")
    linux.device("8:2")
    linux.device("253:0", LUKS, on=("8:2",))
    linux.mount("8:1", "/")
    linux.mount("253:0", "/home")
    assert linux.says() == Encryption("on", "The drive that holds /home is encrypted.")
    plain = linux.says("/srv/data")
    assert (plain.state, plain.says) == ("off", "Linux doesn't encrypt the drive that holds /.")
    assert "LUKS" in plain.advice
    # "/homework" isn't inside "/home".
    assert linux.says("/homework").state == "off"
    # The closest mount counts, wherever the list has it.
    linux.mounts.reverse()
    linux.mount("8:1", "/srv")
    assert linux.says().state == "on"


def test_linux_looks_below_lvm_and_raid(linux: Machine) -> None:
    linux.device("8:1")
    linux.device("8:2")
    linux.device("253:0", LUKS, on=("8:1",))
    linux.device("253:1", "LVM-abc", on=("253:0",))
    linux.device("253:2", "LVM-half", on=("253:0", "8:2"))
    linux.device("9:0", on=("253:0",))
    linux.mount("253:1", "/lvm")
    linux.mount("253:2", "/half")
    linux.mount("9:0", "/raid")
    assert linux.says("/lvm/x").state == "on"
    assert linux.says("/raid/x").state == "on"
    # Some of what is written there lands on a drive without encryption.
    assert linux.says("/half/x").state == "off"


@pytest.mark.parametrize("kind", ["VERITY", "INTEGRITY", "SUBDEV"])
def test_a_layer_that_only_checks_the_data_does_not_count(linux: Machine, kind: str) -> None:
    linux.device("8:1")
    linux.device("253:0", f"CRYPT-{kind}-0123-x", on=("8:1",))
    linux.mount("253:0", "/")
    assert linux.says().state == "off"
    # But one that lies on LUKS does.
    linux.device("253:5", LUKS, on=("8:1",))
    linux.device("253:6", f"CRYPT-{kind}-0123-x", on=("253:5",))
    linux.mount("253:6", "/home")
    assert linux.says().state == "on"


def test_devices_stacked_without_end_do_not_count(linux: Machine) -> None:
    linux.device("8:1", LUKS)
    for number in range(1, 13):
        linux.device(f"253:{number}", "LVM-x", on=("8:1" if number == 1 else f"253:{number - 1}",))
    linux.mount("253:8", "/")
    linux.mount("253:12", "/deep")
    assert linux.says().state == "on"
    assert linux.says("/deep/x").state == "off"


def test_btrfs_counts_only_when_every_drive_of_it_is_encrypted(linux: Machine) -> None:
    linux.device("8:1")
    linux.device("253:0", LUKS, on=("8:1",))
    for name, devices in {"one": ("253:0",), "both": ("253:0", "8:1")}.items():
        for device in devices:
            shown = linux.folder / "btrfs" / name / "devices" / f"{name}-{device.replace(':', '-')}"
            shutil.copytree(linux.block(device), shown)
    # btrfs gives its mounts a number of their own.
    linux.mount("0:42", "/", "btrfs", "/dev/one-253-0")
    linux.mount("0:43", "/srv", "btrfs", "/dev/both-253-0")
    linux.mount("0:44", "/old", "btrfs", "/dev/none-253-0")
    assert linux.says().state == "on"
    assert linux.says("/srv/x").state == "off"
    assert linux.says("/old/x").state == "unknown"


@pytest.mark.parametrize(
    ("kind", "state"),
    [
        ("ecryptfs", "on"),
        ("fuse.gocryptfs", "on"),
        ("zfs", "unknown"),
        ("nfs4", "unknown"),
        ("overlay", "unknown"),
    ],
)
def test_file_systems_without_a_drive_of_their_own(linux: Machine, kind: str, state: str) -> None:
    linux.device("8:1")
    linux.mount("8:1", "/")
    linux.mount("0:50", "/home", kind, "tank/home")
    found = linux.says()
    assert found.state == state
    assert ("zfs get encryption tank/home" in found.advice) == (kind == "zfs")


def test_the_last_mount_at_a_place_counts_and_names_may_hold_spaces(linux: Machine) -> None:
    linux.device("8:1")
    linux.device("253:0", LUKS)
    linux.mount("8:1", "/")
    linux.mount("8:1", "/my\\040data")
    linux.mount("253:0", "/my\\040data")
    assert linux.says("/my data/x") == Encryption(
        "on", "The drive that holds /my data is encrypted."
    )


@pytest.mark.parametrize("inside", ["WSL", "a container"])
def test_a_guest_does_not_judge_the_computers_own_drive(linux: Machine, inside: str) -> None:
    if inside == "WSL":
        kernel = "5.15.153.1-microsoft-standard-WSL2\n"
        (linux.folder / "osrelease").write_text(kernel, encoding="utf-8")
    else:
        (linux.folder / "dockerenv").touch()
    linux.device("8:32")
    linux.device("253:0", LUKS)
    linux.mount("8:32", "/")
    linux.mount("253:0", "/vault")
    found = linux.says()
    assert found.state == "unknown"
    assert f"This is {inside}," in found.says
    # Encryption inside it covers the data wherever the drive's file is.
    assert linux.says("/vault/x").state == "on"


def test_a_line_of_the_mount_list_that_cannot_be_read_is_passed_over(linux: Machine) -> None:
    linux.device("8:1")
    linux.mount("8:1", "/")
    mounts = linux.folder / "mountinfo"
    mounts.write_text("36 35\n\n" + mounts.read_text(encoding="utf-8"), encoding="utf-8")
    assert linux.says().state == "off"


def _root(*command: str | Path) -> None:
    subprocess.run(["sudo", "-n", *map(str, command)], check=True, capture_output=True, timeout=60)


@pytest.fixture
def volumes(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """A real LUKS volume and a plain one, each in a file, mounted."""
    if not sys.platform.startswith("linux") or not shutil.which("cryptsetup"):
        pytest.skip("needs Linux with cryptsetup")
    if subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode:
        pytest.skip("needs sudo without a password")
    name = f"quietpost-test-{os.getpid()}"
    key, locked, plain = tmp_path / "key", tmp_path / "locked.img", tmp_path / "plain.img"
    key.write_bytes(os.urandom(32))
    for image in (locked, plain):
        with open(image, "wb") as stream:
            stream.truncate(48 * 2**20)
    points = (tmp_path / "locked", tmp_path / "plain")
    for point in points:
        point.mkdir()
    quick = ("--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000")
    try:
        _root("cryptsetup", "-q", "luksFormat", *quick, "--key-file", key, locked)
        _root("cryptsetup", "open", "--key-file", key, locked, name)
        _root("mkfs.ext4", "-q", f"/dev/mapper/{name}")
        _root("mkfs.ext4", "-q", plain)
        _root("mount", f"/dev/mapper/{name}", points[0])
        _root("mount", "-o", "loop", plain, points[1])
        yield points
    finally:
        for undo in (("umount", points[0]), ("umount", points[1]), ("cryptsetup", "close", name)):
            subprocess.run(["sudo", "-n", *map(str, undo)], capture_output=True, check=False)


def test_linux_tells_a_real_luks_volume_from_a_plain_one(volumes: tuple[Path, Path]) -> None:
    locked, plain = volumes
    assert encryption(locked / "data" / "not there yet").state == "on"
    assert encryption(plain).state in ("off", "unknown")  # "unknown" in a container


# --- Any system ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "error", [OSError("no"), ValueError("no"), subprocess.TimeoutExpired("fdesetup", 10)]
)
def test_a_check_that_fails_gives_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(folder: Path) -> Encryption:
        raise error

    for name in ("_on_windows", "_on_macos", "_on_linux"):
        monkeypatch.setattr(disk, name, fail)
    assert encryption(tmp_path).state == "unknown"


def test_a_link_is_followed_to_where_the_files_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []

    def answer(folder: Path) -> Encryption:
        asked.append(folder)
        return Encryption("on", "")

    for name in ("_on_windows", "_on_macos", "_on_linux"):
        monkeypatch.setattr(disk, name, answer)
    real, link = tmp_path / "real", tmp_path / "link"
    real.mkdir()
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(real), str(link))  # needs no rights, unlike a symlink
    else:
        link.symlink_to(real, target_is_directory=True)
    encryption(link / "data")
    assert asked == [real.resolve() / "data"]


def test_asking_this_system_gives_a_whole_answer(tmp_path: Path) -> None:
    found = encryption(tmp_path)
    assert found.says
    assert bool(found.advice) == (found.state != "on")
