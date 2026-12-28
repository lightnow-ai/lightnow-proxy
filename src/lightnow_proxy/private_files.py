"""Access checks shared by the client and the local gateway."""

import os
import stat
from pathlib import Path


def check_windows(path: Path, *, directory: bool = False) -> None:
    """Require private NTFS objects. Missing leaves may be created under a checked parent."""
    if os.name != "nt":
        return

    import pywintypes
    import win32api
    import win32con
    import win32security as security

    path = path.absolute()
    if (
        not path.drive
        or path.drive.startswith("\\")
        or any(part == ".." or ":" in part for part in path.parts[1:])
    ):
        raise PermissionError("Expected a local Windows path")
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            return
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("Private paths cannot contain Windows reparse points")
    if not (
        stat.S_ISDIR(info.st_mode)
        if directory
        else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    ):
        raise PermissionError("Invalid Windows private file type")

    try:
        token = security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
        )
        try:
            user = security.GetTokenInformation(token, security.TokenUser)[0]
        finally:
            token.Close()
        admins = security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid, None)
        system = security.CreateWellKnownSid(security.WinLocalSystemSid, None)
        descriptor = security.GetNamedSecurityInfo(
            str(path),
            security.SE_FILE_OBJECT,
            security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION,
        )
        acl = descriptor.GetSecurityDescriptorDacl()
        if descriptor.GetSecurityDescriptorOwner() not in (user, admins) or acl is None:
            raise PermissionError("Windows private path has no trusted owner or DACL")
        # CPython creates mode 0700 directories with an OWNER RIGHTS ACE
        # (OW). It refers to the object owner, checked just above.
        owner_rights = security.ConvertStringSidToSid("S-1-3-4")
        for index in range(acl.GetAceCount()):
            header, _, *details = acl.GetAce(index)
            if header[0] == security.ACCESS_DENIED_ACE_TYPE:
                continue
            if header[0] != security.ACCESS_ALLOWED_ACE_TYPE or details[-1] not in (
                user,
                admins,
                system,
                owner_rights,
            ):
                raise PermissionError(
                    "Windows private path grants access to other accounts"
                )
    except pywintypes.error as exc:
        raise PermissionError("Cannot verify Windows private path permissions") from exc


def protect_open_file(fd: int, path: Path, mode: int = 0o600) -> None:
    if os.name == "nt":
        check_windows(path)
    else:
        os.fchmod(fd, mode)


def prepare_database(path: Path) -> None:
    """Create the journal before SQLite opens it or creates adjacent files."""
    check_windows(path.parent, directory=True)
    check_windows(path)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        protect_open_file(fd, path)
    finally:
        os.close(fd)
