"""The password for a mail server, kept by the operating system and nowhere else.

It is never written to a config file or a log, and no model sees it.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import structlog

from quietpost.inbox.imap import Account

if TYPE_CHECKING:
    from keyring.backend import KeyringBackend

logger = structlog.get_logger(__name__)


def _vault() -> tuple[KeyringBackend, str] | None:
    """The system's vault and its name, or None where there is none, as on many servers.

    Asked for by name. keyring.get_keyring() would also take a vault that another package
    brings or a config file names, and some of those write passwords to a plain file.
    """
    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            vault = WinVaultKeyring()  # type: ignore[no-untyped-call]
            # The default follows a company account to other computers.
            vault.persist = "local machine"
            return vault, "Windows Credential Manager"
        elif sys.platform == "darwin":
            from keyring.backends import macOS

            return macOS.Keyring(), "the macOS keychain"  # type: ignore[no-untyped-call]
        else:
            from keyring.backends import SecretService

            # Raises RuntimeError when no Secret Service runs.
            _ = SecretService.Keyring.priority
            return SecretService.Keyring(), "your system's keyring"  # type: ignore[no-untyped-call]
    except (ImportError, RuntimeError):
        return None


def vault_name() -> str | None:
    """What the system calls its vault, or None when it has none."""
    found = _vault()
    return found[1] if found else None


def saved(account: Account) -> str | None:
    """The password kept for an account, or None."""
    found = _vault()
    if found is None:
        return None
    try:
        return found[0].get_password(_service(account), account.name)
    except Exception as error:
        _failed("read", error)
        return None


def save(account: Account, password: str) -> bool:
    """Keep the password. False when the system doesn't take it."""
    found = _vault()
    if found is None:
        return False
    try:
        found[0].set_password(_service(account), account.name, password)
    except Exception as error:
        _failed("saved", error)
        return False
    return True


def forget(account: Account) -> bool:
    """Delete the password kept for an account. False when there was none, or it is still
    there."""
    found = _vault()
    if found is None or saved(account) is None:
        return False
    try:
        found[0].delete_password(_service(account), account.name)
    except Exception as error:
        _failed("deleted", error)
        return False
    return True


def _service(account: Account) -> str:
    return f"Quietpost mail on {account.host}"


def _failed(what: str, error: Exception) -> None:
    # Only the kind of error: each system has its own, and one could quote what it was given.
    logger.warning(f"mail_password_not_{what}", error=type(error).__name__)
