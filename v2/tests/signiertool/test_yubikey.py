"""Laden von libykcs11 unter Windows (#199), nachgebildet unter Linux.

`libykcs11.dll` braucht Hilfs-DLLs aus ihrem eigenen Ordner (u. a. `libykpiv.dll`,
`libcrypto-3-x64.dll`). Windows sucht dort nicht, und der Installer des Yubico PIV Tool trägt den
Ordner nicht in den Suchpfad ein. Auf dem PC gemessen: `os.add_dll_directory` hilft nicht,
`ctypes.WinDLL(<Pfad>, winmode=0x8)` (LOAD_WITH_ALTERED_SEARCH_PATH) vor dem Laden schon. Mit
dem YubiKey geprüft wird das lokal; hier, dass das Tool die Bibliothek so lädt, bevor
python-pkcs11 sie öffnet, auch mit eigenem Pfad, und dass unter Linux nichts anders wird.
"""

import ctypes
import os
import sys
from pathlib import Path
from typing import Any

import pkcs11
import pytest
from pkcs11 import TokenFlag
from psagent_signieren import core, yubikey

CUSTOM = r"D:\Werkzeuge\Yubico\bin\libykcs11.dll"


class FakeToken:
    flags = TokenFlag.TOKEN_INITIALIZED
    label = "YubiKey PIV (Testdaten)"


class FakeSlot:
    def get_token(self) -> FakeToken:
        return FakeToken()


class FakeLib:
    def get_slots(self, token_present: bool) -> list[FakeSlot]:
        assert token_present
        return [FakeSlot()]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Aufrufe von `ctypes.WinDLL` und `pkcs11.lib`, in ihrer Reihenfolge."""
    log: list[tuple[Any, ...]] = []

    def win_dll(path: str, winmode: int = 0) -> object:
        log.append(("WinDLL", path, winmode))
        return object()

    def lib(path: str) -> FakeLib:
        log.append(("pkcs11.lib", path))
        return FakeLib()

    monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)
    monkeypatch.setattr(pkcs11, "lib", lib)
    monkeypatch.delenv("PSAGENT_PKCS11_MODUL", raising=False)
    return log


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch, calls: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    monkeypatch.setattr(sys, "platform", "win32")
    return calls


def test_standard_location_loads_with_its_own_folder_first(windows: list[tuple[Any, ...]]) -> None:
    assert yubikey.token_label(yubikey.WINDOWS_MODULE) == "YubiKey PIV (Testdaten)"

    assert windows == [
        ("WinDLL", yubikey.WINDOWS_MODULE, 0x8),
        ("pkcs11.lib", yubikey.WINDOWS_MODULE),
    ]


def test_own_path_from_the_option_loads_the_same_way(windows: list[tuple[Any, ...]]) -> None:
    yubikey.token_label(yubikey.module_path(CUSTOM))

    assert windows == [("WinDLL", CUSTOM, 0x8), ("pkcs11.lib", CUSTOM)]


def test_own_path_from_the_environment_loads_the_same_way(
    windows: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PSAGENT_PKCS11_MODUL", r"E:\PIV\libykcs11.dll")

    yubikey.token_label(yubikey.module_path())

    assert windows == [
        ("WinDLL", r"E:\PIV\libykcs11.dll", 0x8),
        ("pkcs11.lib", r"E:\PIV\libykcs11.dll"),
    ]


def test_path_with_forward_slashes_is_loaded_as_full_windows_path(
    windows: list[tuple[Any, ...]],
) -> None:
    yubikey.token_label("E:/PIV/libykcs11.dll")

    assert windows == [
        ("WinDLL", r"E:\PIV\libykcs11.dll", 0x8),
        ("pkcs11.lib", "E:/PIV/libykcs11.dll"),
    ]


def test_bare_file_name_is_left_to_the_windows_search(windows: list[tuple[Any, ...]]) -> None:
    """Ohne Ordner gibt es keinen Ordner für die Hilfs-DLLs; Windows sucht wie bisher."""
    yubikey.token_label("libykcs11.dll")

    assert windows == [("pkcs11.lib", "libykcs11.dll")]


def test_search_path_of_the_process_stays_as_it_is(
    windows: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", r"C:\Windows\system32")

    yubikey.token_label(CUSTOM)

    assert os.environ["PATH"] == r"C:\Windows\system32"


def test_missing_helper_dll_is_reported_clearly(
    windows: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def win_dll(path: str, winmode: int = 0) -> object:
        raise OSError(126, "Das angegebene Modul wurde nicht gefunden")

    monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)

    with pytest.raises(core.SigningError) as error:
        yubikey.token_label(CUSTOM)

    assert str(error.value).startswith(f"PKCS#11-Modul lässt sich nicht laden: {CUSTOM}.")
    assert "Yubico PIV Tool" in str(error.value)
    assert windows == []  # python-pkcs11 kommt gar nicht erst dran


def test_missing_module_is_still_reported_before_loading(
    tmp_path: Path, calls: list[tuple[Any, ...]]
) -> None:
    missing = tmp_path / "Yubico PIV Tool" / "bin" / "libykcs11.so"

    with pytest.raises(core.SigningError, match=r"PKCS#11-Modul nicht gefunden: .*installiert"):
        yubikey.module_path(str(missing))

    assert calls == []


def test_linux_loads_through_python_pkcs11_alone(calls: list[tuple[Any, ...]]) -> None:
    """Unter Linux (SoftHSM in den Tests, libykcs11.so) bleibt alles, wie es war."""
    yubikey.token_label("/usr/lib/softhsm/libsofthsm2.so")

    assert calls == [("pkcs11.lib", "/usr/lib/softhsm/libsofthsm2.so")]
