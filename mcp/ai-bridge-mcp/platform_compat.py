"""Local filesystem and process primitives for the bridge. Python 3.9+, stdlib only."""
from __future__ import annotations

import ctypes as ct
import errno
import json
import ntpath
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager, ExitStack
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Mapping

IS_WINDOWS = sys.platform == 'win32'
DEVNULL_PATH = os.devnull
if IS_WINDOWS:
    import msvcrt
else:
    import fcntl
    import select

_ESSENTIAL = frozenset("""
    SYSTEMROOT WINDIR SYSTEMDRIVE COMSPEC PATHEXT OS PROCESSOR_ARCHITECTURE
    NUMBER_OF_PROCESSORS USERPROFILE HOMEDRIVE HOMEPATH LOCALAPPDATA APPDATA
    PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86) COMMONPROGRAMFILES TEMP TMP USERNAME
    USERDOMAIN HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
""".split())


def current_posix_username() -> str | None:
    """Resolve the real UID without trusting login environment variables."""
    if IS_WINDOWS or not callable(getattr(os, 'getuid', None)):
        return None
    try:
        import pwd
        name = pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, AttributeError, KeyError, OSError):
        return None
    return name if isinstance(name, str) and name and name.isprintable() else None


def windows_essential_env(source_env: Mapping[str, str] | None = None) -> dict[str, str]:
    if not IS_WINDOWS:
        return {}
    source = os.environ if source_env is None else source_env
    return {key: source[key] for key in source if key.upper() in _ESSENTIAL}


def _win_env(env):
    source = os.environ if env is None else env
    keys = {'SYSTEMROOT', 'WINDIR', 'LOCALAPPDATA', 'APPDATA', 'PROGRAMFILES',
            'PROGRAMFILES(X86)', 'COMSPEC', 'PATH', 'AI_BRIDGE_PATH', 'AI_BRIDGE_STATE_DIR'}
    return {k.upper(): source[k] for k in source if k.upper() in keys}


def default_state_dir(env=None, home=None) -> Path:
    source = _win_env(env) if IS_WINDOWS else (os.environ if env is None else env)
    if 'AI_BRIDGE_STATE_DIR' in source:
        return Path(source['AI_BRIDGE_STATE_DIR']) / 'v2'
    if IS_WINDOWS and source.get('LOCALAPPDATA'):
        base = Path(source['LOCALAPPDATA'])
    else:
        base = Path(home or Path.home()) / ('AppData/Local' if IS_WINDOWS else '.local/state')
    return base / 'ai-bridge-mcp' / 'v2'


def default_worktree_base(tmp_root: Path) -> Path:
    return tmp_root / ('ai-bridge-worktrees-' + current_user_id())


def is_abs_path(raw: str) -> bool:
    if not IS_WINDOWS:
        return os.path.isabs(raw)
    raw = os.fsdecode(raw).replace('/', '\\')
    return bool(re.match(r'^[a-zA-Z]:\\|^\\\\(?![.?]\\|\.\.\\)[^\\]+\\(?!\.\.?(?:\\|$))[^\\]+(?:\\|$)', raw))


def sanitize_path_entries(raw, *, sep=None):
    """Filter the runner's search path by syntax only, including absolute UNC paths."""
    sep = os.pathsep if sep is None else sep
    valid_entries = []
    invalid_count = 0
    for entry in str(raw).split(sep):
        if not entry:
            continue
        if is_abs_path(entry):
            valid_entries.append(entry)
        else:
            invalid_count += 1
    return sep.join(valid_entries), len(valid_entries), invalid_count


def inspect_bridge_path(env=None):
    """Describe runner PATH selection without exposing entries or probing directories."""
    source_env = _win_env(env) if IS_WINDOWS else (os.environ if env is None else env)
    custom = source_env.get('AI_BRIDGE_PATH')
    _, valid_count, invalid_count = sanitize_path_entries(custom or source_env.get('PATH', ''))
    if custom:
        source = 'AI_BRIDGE_PATH'
    else:
        source = 'PATH' if valid_count else 'default_system_path'
    return dict(source=source, explicit_env=bool(custom), valid_dir_count=valid_count,
                invalid_entry_count=invalid_count, would_fail=bool(custom) and valid_count == 0,
                full_access_override_note='Explicit full-access environment forwarding may override child PATH.')


def is_local_absolute_path(path) -> bool:
    """Reject network roots and parent traversal before any filesystem lookup."""
    raw = os.fsdecode(path)
    if IS_WINDOWS:
        raw = raw.replace('/', '\\')
        return not raw.startswith('\\\\') and '..' not in raw.split('\\') and is_abs_path(raw)
    return not raw.startswith(('//', '\\\\')) and '..' not in raw.split('/') and is_abs_path(raw)


def normalize_path_key(path) -> str:
    raw = os.fsdecode(path)
    return ntpath.normcase(ntpath.normpath(raw)) if IS_WINDOWS else raw


def paths_equal(a, b) -> bool:
    return normalize_path_key(a) == normalize_path_key(b)


def default_system_path(home=None, env=None) -> str:
    home = str(home or Path.home())
    if not IS_WINDOWS:
        return str(Path(home) / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    source = _win_env(env)
    root = source.get('SYSTEMROOT') or source.get('WINDIR') or r'C:\Windows'
    local = source.get('LOCALAPPDATA') or ntpath.join(home, 'AppData', 'Local')
    candidates = [(root, 'System32'), (root, r'System32\WindowsPowerShell\v1.0'), (root, '')]
    for base in (source.get('PROGRAMFILES', r'C:\Program Files'), source.get('PROGRAMFILES(X86)')):
        if base:
            candidates.extend((base, sub) for sub in (r'Git\cmd', r'Git\bin', 'nodejs'))
    candidates.extend([(home, r'.local\bin'), (home, 'bin'), (local, r'Programs\Git\cmd'),
                       (local, r'Programs\Git\bin'), (source.get('APPDATA', ''), 'npm')])
    paths = {}
    for base, sub in candidates:
        if not base:
            continue
        raw = ntpath.join(base, sub)
        if not is_local_absolute_path(raw):
            continue
        path = ntpath.normpath(raw)
        if is_local_absolute_path(path) and ';' not in path and os.path.isdir(path):
            paths.setdefault(normalize_path_key(path), path)
    return ';'.join(paths.values())


# Use fixed-width Windows scalar types even when exercising these layouts on LP64 hosts.
_DWORD, _BOOL, _PTR, _WSTR = ct.c_uint32, ct.c_int32, ct.c_void_p, ct.c_wchar_p
_SIZE, _QWORD = ct.c_size_t, ct.c_uint64
_INVALID = _PTR(-1).value
_READ, _WRITE, _SHARE_ALL = 0x80000000, 0x40000000, 7
_OPEN_EXISTING, _OPEN_ALWAYS, _CREATE_NEW = 3, 4, 1
_NOFOLLOW, _BACKUP = 0x00200000, 0x02000000
_DIRECTORY, _REPARSE, _ATTR = 0x10, 0x400, 0x80
_MOUNT_POINT = 0xA0000003
_READ_CONTROL, _DELETE = 0x20000, 0x10000


class _SecurityAttributes(ct.Structure):
    _fields_ = [('length', _DWORD), ('descriptor', _PTR), ('inherit', _BOOL)]


class _Overlapped(ct.Structure):
    _fields_ = [('internal', _SIZE), ('internal_high', _SIZE), ('offset', _DWORD),
                ('offset_high', _DWORD), ('event', _PTR)]


class _FileInfo(ct.Structure):
    _fields_ = [('attributes', _DWORD), ('times', _DWORD * 6), ('volume', _DWORD),
                ('size_high', _DWORD), ('size_low', _DWORD), ('links', _DWORD),
                ('index_high', _DWORD), ('index_low', _DWORD)]

    @property
    def identity(self):
        return self.volume, (self.index_high << 32) | self.index_low


class _FileAttributeTagInfo(ct.Structure):
    _fields_ = [('attributes', _DWORD), ('reparse_tag', _DWORD)]


class _BasicLimits(ct.Structure):
    _fields_ = [('per_process', _QWORD), ('per_job', _QWORD), ('flags', _DWORD),
                ('min_ws', _SIZE), ('max_ws', _SIZE), ('active', _DWORD),
                ('affinity', _SIZE), ('priority', _DWORD), ('scheduling', _DWORD)]


class _ExtendedLimits(ct.Structure):
    _fields_ = [('basic', _BasicLimits), ('io', _QWORD * 6), ('memory', _SIZE * 4)]


class _ProcessEntry(ct.Structure):
    _fields_ = [('size', _DWORD), ('usage', _DWORD), ('pid', _DWORD), ('heap', _SIZE),
                ('module', _DWORD), ('threads', _DWORD), ('parent', _DWORD),
                ('priority', ct.c_int32), ('flags', _DWORD), ('exe', ct.c_wchar * 260)]


class _ThreadEntry(ct.Structure):
    _fields_ = [('size', _DWORD), ('usage', _DWORD), ('tid', _DWORD), ('pid', _DWORD),
                ('priority', ct.c_int32), ('delta', ct.c_int32), ('flags', _DWORD)]


def _bind(library, signatures):
    dll = ct.WinDLL(library, use_last_error=True)
    for name, (result, *args) in signatures.items():
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
    return dll


_kernel = _security = None
if IS_WINDOWS:
    _kernel = _bind('kernel32', {
        'GetCurrentProcess': (_PTR,),
        'GetCurrentProcessId': (_DWORD,),
        'ProcessIdToSessionId': (_BOOL, _DWORD, ct.POINTER(_DWORD)),
        'GetPriorityClass': (_DWORD, _PTR),
        'CloseHandle': (_BOOL, _PTR),
        'LocalFree': (_PTR, _PTR),
        'CreateFileW': (_PTR, _WSTR, _DWORD, _DWORD, _PTR, _DWORD, _DWORD, _PTR),
        'CreateDirectoryW': (_BOOL, _WSTR, _PTR),
        'GetFileAttributesW': (_DWORD, _WSTR),
        'GetFileInformationByHandle': (_BOOL, _PTR, _PTR),
        'GetFileInformationByHandleEx': (_BOOL, _PTR, _DWORD, _PTR, _DWORD),
        'DeviceIoControl': (_BOOL, _PTR, _DWORD, _PTR, _DWORD, _PTR, _DWORD, _PTR, _PTR),
        'SetFileInformationByHandle': (_BOOL, _PTR, _DWORD, _PTR, _DWORD),
        'GetFinalPathNameByHandleW': (_DWORD, _PTR, _PTR, _DWORD, _DWORD),
        'GetLongPathNameW': (_DWORD, _WSTR, _PTR, _DWORD),
        'GetShortPathNameW': (_DWORD, _WSTR, _PTR, _DWORD),
        'GetFileType': (_DWORD, _PTR),
        'ReadFile': (_BOOL, _PTR, _PTR, _DWORD, _PTR, _PTR),
        'LockFileEx': (_BOOL, _PTR, _DWORD, _DWORD, _DWORD, _DWORD, _PTR),
        'UnlockFileEx': (_BOOL, _PTR, _DWORD, _DWORD, _DWORD, _PTR),
        'OpenProcess': (_PTR, _DWORD, _BOOL, _DWORD),
        'GetExitCodeProcess': (_BOOL, _PTR, _PTR),
        'GetProcessTimes': (_BOOL, _PTR, _PTR, _PTR, _PTR, _PTR),
        'TerminateProcess': (_BOOL, _PTR, _DWORD),
        'GenerateConsoleCtrlEvent': (_BOOL, _DWORD, _DWORD),
        'CreateJobObjectW': (_PTR, _PTR, _WSTR),
        'OpenJobObjectW': (_PTR, _DWORD, _BOOL, _WSTR),
        'SetInformationJobObject': (_BOOL, _PTR, _DWORD, _PTR, _DWORD),
        'AssignProcessToJobObject': (_BOOL, _PTR, _PTR),
        'QueryInformationJobObject': (_BOOL, _PTR, _DWORD, _PTR, _DWORD, _PTR),
        'TerminateJobObject': (_BOOL, _PTR, _DWORD),
        'CreateToolhelp32Snapshot': (_PTR, _DWORD, _DWORD),
        'Process32FirstW': (_BOOL, _PTR, _PTR),
        'Process32NextW': (_BOOL, _PTR, _PTR),
        'Thread32First': (_BOOL, _PTR, _PTR),
        'Thread32Next': (_BOOL, _PTR, _PTR),
        'OpenThread': (_PTR, _DWORD, _BOOL, _DWORD),
        'GetProcessIdOfThread': (_DWORD, _PTR),
        'ResumeThread': (_DWORD, _PTR),
    })
    _security = _bind('advapi32', {
        'OpenProcessToken': (_BOOL, _PTR, _DWORD, _PTR),
        'GetTokenInformation': (_BOOL, _PTR, _DWORD, _PTR, _DWORD, _PTR),
        'GetSidSubAuthorityCount': (ct.POINTER(ct.c_ubyte), _PTR),
        'GetSidSubAuthority': (ct.POINTER(_DWORD), _PTR, _DWORD),
        'ConvertSidToStringSidW': (_BOOL, _PTR, _PTR),
        'ConvertStringSidToSidW': (_BOOL, _WSTR, _PTR),
        'ConvertStringSecurityDescriptorToSecurityDescriptorW': (_BOOL, _WSTR, _DWORD, _PTR, _PTR),
        'GetSecurityDescriptorDacl': (_BOOL, _PTR, _PTR, _PTR, _PTR),
        'GetSecurityInfo': (_DWORD, _PTR, _DWORD, _DWORD, _PTR, _PTR, _PTR, _PTR, _PTR),
        'SetNamedSecurityInfoW': (_DWORD, _WSTR, _DWORD, _DWORD, _PTR, _PTR, _PTR, _PTR),
        'GetAce': (_BOOL, _PTR, _DWORD, _PTR),
        'IsWellKnownSid': (_BOOL, _PTR, _DWORD),
        'EqualSid': (_BOOL, _PTR, _PTR),
        'CheckTokenMembership': (_BOOL, _PTR, _PTR, _PTR),
        'DuplicateToken': (_BOOL, _PTR, _DWORD, _PTR),
    })


def _error():
    return ct.get_last_error()


def _check(result):
    if not result:
        raise ct.WinError(_error())
    return result


def _valid_handle(handle):
    return _check(None if handle in (-1, _INVALID) else handle)


def close_handle(handle: int) -> None:
    if handle and IS_WINDOWS:
        _check(_kernel.CloseHandle(handle))


@contextmanager
def _owned(handle):
    try:
        yield _valid_handle(handle)
    finally:
        if handle not in (-1, _INVALID):
            close_handle(handle)


@contextmanager
def _token(process, access=8):
    handle = _PTR()
    _check(_security.OpenProcessToken(process, access, ct.byref(handle)))
    with _owned(handle.value) as token:
        yield token


def _token_info(token, kind):
    size = _DWORD()
    _security.GetTokenInformation(token, kind, None, 0, ct.byref(size))
    if _error() != 122 or size.value < ct.sizeof(_PTR):
        raise OSError('cannot size token information')
    data = ct.create_string_buffer(size.value)
    _check(_security.GetTokenInformation(token, kind, data, size, ct.byref(size)))
    return data


@contextmanager
def _user_sid(process):
    with _token(process) as token:
        data = _token_info(token, 1)
        yield _check(_PTR.from_buffer(data).value)


def _sid_text(sid):
    result = _PTR()
    _check(_security.ConvertSidToStringSidW(sid, ct.byref(result)))
    try:
        return ct.wstring_at(_check(result.value))
    finally:
        _kernel.LocalFree(result)


def _sid_string(process) -> str:
    with _user_sid(process) as sid:
        return _sid_text(sid)


def format_owner_sid(sid: str | None, current_sid: str | None = None) -> str:
    if sid == 'S-1-5-32-544':
        return r'BUILTIN\Administrators'
    if sid == 'S-1-5-18':
        return r'NT AUTHORITY\SYSTEM'
    if sid and sid == current_sid:
        return f'CURRENT_USER ({sid})'
    return sid or 'unknown'


def windows_process_context() -> dict:
    if not IS_WINDOWS:
        return dict(platform='posix', uid=os.getuid(), elevated=False, admin_owner_risk=False)
    with _token(_kernel.GetCurrentProcess()) as token:
        # Keep each backing buffer alive while dereferencing its embedded SID.
        user, owner = _token_info(token, 1), _token_info(token, 4)
        user_sid = _sid_text(_check(_PTR.from_buffer(user).value))
        owner_sid = _sid_text(_check(_PTR.from_buffer(owner).value))
        elevation, size = _DWORD(), _DWORD()
        _check(_security.GetTokenInformation(token, 20, ct.byref(elevation), 4, ct.byref(size)))
        elevated = bool(elevation.value)
        rid = None
        try:
            label = _token_info(token, 25)
            sid = _check(_PTR.from_buffer(label).value)
            count = _check(_security.GetSidSubAuthorityCount(sid))[0]
            if count:
                rid = _check(_security.GetSidSubAuthority(sid, count - 1))[0]
        except OSError:
            pass
    session = _DWORD()
    known = _kernel.ProcessIdToSessionId(_kernel.GetCurrentProcessId(), ct.byref(session))
    levels = {0x1000: 'Low', 0x2000: 'Medium', 0x3000: 'High', 0x4000: 'System'}
    risk = elevated or (rid is not None and rid >= 0x3000) or owner_sid == 'S-1-5-32-544'
    return dict(platform='windows', elevated=elevated, integrity_level=levels.get(rid, 'Unknown'),
                integrity_rid=rid, token_user_sid=user_sid, token_owner_sid=owner_sid,
                win_session_id=session.value if known else None, admin_owner_risk=risk)


def current_user_id() -> str:
    return _sid_string(_kernel.GetCurrentProcess()) if IS_WINDOWS else str(os.getuid())


def _admin_owner(owner):
    admin = _PTR()
    _check(_security.ConvertStringSidToSidW('S-1-5-32-544', ct.byref(admin)))
    try:
        if not _security.EqualSid(owner, admin):
            return False
        with _token(_kernel.GetCurrentProcess(), 8 | 2) as token:
            elevated, size = _DWORD(), _DWORD()
            _check(_security.GetTokenInformation(token, 20, ct.byref(elevated), 4, ct.byref(size)))
            if not elevated.value:
                return False
            duplicate, member = _PTR(), _BOOL()
            _check(_security.DuplicateToken(token, 2, ct.byref(duplicate)))
            with _owned(duplicate.value) as dup:
                _check(_security.CheckTokenMembership(dup, admin, ct.byref(member)))
                return bool(member.value)
    finally:
        _kernel.LocalFree(admin)


@contextmanager
def _private_attributes(inherit=False):
    sid = current_user_id()
    sddl = f'D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)'
    sd = _PTR()
    _check(_security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(sd), None))
    try:
        yield _SecurityAttributes(ct.sizeof(_SecurityAttributes), sd, inherit)
    finally:
        _kernel.LocalFree(sd)


def _set_private_dacl(path, sa):
    present, acl, defaulted = _BOOL(), _PTR(), _BOOL()
    _check(_security.GetSecurityDescriptorDacl(sa.descriptor, ct.byref(present),
                                               ct.byref(acl), ct.byref(defaulted)))
    if not present.value or not acl.value:
        raise PermissionError('missing private DACL')
    code = _security.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, acl, None)
    if code:
        raise ct.WinError(code)


def _create_file(path, access, *, share=_SHARE_ALL, disposition=_OPEN_EXISTING, flags=_NOFOLLOW, sa=None):
    return _valid_handle(_kernel.CreateFileW(str(path), access, share, sa, disposition, flags, None))


def _file_info(handle, is_dir=None, allow_symlink=False):
    if _kernel.GetFileType(handle) != 1:
        raise PermissionError('expected a disk file')
    info = _FileInfo()
    _check(_kernel.GetFileInformationByHandle(handle, ct.byref(info)))
    if not allow_symlink and info.attributes & _REPARSE:
        raise PermissionError('reparse point refused')
    if is_dir is not None and bool(info.attributes & _DIRECTORY) != is_dir:
        raise PermissionError('unexpected file type')
    return info


def _check_state_acl(acl, user):
    """Validate the pinned state base without rewriting the operator's ACL."""
    if not acl:  # A NULL DACL grants full access.
        raise PermissionError('unsafe state base DACL')
    count = ct.c_uint16.from_address(acl + 4).value  # ACL.AceCount
    for index in range(count):
        ace = _PTR()
        _check(_security.GetAce(acl, index, ct.byref(ace)))
        kind, flags = (ct.c_ubyte * 2).from_address(ace.value)
        if flags & 8 or kind in (1, 6, 10, 12):  # inherit-only or deny
            continue
        if kind != 0:  # Only basic ACCESS_ALLOWED_ACE has this SID layout.
            raise PermissionError('unsupported state base DACL')
        mask = _DWORD.from_address(ace.value + 4).value
        if not mask & ~0xa01200a9:  # generic and file read/execute rights only
            continue
        sid = ace.value + 8
        if not (_security.EqualSid(sid, user) or _security.IsWellKnownSid(sid, 22) or
                _security.IsWellKnownSid(sid, 26) or _security.IsWellKnownSid(sid, 71)):
            # LocalSystem, BUILTIN/Administrators, and OWNER RIGHTS (S-1-3-4; owner already verified)
            raise PermissionError('unsafe state base DACL')


def _verify_handle(handle, is_dir=None, allow_symlink=False, *, state_base=False):
    _file_info(handle, is_dir, allow_symlink)
    owner, acl, sd = _PTR(), _PTR(), _PTR()
    code = _security.GetSecurityInfo(handle, 1, 5 if state_base else 1, ct.byref(owner), None,
                                     ct.byref(acl) if state_base else None, None, ct.byref(sd))
    if code:
        raise ct.WinError(code)
    try:
        with _user_sid(_kernel.GetCurrentProcess()) as user:
            if not owner.value or not (_security.EqualSid(owner, user) or _admin_owner(owner)):
                raise PermissionError('unexpected owner SID')
            if state_base:
                _check_state_acl(acl.value, user)
    finally:
        _kernel.LocalFree(sd)


def is_reparse_point(path) -> bool:
    if not IS_WINDOWS:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    attributes = _kernel.GetFileAttributesW(str(path))
    if attributes == 0xffffffff:
        raise ct.WinError(_error())
    return bool(attributes & _REPARSE)


def verify_owner(path_or_fd, *, is_dir: bool | None = None, allow_group_read: bool = False,
                 allow_symlink: bool = False) -> None:
    fd = isinstance(path_or_fd, int)
    if IS_WINDOWS:
        if fd:
            _verify_handle(msvcrt.get_osfhandle(path_or_fd), is_dir, allow_symlink)
        else:
            with _owned(_create_file(path_or_fd, _READ_CONTROL | _ATTR, flags=_BACKUP | _NOFOLLOW)) as h:
                _verify_handle(h, is_dir, allow_symlink)
        return
    st = os.fstat(path_or_fd) if fd else os.lstat(path_or_fd)
    if stat.S_ISLNK(st.st_mode):
        if not allow_symlink or st.st_uid != os.getuid():
            raise PermissionError('symlink refused')
        st = os.stat(path_or_fd)
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        raise PermissionError('unexpected file type')
    if is_dir is not None and stat.S_ISDIR(st.st_mode) != is_dir:
        raise PermissionError('unexpected file type')
    if st.st_uid != os.getuid() or st.st_mode & (0o022 if allow_group_read else 0o077):
        raise PermissionError('unsafe owner or permissions')


def _to_fd(handle, flags):
    try:
        return msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
    except BaseException:
        close_handle(handle)
        raise


def open_lock_file(path, *, readonly: bool = False, create: bool = True) -> int:
    flags = os.O_RDONLY if readonly else os.O_RDWR
    if not IS_WINDOWS:
        flags |= os.O_NOFOLLOW | os.O_CLOEXEC
        if readonly:
            flags |= os.O_NONBLOCK
        return os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    h = _create_file(path, _READ if readonly else _READ | _WRITE,
                     disposition=_OPEN_ALWAYS if create else _OPEN_EXISTING)
    try:
        _file_info(h, False)
    except BaseException:
        close_handle(h)
        raise
    return _to_fd(h, flags)


def open_persistent_lock_file(path) -> int:
    """Open a recovery sentinel without repairing or truncating an existing file."""
    if IS_WINDOWS:
        with _private_attributes() as sa:
            handle = _create_file(path, _READ | _WRITE | _READ_CONTROL, flags=_NOFOLLOW,
                                  disposition=_OPEN_ALWAYS, sa=ct.byref(sa))
        try:
            _verify_handle(handle, False, state_base=True)
            info = _file_info(handle, False)
            if info.links != 1 or info.size_high or info.size_low:
                raise PermissionError('unsafe persistent lock file')
        except BaseException:
            close_handle(handle)
            raise
        return _to_fd(handle, os.O_RDWR)
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    except FileExistsError:
        fd = os.open(path, flags)
        created = False
    try:
        if created:
            os.fchmod(fd, 0o600)
        verify_owner(fd, is_dir=False)
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size
                or stat.S_IMODE(st.st_mode) != 0o600):
            raise PermissionError('unsafe persistent lock file')
        return fd
    except BaseException:
        os.close(fd)
        raise


def _stream_handle(stream):
    return msvcrt.get_osfhandle(stream if isinstance(stream, int) else stream.fileno())


def lock_file(stream_or_fd, *, exclusive: bool = True, nonblocking: bool = False) -> None:
    if not IS_WINDOWS:
        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(stream_or_fd, flags | (fcntl.LOCK_NB if nonblocking else 0))
        return
    flags = (2 if exclusive else 0) | (1 if nonblocking else 0)
    if not _kernel.LockFileEx(_stream_handle(stream_or_fd), flags, 0, 1, 0, ct.byref(_Overlapped())):
        code = _error()
        if nonblocking and code in (33, 997):
            raise BlockingIOError(errno.EAGAIN, 'lock busy')
        raise ct.WinError(code)


def unlock_file(stream_or_fd) -> None:
    if IS_WINDOWS:
        _check(_kernel.UnlockFileEx(_stream_handle(stream_or_fd), 0, 1, 0, ct.byref(_Overlapped())))
    else:
        fcntl.flock(stream_or_fd, fcntl.LOCK_UN)


def _posix_path(path, allow_alias):
    path = Path(os.fsdecode(path))
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('expected absolute directory without traversal')
    parts = path.parts[1:]
    if allow_alias and parts and parts[0] in ('tmp', 'var', 'etc'):
        path = Path(os.path.realpath('/' + parts[0])).joinpath(*parts[1:])
    return path


def _walk_posix(path, create=False):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open('/', flags)
    created = False
    try:
        for index, part in enumerate(path.parts[1:], 1):
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    created = index == len(path.parts) - 1
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            old, fd = fd, child
            os.close(old)
        return fd, created
    except BaseException:
        os.close(fd)
        raise


_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])', re.I)


def _component(name):
    name = os.fsdecode(name)
    if (name in ('', '.', '..') or any(c in name for c in ('/', '\\', '\0'))
            or _DEVICE.fullmatch(name.split('.')[0].rstrip(' '))):
        raise ValueError('unsafe directory entry')
    if IS_WINDOWS and (name.endswith((' ', '.')) or re.search(r'[<>:"|?*\x00-\x1f]', name)):
        raise ValueError('invalid Windows directory entry')
    return name


def _windows_path(path):
    if not is_local_absolute_path(path):
        raise ValueError('expected local absolute directory without traversal')
    path = PureWindowsPath(path)
    for part in path.parts[1:]:
        _component(part)
    return path


def ensure_private_dir(path: Path) -> Path:
    if not IS_WINDOWS:
        path = _posix_path(path, True)
        if len(path.parts) < 2:
            raise ValueError('private directory cannot be root')
        fd, created = _walk_posix(path, create=True)
        try:
            if created:
                os.fchmod(fd, 0o700)
            st = os.fstat(fd)
            if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
                raise PermissionError('unsafe owner or permissions')
        finally:
            os.close(fd)
        return path
    target = _windows_path(path)
    if len(target.parts) < 2:
        raise ValueError('private directory cannot be root')
    # Deny rename only on the ACL target. Shared ancestors may already be open for delete.
    with _private_attributes() as sa, ExitStack() as stack:
        current = PureWindowsPath(target.anchor)
        for part in target.parts[1:]:
            current /= part
            try:
                if is_reparse_point(current):
                    raise PermissionError('reparse component refused')
            except FileNotFoundError:
                if not _kernel.CreateDirectoryW(str(current), ct.byref(sa)) and _error() != 183:
                    raise ct.WinError(_error())
            access = _ATTR | 1 | (_READ_CONTROL if current == target else 0)
            share = 3 if current == target else _SHARE_ALL
            h = stack.enter_context(_owned(_create_file(current, access, share=share, flags=_NOFOLLOW | _BACKUP)))
            _file_info(h, True)
        _verify_handle(h, True)
        _set_private_dacl(target, sa)
    return Path(target)


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.bridge-')
    try:
        if not IS_WINDOWS:
            os.fchmod(fd, mode)
        with os.fdopen(fd, 'wb', closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        to_close, fd = fd, None
        os.close(to_close)
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                if not IS_WINDOWS or getattr(exc, 'winerror', None) not in (5, 32) or attempt == 5:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def open_anonymous_stdin(payload: bytes) -> BinaryIO:
    """Unlink before writing on POSIX. On Windows deletion follows the last inherited handle."""
    if IS_WINDOWS:
        path = Path(tempfile.gettempdir()) / ('bridge-' + uuid.uuid4().hex)
        with _private_attributes(inherit=True) as sa:
            h = _create_file(path, _READ | _WRITE, share=5, disposition=_CREATE_NEW,
                             flags=0x100 | 0x04000000, sa=ct.byref(sa))
            fd = _to_fd(h, os.O_RDWR)
    else:
        fd, path = tempfile.mkstemp(dir=tempfile.gettempdir())
    try:
        if not IS_WINDOWS:
            os.unlink(path)
            os.fchmod(fd, 0o600)
        stream = os.fdopen(fd, 'rb+')
    except BaseException:
        os.close(fd)
        raise
    try:
        stream.write(payload)
        stream.seek(0)
        if IS_WINDOWS:
            os.set_inheritable(fd, True)
        return stream
    except BaseException:
        stream.close()
        raise


def _final_path(handle):
    size = _kernel.GetFinalPathNameByHandleW(handle, None, 0, 0)
    buf = ct.create_unicode_buffer(_check(size))
    if _check(_kernel.GetFinalPathNameByHandleW(handle, buf, size, 0)) >= size:
        raise OSError('path changed during lookup')
    return buf.value


def _local_mount_point(data):
    # MountPointReparseBuffer offsets are in bytes relative to PathBuffer.
    if len(data) < 16:
        return False
    tag, size, _, offset, length, print_offset, print_length = struct.unpack_from('<I6H', data)
    if (tag != _MOUNT_POINT or 8 + size > len(data) or not length
            or (offset | length | print_offset | print_length) & 1
            or 16 + offset + length > 8 + size or 16 + print_offset + print_length > 8 + size):
        return False
    try:
        target = data[16 + offset:16 + offset + length].decode('utf-16-le')
    except UnicodeDecodeError:
        return False
    return '\0' not in target and bool(re.match(r'^\\\?\?\\[A-Za-z]:\\', target))


def inspect_directory_junction(pin, name, *, for_removal=False):
    """Classify a worktree entry without opening its (possibly missing) target."""
    if not IS_WINDOWS:
        return False
    pin._ensure_open()
    name = _component(name)
    pin._verify_parent()
    path = ntpath.join(pin.final_path, name)
    with _owned(_create_file(path, _ATTR, share=_SHARE_ALL, flags=_NOFOLLOW | _BACKUP)) as handle:
        return _junction_handle_matches(pin, name, handle, for_removal)


def _junction_handle_matches(pin, name, handle, for_removal):
    if _kernel.GetFileType(handle) != 1:
        return False
    final = _final_path(handle)
    if not paths_equal(ntpath.dirname(final), pin.final_path) or not paths_equal(ntpath.basename(final), name):
        return False
    pin._verify_parent()
    info, tag = _FileInfo(), _FileAttributeTagInfo()
    required = _DIRECTORY | _REPARSE
    _check(_kernel.GetFileInformationByHandle(handle, ct.byref(info)))
    if info.attributes & required != required or (for_removal and info.attributes & 1):
        return False
    _check(_kernel.GetFileInformationByHandleEx(handle, 9, ct.byref(tag), ct.sizeof(tag)))
    if (tag.attributes & required != required or tag.reparse_tag != _MOUNT_POINT
            or (for_removal and tag.attributes & 1)):
        return False
    buf, returned = ct.create_string_buffer(16384), _DWORD()
    _check(_kernel.DeviceIoControl(handle, 0x000900A8, None, 0, buf, len(buf), ct.byref(returned), None))
    return returned.value <= len(buf) and _local_mount_point(buf.raw[:returned.value])


def _long_path(path):
    # Expand 8.3 names without resolving away junctions or symlinks before the walk.
    raw = str(path)
    size = _check(_kernel.GetLongPathNameW(raw, None, 0))
    buf = ct.create_unicode_buffer(size)
    if _check(_kernel.GetLongPathNameW(raw, buf, size)) >= size:
        raise OSError('path changed during lookup')
    return _windows_path(buf.value)


def _win_directory_names(handle, max_entries=None):
    # FILE_ID_BOTH_DIR_INFO, FileNameLength at byte 60, FileName at byte 104.
    buf = ct.create_string_buffer(65536)
    names = []
    info_class = 11  # FileIdBothDirectoryRestartInfo
    while True:
        if not _kernel.GetFileInformationByHandleEx(handle, info_class, buf, len(buf)):
            if _error() == 18:  # ERROR_NO_MORE_FILES
                return names
            raise ct.WinError(_error())
        info_class = 10
        pos = 0
        while True:
            step = _DWORD.from_buffer(buf, pos).value
            length = _DWORD.from_buffer(buf, pos + 60).value
            start = pos + 104
            if length % 2 or start + length > len(buf):
                raise OSError('invalid directory record')
            name = buf[start:start + length].decode('utf-16-le', 'surrogatepass')
            if name not in ('.', '..'):
                if max_entries is not None and len(names) >= max_entries:
                    raise OSError('cleanup entry limit exceeded')
                names.append(name)
            if not step:
                break
            pos += step


def _read_windows(handle, limit):
    data = bytearray()
    buf = ct.create_string_buffer(min(limit + 1, 65536))
    count = _DWORD()
    while len(data) <= limit:
        want = min(len(buf), limit + 1 - len(data))
        _check(_kernel.ReadFile(handle, buf, want, ct.byref(count), None))
        if not count.value:
            return bytes(data)
        data.extend(buf[:count.value])
    raise ValueError('oversized file')


class PinnedDir:
    """Own one directory descriptor/handle until close. Names must be single components."""

    def __init__(self, *, fd=None, handle=None, final_path=None, identity=None):
        self.fd, self.handle = fd, handle
        self.final_path, self.identity = final_path, identity

    def __enter__(self) -> PinnedDir:
        self._ensure_open()
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        fd, handle = self.fd, self.handle
        self.fd = self.handle = None
        if fd is not None:
            os.close(fd)
        if handle is not None:
            close_handle(handle)

    def _ensure_open(self):
        if self.fd is None and self.handle is None:
            raise ValueError('closed directory')

    def _verify_parent(self):
        with _owned(_create_file(self.final_path, _ATTR, flags=_BACKUP | _NOFOLLOW)) as current:
            if _file_info(current, True).identity != self.identity:
                raise PermissionError('directory replaced')

    def _open_child(self, name, access, directory, *, backup=False):
        self._verify_parent()
        flags = _NOFOLLOW | (_BACKUP if directory or backup else 0)
        # Hold a deletion target against rename through the final disposition
        # call. Ordinary readers must still allow atomic replacement.
        share = 3 if access & _DELETE else _SHARE_ALL
        child = _create_file(ntpath.join(self.final_path, name), access, share=share, flags=flags)
        try:
            info = _file_info(child, directory)
            final = _final_path(child)
            if not paths_equal(ntpath.dirname(final), self.final_path):
                raise PermissionError('child escaped pinned directory')
            self._verify_parent()
            return child, info, final
        except BaseException:
            close_handle(child)
            raise

    def open_subdir(self, name: str) -> PinnedDir:
        self._ensure_open()
        name = _component(name)
        if IS_WINDOWS:
            child, info, path = self._open_child(name, 1 | _ATTR, True)
            return PinnedDir(handle=child, final_path=path, identity=info.identity)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        return PinnedDir(fd=os.open(name, flags, dir_fd=self.fd))

    def listdir(self, *, max_entries=None) -> list[str]:
        self._ensure_open()
        if IS_WINDOWS:
            return _win_directory_names(self.handle, max_entries)
        if max_entries is None:
            return os.listdir(self.fd)
        names = []
        with os.scandir(self.fd) as entries:
            for entry in entries:
                if len(names) >= max_entries:
                    raise OSError('cleanup entry limit exceeded')
                names.append(entry.name)
        return names

    def lstat(self, name: str) -> os.stat_result:
        self._ensure_open()
        name = _component(name)
        if not IS_WINDOWS:
            return os.lstat(name, dir_fd=self.fd)
        self._verify_parent()
        result = os.lstat(ntpath.join(self.final_path, name))
        self._verify_parent()
        return result

    def read_regular_file(self, name: str, *, max_bytes: int) -> bytes:
        self._ensure_open()
        name = _component(name)
        if not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError('invalid byte limit')
        if IS_WINDOWS:
            h, info, _ = self._open_child(name, _READ, False)
            try:
                if ((info.size_high << 32) | info.size_low) > max_bytes:
                    raise ValueError('oversized file')
                return _read_windows(h, max_bytes)
            finally:
                close_handle(h)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(name, flags, dir_fd=self.fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError('expected regular file')
            if st.st_size > max_bytes:
                raise ValueError('oversized file')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError('oversized file')
            return data
        finally:
            os.close(fd)

    def unbind_directory_junction(self, name: str) -> None:
        """Delete only the verified NTFS junction itself, without opening its target."""
        if not IS_WINDOWS:
            raise OSError('junction removal requires Windows')
        self._ensure_open()
        name = _component(name)
        self._verify_parent()
        path = ntpath.join(self.final_path, name)
        with _owned(_create_file(path, _ATTR | _DELETE, share=3, flags=_NOFOLLOW | _BACKUP)) as h:
            if not _junction_handle_matches(self, name, h, for_removal=True):
                raise PermissionError('expected a writable local directory junction')
            self._verify_parent()
            final = _final_path(h)
            if not paths_equal(ntpath.dirname(final), self.final_path) or not paths_equal(ntpath.basename(final), name):
                raise PermissionError('junction moved')
            _check(_kernel.SetFileInformationByHandle(h, 4, ct.byref(_BOOL(1)), ct.sizeof(_BOOL)))
        try:
            self.lstat(name)
        except FileNotFoundError:
            self._verify_parent()
            return
        raise OSError('junction still present after unbind')

    def remove_tree_entry(self, name: str) -> None:
        # One delay iterator for every descendant, including sharing violations on open.
        self._remove(_component(name), 0, iter((0.05, 0.1, 0.2, 0.4, 0.75)))

    def _remove(self, name, depth, delays):
        self._ensure_open()
        if depth > 32:
            raise OSError('cleanup depth exceeded')
        if IS_WINDOWS:
            h = None
            try:
                while True:
                    try:
                        if h is None:
                            h, info, final = self._open_child(name, _ATTR | _DELETE, None, backup=True)
                        else:
                            self._verify_parent()
                            if (_file_info(h).identity != info.identity or not paths_equal(final, _final_path(h))):
                                raise PermissionError('entry replaced')
                        if info.attributes & _DIRECTORY:
                            with self.open_subdir(name) as child:
                                if child.identity != info.identity:
                                    raise PermissionError('directory replaced')
                                child._empty(depth, delays)
                        self._verify_parent()
                        if not paths_equal(final, _final_path(h)):
                            raise PermissionError('entry moved')
                        _check(_kernel.SetFileInformationByHandle(h, 4, ct.byref(_BOOL(1)), ct.sizeof(_BOOL)))
                        return
                    except OSError as exc:
                        if getattr(exc, 'winerror', None) not in (5, 32, 145):
                            raise
                        delay = next(delays, None)
                        if delay is None:
                            raise
                        time.sleep(delay)
            finally:
                if h is not None:
                    close_handle(h)
        st = self.lstat(name)
        if stat.S_ISLNK(st.st_mode):
            raise PermissionError('symlink refused')
        if stat.S_ISDIR(st.st_mode):
            with self.open_subdir(name) as child:
                if not os.path.samestat(st, os.fstat(child.fd)):
                    raise PermissionError('directory replaced')
                child._empty(depth, delays)
                if not os.path.samestat(st, self.lstat(name)):
                    raise PermissionError('directory replaced')
                os.rmdir(name, dir_fd=self.fd)
        else:
            os.unlink(name, dir_fd=self.fd)

    def _empty(self, depth, delays):
        for name in self.listdir():
            try:
                self._remove(_component(name), depth + 1, delays)
            except FileNotFoundError:
                pass


def open_pinned_dir(path: Path, *, allow_top_level_alias: bool = True,
                    verify_owner_check: bool = False, state_base: bool = False) -> PinnedDir:
    verify_owner_check = verify_owner_check or state_base
    if not IS_WINDOWS:
        fd, _ = _walk_posix(_posix_path(path, allow_top_level_alias))
        try:
            if verify_owner_check:
                verify_owner(fd, is_dir=True, allow_group_read=True)
            if state_base and os.fstat(fd).st_mode & 0o700 != 0o700:
                raise PermissionError('unsafe owner or permissions')
            return PinnedDir(fd=fd)
        except BaseException:
            os.close(fd)
            raise
    path = _windows_path(path)
    if allow_top_level_alias:
        path = _long_path(path)
    current = PureWindowsPath(path.anchor)
    if not path.drive.startswith('\\\\') and is_reparse_point(current):
        raise PermissionError('reparse root refused')
    for part in path.parts[1:]:
        current /= part
        if is_reparse_point(current):
            raise PermissionError('reparse component refused')
    access = 1 | _ATTR | (_READ_CONTROL if verify_owner_check else 0)
    handle = _create_file(path, access, flags=_BACKUP | _NOFOLLOW)
    try:
        info = _file_info(handle, True)
        final = _final_path(handle)
        dos = final
        if final.startswith('\\\\?\\UNC\\'):
            dos = '\\\\' + final[8:]
        elif final.startswith('\\\\?\\'):
            dos = final[4:]
        if not paths_equal(dos, path):
            raise PermissionError('unexpected final directory')
        if verify_owner_check:
            _verify_handle(handle, True, state_base=state_base)
        return PinnedDir(handle=handle, final_path=final, identity=info.identity)
    except BaseException:
        close_handle(handle)
        raise


def open_regular_readonly(base, name: str, *, max_bytes: int) -> bytes:
    """Borrow an existing pin or own a temporary one for this bounded read."""
    if isinstance(base, PinnedDir):
        return base.read_regular_file(name, max_bytes=max_bytes)
    with open_pinned_dir(base) as pin:
        return pin.read_regular_file(name, max_bytes=max_bytes)


class LandingLockContended(OSError):
    """Only a collision at lock directory creation denotes contention."""


def _landing_mkdir(parent, name):
    if not IS_WINDOWS:
        os.mkdir(name, 0o700, dir_fd=parent.fd)
        return
    with _private_attributes() as sa:
        parent._verify_parent()
        _check(_kernel.CreateDirectoryW(ntpath.join(parent.final_path, name), ct.byref(sa)))


@contextmanager
def _landing_dir(parent, name, *, private=False, newly_created=False):
    if IS_WINDOWS:
        parent._verify_parent()
        if is_reparse_point(ntpath.join(parent.final_path, name)):
            raise PermissionError('reparse point refused')
        handle, info, path = parent._open_child(name, 1 | _ATTR | _READ_CONTROL, True)
        with PinnedDir(handle=handle, identity=info.identity, final_path=path) as pin:
            # _open_child checks the pinned directory type, reparse flag and parent identity.
            # Ordinary repository parents need not have a private state DACL or owner.
            if private:
                _verify_handle(handle, True, state_base=True)
            yield pin
    else:
        with parent.open_subdir(name) as pin:
            verify_owner(pin.fd, is_dir=True, allow_group_read=not private)
            if newly_created:
                # A setgid parent can propagate its special bit despite mkdir(0700).
                os.fchmod(pin.fd, 0o700)
            st = os.fstat(pin.fd)
            if private and stat.S_IMODE(st.st_mode) != 0o700:
                raise PermissionError('unsafe landing lock mode')
            pin.identity = (st.st_dev, st.st_ino)
            yield pin


@contextmanager
def landing_lock_parent(main_root, *, create=False):
    """Validate each existing parent even when the next component is missing."""
    with ExitStack() as stack:
        parent = stack.enter_context(open_pinned_dir(main_root, state_base=not IS_WINDOWS))
        for name in ('local', 'locks'):
            if create:
                try:
                    _landing_mkdir(parent, name)
                except FileExistsError:
                    pass
            try:
                parent = stack.enter_context(_landing_dir(parent, name))
            except FileNotFoundError:
                if create:
                    raise
                yield None
                return
        yield parent


def acquire_landing_lock(main_root, lock_name, owner_bytes, temp_name, *, hold=None):
    name, temp = _component(lock_name), _component(temp_name)
    if temp.lower() == 'owner' or not owner_bytes or len(owner_bytes) > 4096:
        raise ValueError('invalid landing owner')
    hold_h = None
    try:
        with landing_lock_parent(main_root, create=True) as locks:
            try:
                _landing_mkdir(locks, name)
            except FileExistsError as exc:
                raise LandingLockContended('landing lock already exists') from exc
            with _landing_dir(locks, name, private=True, newly_created=True) as pin:
                if IS_WINDOWS and hold is not None:
                    # Deny delete sharing before owner publication and throughout host execution.
                    hold_h = _create_file(pin.final_path, 1 | _ATTR | _READ_CONTROL,
                                          share=3, flags=_BACKUP | _NOFOLLOW)
                    _verify_handle(hold_h, True, state_base=True)
                    if (_file_info(hold_h, True).identity != pin.identity
                            or not paths_equal(_final_path(hold_h), pin.final_path)):
                        raise PermissionError('landing lock replaced')
                    locks._verify_parent()
                if IS_WINDOWS:
                    path = ntpath.join(pin.final_path, temp)
                    pin._verify_parent()
                    with _private_attributes() as sa:
                        h = _create_file(path, _WRITE | _READ_CONTROL | _ATTR, share=0,
                                         disposition=_CREATE_NEW, sa=ct.byref(sa))
                    fd = _to_fd(h, os.O_WRONLY)
                else:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
                    fd = os.open(temp, flags, 0o600, dir_fd=pin.fd)
                try:
                    if IS_WINDOWS:
                        _verify_handle(h, False, state_base=True)
                        pin._verify_parent()
                    else:
                        os.fchmod(fd, 0o600)
                    with os.fdopen(fd, 'wb', closefd=False) as stream:
                        stream.write(owner_bytes)
                        stream.flush()
                        os.fsync(fd)
                finally:
                    os.close(fd)
                if IS_WINDOWS:
                    pin._verify_parent()
                    os.rename(path, ntpath.join(pin.final_path, 'owner'))
                    pin._verify_parent()
                else:
                    os.link(temp, 'owner', src_dir_fd=pin.fd, dst_dir_fd=pin.fd, follow_symlinks=False)
                    os.unlink(temp, dir_fd=pin.fd)
                    os.fsync(pin.fd)
                    os.fsync(locks.fd)
                identity = list(pin.identity)

        if hold_h is not None:
            hold.callback(close_handle, hold_h)
        return identity
    except BaseException:
        if hold_h is not None:
            close_handle(hold_h)
        raise


def _landing_file(pin, name, token, links, expected_managed_job_id: str | None = None):
    if IS_WINDOWS:
        h, info, _ = pin._open_child(name, _READ | _READ_CONTROL, False)
        with _owned(h):
            _verify_handle(h, False, state_base=True)
            if info.links != links:
                raise PermissionError('unexpected owner links')
            raw = _read_windows(h, 4096)
            identity = info.identity
    else:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=pin.fd)
        try:
            st = os.fstat(fd)
            verify_owner(fd, is_dir=False)
            if st.st_nlink != links or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > 4096:
                raise PermissionError('unsafe owner file')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                raw = stream.read(4097)
            identity = (st.st_dev, st.st_ino)
        finally:
            os.close(fd)
    lines = raw.decode('utf-8').replace('\r\n', '\n').split('\n')
    if (len(raw) > 4096 or not isinstance(token, str) or not token or any('\r' in line for line in lines)
            or [line for line in lines if line.startswith('owner_token=')] != ['owner_token=' + token]):
        raise PermissionError('landing lock owner mismatch')
    if expected_managed_job_id is not None and (
            [line for line in lines if line.startswith('managed_by=')] != ['managed_by=ai-bridge-mcp'] or
            [line for line in lines if line.startswith('job_id=')] != ['job_id=' + expected_managed_job_id]):
        raise PermissionError('landing lock managed claim mismatch')
    return identity


def _landing_entries(pin, expected_identity, token, temp=None, expected_managed_job_id: str | None = None):
    if expected_identity is not None:
        if not isinstance(expected_identity, (list, tuple)) or len(expected_identity) != 2:
            raise ValueError('invalid landing lock identity')
        try:
            expected = tuple(map(int, expected_identity))
        except (TypeError, OverflowError) as exc:
            raise ValueError('invalid landing lock identity') from exc
        if pin.identity != expected:
            raise PermissionError('landing lock replaced')
    names = set(pin.listdir(max_entries=2))
    if not names:
        return {}
    if not names <= ({'owner', temp} if temp else {'owner'}):
        raise PermissionError('unexpected landing lock contents')
    entries = {name: _landing_file(pin, name, token, len(names), expected_managed_job_id)
               for name in sorted(names)}
    if len(set(entries.values())) != 1:
        raise PermissionError('landing owner files differ')
    return entries


def verify_landing_lock(main_root, lock_name, expected_identity, expected_token,
                        expected_managed_job_id: str | None = None):
    with landing_lock_parent(main_root) as locks:
        if locks is None or expected_identity is None:
            raise PermissionError('missing landing lock or identity')
        with _landing_dir(locks, _component(lock_name), private=True) as pin:
            if not _landing_entries(pin, expected_identity, expected_token,
                                    expected_managed_job_id=expected_managed_job_id):
                raise PermissionError('missing landing lock owner')


def _remove_landing_entry(parent, name, identity, directory):
    """Remove exactly one verified entry. Never descend into a directory."""
    if not IS_WINDOWS:
        st = parent.lstat(name)
        if (st.st_dev, st.st_ino) != identity:
            raise PermissionError('landing entry replaced')
        (os.rmdir if directory else os.unlink)(name, dir_fd=parent.fd)
        os.fsync(parent.fd)
        return
    for attempt in range(6):
        try:
            h, info, path = parent._open_child(name, _DELETE | _ATTR | _READ_CONTROL, directory)
            with _owned(h):
                _verify_handle(h, directory, state_base=True)
                parent._verify_parent()
                if info.identity != identity or not paths_equal(_final_path(h), path):
                    raise PermissionError('landing entry replaced')
                _check(_kernel.SetFileInformationByHandle(h, 4, ct.byref(_BOOL(1)), ct.sizeof(_BOOL)))
                return
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32, 145) or attempt == 5:
                raise
            time.sleep(0.02 * 2 ** attempt)


def release_landing_lock(main_root, lock_name, expected_identity, expected_token, *, origin='held',
                         temp_name=None, owner_unlinked=False, on_before_unlink=None,
                         expected_managed_job_id: str | None = None):
    name = _component(lock_name)
    if origin not in ('held', 'acquiring'):
        raise ValueError('invalid landing lock provenance')
    temp = _component(temp_name) if origin == 'acquiring' and temp_name else None
    with landing_lock_parent(main_root) as locks, ExitStack() as stack:
        try:
            if locks is None:
                raise FileNotFoundError
            pin = stack.enter_context(_landing_dir(locks, name, private=True))
        except FileNotFoundError:
            if owner_unlinked is True or (origin == 'acquiring' and expected_identity is None):
                return
            raise
        if origin == 'held' and expected_identity is None:
            raise ValueError('missing held landing lock identity')
        entries = _landing_entries(pin, expected_identity, expected_token, temp, expected_managed_job_id)
        if entries:
            if on_before_unlink:
                on_before_unlink(list(pin.identity))
            # The durable marker write may have taken time. Recheck the name as
            # well as the pinned contents before removing either publication link.
            with _landing_dir(locks, name, private=True) as current:
                if _landing_entries(current, pin.identity, expected_token, temp, expected_managed_job_id) != entries:
                    raise PermissionError('landing owner changed')
            for leaf, identity in entries.items():
                _remove_landing_entry(pin, leaf, identity, False)
        elif owner_unlinked is not True or expected_identity is None:
            raise PermissionError('unproven empty landing lock')
        if pin.listdir(max_entries=1):
            raise PermissionError('landing lock not empty')
        _remove_landing_entry(locks, name, pin.identity, True)


def find_executable(binary: str, path_str: str) -> str | None:
    """Never search cwd, relative PATH entries, or user-supplied executable extensions."""
    path = ntpath if IS_WINDOWS else os.path
    binary = os.fsdecode(binary)
    if not binary or (path.dirname(binary) and not is_abs_path(binary)):
        return None
    dirs = [''] if is_abs_path(binary) else [
        d for d in path_str.split(';' if IS_WINDOWS else os.pathsep) if is_abs_path(d)]
    extensions = ('.exe', '.cmd', '.bat', '.com')
    suffixes = ('',)
    if IS_WINDOWS and ntpath.splitext(binary)[1].lower() not in extensions:
        suffixes = extensions
    for directory in dirs:
        for suffix in suffixes:
            candidate = path.join(directory, binary + suffix)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _resolve_windows(binary, source):
    if any(c in binary for c in '\0\r\n'):
        raise ValueError('control characters not allowed for Windows batch wrapper')
    if is_abs_path(binary):
        if not ntpath.splitext(binary)[1]:
            return find_executable(binary, '') or binary
        return binary
    found = find_executable(binary, source.get('PATH', ''))
    if not found:
        raise FileNotFoundError(binary)
    return found


def _batch_literal_quotes_allowed(arg):
    if not (arg.startswith('{') and arg.endswith('}')):
        # /, : and # are literal inside the value, after the key and opening quote.
        return ('..' not in arg and '//' not in arg and
                re.fullmatch(r'[a-zA-Z_][\w.-]*="[a-zA-Z0-9][a-zA-Z0-9._/:#-]*"', arg, re.ASCII) is not None)
    # With no escaped quotes/backslashes, cmd sees the same string boundaries as
    # JSON. Valid JSON confines parentheses to strings. Exclude keys as well.
    if re.search(r'\s|\\["\\]|"[^"()]*[()][^"]*":', arg):
        return False
    try:
        return isinstance(json.loads(arg), dict)
    except (ValueError, RecursionError):
        return False


def prepare_windows_command(argv: list[str], env: dict | None = None) -> tuple[list[str] | str, str | None]:
    """Pass native executables directly to CreateProcess.

    Batch wrappers receive one /c command with outer quotes stripped by cmd. Reject
    expansion, operators, control characters and arbitrary quotes even inside quoted
    words. Only key="token" and compact settings objects use backslash quotes
    for the eventual CRT argv parser in a %* forwarding wrapper. Never use
    shell=True. Payloads with arbitrary text belong on stdin.
    """
    args = [os.fsdecode(a) for a in argv] if IS_WINDOWS else list(argv)
    if not IS_WINDOWS:
        return args, None
    source = _win_env(env)
    binary = _resolve_windows(args[0], source)
    if binary.endswith((' ', '.')) or '"' in binary or ':' in ntpath.splitdrive(binary)[1]:
        raise ValueError('invalid Windows executable path')
    if not binary.lower().endswith(('.bat', '.cmd')):
        return list(argv), None
    words = []
    for index, arg in enumerate([binary, *args[1:]]):
        if any(c in arg for c in '\0\r\n'):
            raise ValueError('control characters not allowed for Windows batch wrapper')
        if re.search(r'[%!&|<>^\x00-\x1f]', arg):
            raise ValueError('unsafe Windows batch argument (shell metacharacters)')
        if '"' in arg or (arg.startswith('{') and arg.endswith('}')):
            if not index or not _batch_literal_quotes_allowed(arg):
                raise ValueError('unsafe Windows batch argument (unsupported quoted or JSON argument)')
            words.append(arg.replace('"', '\\"'))
            continue
        # Double trailing backslashes before the closing CRT quote.
        words.append('"' + arg + '\\' * (len(arg) - len(arg.rstrip('\\'))) + '"')
    comspec = source.get('COMSPEC') or ntpath.join(source.get('SYSTEMROOT', r'C:\Windows'), 'System32', 'cmd.exe')
    if (not is_abs_path(comspec) or ntpath.basename(comspec).lower() != 'cmd.exe'
            or re.search(r'["\x00-\x1f]', comspec)):
        raise ValueError('invalid COMSPEC')
    return f'"{comspec}" /d /e:on /v:off /c "' + ' '.join(words) + '"', comspec


def _win_process_identity(handle, pid):
    status = _DWORD()
    _check(_kernel.GetExitCodeProcess(handle, ct.byref(status)))
    if status.value != 259:
        return 'dead', None
    times = (_QWORD * 4)()
    _check(_kernel.GetProcessTimes(handle, *(ct.byref(times, i * 8) for i in range(4))))
    if not times[0]:
        raise OSError('missing creation time')
    return 'alive', dict(pid=pid, pgid=pid, uid=_sid_string(handle), started=f'win:{times[0]}')


def _ps(*args):
    return subprocess.run([shutil.which('ps') or '/bin/ps', *args], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=2,
                          env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})


def process_identity(pid: int) -> tuple[str, dict | None]:
    """Read birth identity without requesting a command line or environment."""
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return 'unknown', None
    try:
        if IS_WINDOWS:
            h = _kernel.OpenProcess(0x1000, False, pid)
            if not h:
                return ('dead' if _error() == 87 else 'unknown'), None
            with _owned(h):
                return _win_process_identity(h, pid)
        result = _ps('-p', str(pid), '-o', 'stat=,uid=,pgid=,lstart=')
        if result.returncode:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return 'dead', None
            return 'unknown', None
        parts = result.stdout.split()
        if len(parts) < 8 or not parts[1].isdigit() or not parts[2].isdigit():
            return 'unknown', None
        if parts[0].startswith('Z'):
            return 'dead', None
        return 'alive', dict(pid=pid, uid=parts[1], pgid=int(parts[2]), started=' '.join(parts[3:]))
    except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired):
        return 'unknown', None


def identity_matches(expected: dict | None, actual: dict | None) -> bool:
    fields = ('pid', 'uid', 'started') if IS_WINDOWS else ('pid', 'uid', 'started', 'pgid')
    return (isinstance(expected, dict) and isinstance(actual, dict)
            and all(expected.get(k) not in (None, '') and type(expected[k]) is type(actual.get(k))
                    and expected[k] == actual[k] for k in fields))


def job_object_name(job_id: str) -> str:
    if not isinstance(job_id, str) or not re.fullmatch('[a-fA-F0-9]{32}', job_id):
        raise ValueError('invalid job id')
    return 'Local\\ai-bridge-mcp-job-' + job_id


def create_job_object(name: str | None = None, *, kill_on_close: bool = True) -> int:
    if not IS_WINDOWS:
        raise OSError('Windows Job Objects unavailable')
    with _private_attributes() as sa:
        ct.set_last_error(0)
        job = _valid_handle(_kernel.CreateJobObjectW(ct.byref(sa), name))
        try:
            if _error() == 183:
                raise FileExistsError('job name already in use')
            limits = _ExtendedLimits()
            if kill_on_close:
                limits.basic.flags = 0x2000
            _check(_kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits)))
            return job
        except BaseException:
            close_handle(job)
            raise


def assign_process_to_job(job_handle: int, proc_handle_or_popen) -> None:
    handle = getattr(proc_handle_or_popen, '_handle', proc_handle_or_popen)
    _check(_kernel.AssignProcessToJobObject(job_handle, int(handle)))


@contextmanager
def _job_handle(job, access):
    if isinstance(job, str):
        h = _kernel.OpenJobObjectW(access, False, job)
        if not h and _error() == 2:
            yield None
        else:
            with _owned(h) as opened:
                yield opened
    else:
        if not job:
            raise OSError('missing job handle')
        yield job


def query_job_object_pids(job_handle_or_name) -> tuple[str, list[int]]:
    if not IS_WINDOWS:
        return 'unknown', []
    try:
        with _job_handle(job_handle_or_name, 4) as h:
            if h is None:
                return 'dead', []
            capacity = 32
            while capacity <= 1048576:
                buf = ct.create_string_buffer(8 + capacity * ct.sizeof(_SIZE))
                if _kernel.QueryInformationJobObject(h, 3, buf, len(buf), None):
                    assigned, count = (_DWORD * 2).from_buffer(buf)
                    if assigned == count <= capacity:
                        pids = list((_SIZE * count).from_buffer(buf, 8))
                        return ('alive' if pids else 'dead'), pids
                elif _error() != 234:
                    break
                capacity *= 2
    except OSError:
        pass
    return 'unknown', []


def terminate_job_object(job_handle_or_name, *, exit_code: int = 1) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        with _job_handle(job_handle_or_name, 8) as job:
            return job is not None and bool(_kernel.TerminateJobObject(job, exit_code))
    except OSError:
        return False


def send_ctrl_break(pid: int) -> bool:
    return bool(IS_WINDOWS and 1 < pid <= 0xffffffff and _kernel.GenerateConsoleCtrlEvent(1, pid))


def process_name_running(name: str) -> bool:
    if not name or '\0' in name:
        return False
    try:
        if not IS_WINDOWS:
            escaped = re.sub(r'([.^$*+?{}\[\]\\|()])', r'\\\1', name)
            return subprocess.run([shutil.which('pgrep') or '/usr/bin/pgrep', '-x', '--', escaped],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        targets = {name.casefold(), name.casefold() + '.exe'}
        with _owned(_kernel.CreateToolhelp32Snapshot(2, 0)) as snapshot:
            entry = _ProcessEntry()
            entry.size = ct.sizeof(entry)
            ok = _kernel.Process32FirstW(snapshot, ct.byref(entry))
            while ok:
                if entry.exe.casefold() in targets:
                    return True
                ok = _kernel.Process32NextW(snapshot, ct.byref(entry))
    except OSError:
        pass
    return False


def _resume_primary_thread(pid):
    """Popen closes the original thread handle. Reopen the suspended primary thread."""
    with _owned(_kernel.CreateToolhelp32Snapshot(4, 0)) as snapshot:
        entry = _ThreadEntry()
        entry.size = ct.sizeof(entry)
        ok = _kernel.Thread32First(snapshot, ct.byref(entry))
        while ok:
            if entry.pid == pid:
                with _owned(_kernel.OpenThread(0x0802, False, entry.tid)) as thread:
                    if _kernel.GetProcessIdOfThread(thread) != pid or _kernel.ResumeThread(thread) != 1:
                        raise OSError('cannot resume isolated process')
                    return
            ok = _kernel.Thread32Next(snapshot, ct.byref(entry))
    raise OSError('missing primary thread')


# A fresh isolated interpreter can safely adjust its own priority in a threaded
# supervisor. Restore the signals Python ignores, then exec in the same session
# and PID without a shell, PATH lookup or Python startup hooks from the workspace.
_NICE_EXEC = """
import os, signal, sys
status = int(sys.argv[1])
os.set_inheritable(status, False)
try:
    os.nice(int(sys.argv[2]))
except PermissionError:
    os.write(status, b'D')
    os._exit(1)
for name in ('SIGPIPE', 'SIGXFZ', 'SIGXFSZ'):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_DFL)
os.write(status, b'R')
try:
    os.execv(sys.argv[3], sys.argv[3:])
except BaseException:
    os.write(status, b'E')
    os._exit(1)
"""


def _isolated_popen(*args, **kwargs):
    """Distinguish constructor failures from later process setup or I/O failures."""
    try:
        return subprocess.Popen(*args, **kwargs)
    except OSError as exc:
        exc.isolated_popen_failed = True
        raise


def _spawn_nice_posix(argv, kwargs, nice, timeout):
    """Don't publish the helper as a CLI until its private exec pipe closes."""
    deadline = time.monotonic() + timeout
    try:
        reader, writer = os.pipe()
    except OSError as exc:
        exc.isolated_popen_failed = True
        raise
    proc = None
    proven_pre_exec = False
    try:
        try:
            kwargs['pass_fds'] = (*kwargs.get('pass_fds', ()), writer)
            proc = _isolated_popen([sys.executable, '-I', '-S', '-c', _NICE_EXEC,
                                    str(writer), str(nice), *argv], **kwargs)
        finally:
            os.close(writer)
        poll = select.poll()
        poll.register(reader, select.POLLIN)

        def read_status():
            if not poll.poll(max(0, int((deadline - time.monotonic()) * 1000))):
                raise TimeoutError('engine startup timed out')
            return os.read(reader, 1)

        # Require readiness *and* close-on-exec EOF. EOF alone also happens
        # when interpreter startup fails. A real engine's exit code is irrelevant.
        first = read_status()
        if first != b'R':
            proven_pre_exec = True
            if first == b'D':
                raise PermissionError('unable to lower engine scheduling priority')
            raise OSError('priority helper failed to execute engine')
        second = read_status()
        if second != b'':
            proven_pre_exec = second == b'E'
            raise OSError('priority helper failed to execute engine')
        return proc
    except BaseException as exc:
        if proc is not None:
            # The new session leader is still our unreaped child. Kill its
            # group before wait so its PGID cannot have been recycled.
            try:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # Darwin can return EPERM for an already-exited group.
                    # Popen.kill checks the unreaped child before signaling.
                    proc.kill()
                finally:
                    proc.wait(timeout=2)
                # A timeout or read error leaves exec ambiguous even after a successful reap.
                if proven_pre_exec and isinstance(exc, OSError):
                    exc.isolated_popen_failed = True
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()
        raise
    finally:
        os.close(reader)


def validate_umask(umask) -> int | None:
    if umask is None:
        return None
    if type(umask) is not int or not 0 <= umask <= 0o777:
        raise ValueError('invalid umask')
    return umask


def spawn_isolated_popen(argv, *, cwd, env, stdin, stdout, stderr, job_name: str | None = None,
                         kill_on_close: bool = True, nice: int = 0, startup_timeout: float = 5,
                         umask: int | None = None, **kwargs) -> tuple[subprocess.Popen, int | None]:
    umask = validate_umask(umask)
    if kwargs.get('shell') or kwargs.get('executable') is not None:
        raise ValueError('isolated commands require direct execution')
    if type(nice) is not int or not 0 <= nice <= 19:
        raise ValueError('invalid priority adjustment')
    kwargs.update(cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, close_fds=True)
    if not IS_WINDOWS:
        kwargs['start_new_session'] = True
        if umask is not None:
            # Popen applies this in the child. The nice helper preserves it across execv.
            kwargs['umask'] = umask
        if nice:
            if not os.path.isabs(sys.executable) or not os.path.isabs(argv[0]):
                raise ValueError('priority adjustment requires absolute executable paths')
            return _spawn_nice_posix(argv, kwargs, nice, startup_timeout), None
        return _isolated_popen(argv, **kwargs), None
    # Resolve once so PATH changes cannot substitute a batch file after validation.
    binary = _resolve_windows(os.fsdecode(argv[0]), _win_env(env))
    command, executable = prepare_windows_command([binary, *argv[1:]], env)
    if executable is None:
        executable = binary
    # CREATE_SUSPENDED closes the descendant-escape window before assignment.
    kwargs['creationflags'] = (kwargs.get('creationflags', 0) | subprocess.CREATE_NEW_PROCESS_GROUP
                               | subprocess.CREATE_NO_WINDOW | 4)
    if nice:
        parent = _check(_kernel.GetPriorityClass(_kernel.GetCurrentProcess()))
        kwargs['creationflags'] |= (subprocess.IDLE_PRIORITY_CLASS if parent == subprocess.IDLE_PRIORITY_CLASS
                                    else subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    try:
        job = create_job_object(job_name, kill_on_close=kill_on_close)
    except OSError as exc:
        exc.isolated_popen_failed = True
        raise
    proc = None
    resuming = False
    try:
        proc = _isolated_popen(command, executable=executable, **kwargs)
        assign_process_to_job(job, proc)
        resuming = True
        _resume_primary_thread(proc.pid)
        return proc, job
    except BaseException as exc:
        try:
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                    if not resuming and isinstance(exc, OSError):
                        exc.isolated_popen_failed = True
                finally:
                    for pipe in (proc.stdin, proc.stdout, proc.stderr):
                        if pipe is not None:
                            pipe.close()
        finally:
            close_handle(job)
        raise


def _wait_tree(probe, duration):
    deadline = time.monotonic() + duration
    while True:
        state = probe()
        remaining = deadline - time.monotonic()
        if state != 'alive' or remaining <= 0:
            return state
        time.sleep(min(0.05, remaining))


def _pause(path):
    if IS_WINDOWS:
        with _owned(_create_file(path, _WRITE, disposition=_OPEN_ALWAYS)) as h:
            _file_info(h, False)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError('invalid pause file')
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)


def _settle(state, probe, notify, terminate, pause, drain, grace):
    if state == 'alive' and pause is not None:
        _pause(pause)
        state = _wait_tree(probe, drain)
    if state == 'alive' and notify is not None:
        notify()
        state = _wait_tree(probe, grace)
    if state == 'alive':
        terminate()
        state = _wait_tree(probe, 2)
    return 'dead' if state == 'dead' else 'unknown'


def _group_members(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return []
    except PermissionError:
        pass
    result = _ps('-A', '-o', 'pid=,pgid=,uid=,stat=')
    if result.returncode or not result.stdout.strip():
        raise OSError('cannot inspect process group')
    members = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 4 or not all(x.isdecimal() for x in fields[:3]):
            raise OSError('invalid process list')
        if int(fields[1]) == pgid and not fields[3].startswith('Z'):
            if fields[2] != current_user_id():
                raise PermissionError('foreign process group member')
            members.append(int(fields[0]))
    return members


def _settle_group(pid, pgid, expected, *timing, allow_orphan_group=False):
    if type(pgid) is not int or pgid <= 1 or pgid == os.getpgrp():
        return 'unknown'
    witnesses = {}

    def remember(members):
        for member in members:
            state, info = process_identity(member)
            if state == 'alive' and info['pgid'] == pgid and info['uid'] == current_user_id():
                witnesses[member] = info

    # The leader may already have been reaped before cancellation. Anchor the
    # first probe to surviving birth identities, never just a numeric group ID.
    initial = _group_members(pgid)
    if initial and pid not in initial:
        if expected is not None and not allow_orphan_group and (
                expected.get('pgid') != pgid or expected.get('uid') != current_user_id()):
            return 'unknown'
        remember(initial)

    def probe():
        members = _group_members(pgid)
        state, actual = process_identity(pid)
        if state == 'alive':
            if (pid not in members or actual['pgid'] != pgid or actual['uid'] != current_user_id()
                    or not identity_matches(expected, actual)):
                return 'unknown'
            # The leader may exit during graceful drain, before SIGTERM.
            remember(members)
            return 'alive'
        if state != 'dead':
            return 'unknown'
        if pid in members:
            # TERM can reap the leader between the group snapshot and ps -p.
            members = _group_members(pgid)
        if not members:
            return 'dead'
        if any(identity_matches(witnesses.get(member), process_identity(member)[1])
               for member in members if member in witnesses):
            return 'alive'
        return 'unknown' if _group_members(pgid) else 'dead'

    def deliver(sig):
        members = _group_members(pgid)
        # Retain birth identities for escalation even if TERM reaps the leader.
        if sig == signal.SIGTERM and pid in members:
            remember(members)
        if probe() != 'alive':
            return
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            for member in members:
                if identity_matches(witnesses.get(member), process_identity(member)[1]):
                    try:
                        os.kill(member, sig)
                    except ProcessLookupError:
                        pass

    return _settle(probe(), probe, lambda: deliver(signal.SIGTERM), lambda: deliver(signal.SIGKILL), *timing)


def _settle_windows(pid, job, expected, pause, drain, grace):
    with ExitStack() as stack:
        h = stack.enter_context(_job_handle(job, 4 | 8)) if job is not None else None
        if job is not None and h is None:
            return 'dead' if process_identity(pid)[0] == 'dead' else 'unknown'
        process = _kernel.OpenProcess(0x1000 | (0 if h else 1), False, pid)
        if process:
            stack.enter_context(_owned(process))
        elif _error() != 87:
            return 'unknown'

        def snapshot():
            state, info = _win_process_identity(process, pid) if process else ('dead', None)
            if state == 'alive' and (not identity_matches(expected, info) or info['uid'] != current_user_id()):
                return 'unknown', False
            if h is not None:
                status, members = query_job_object_pids(h)
                if state == 'alive' and pid not in members:
                    return 'unknown', False
                return status, state == 'dead' and status == 'alive' and bool(members)
            return state, False

        def notify():
            if process and _win_process_identity(process, pid)[0] == 'alive':
                send_ctrl_break(pid)

        def terminate():
            if h:
                terminate_job_object(h)
            elif process:
                _check(_kernel.TerminateProcess(process, 1))

        # Only confirmed survivors of a dead leader can bypass Ctrl+Break and its grace period.
        state, survivors = snapshot()
        return _settle(state, lambda: snapshot()[0], None if survivors and pause is None else notify,
                       terminate, pause, drain, grace)


def settle_process_tree(pid, *, pgid=None, job_handle=None, job_name=None, expected_identity=None,
                        allow_orphan_group=False, graceful_pause_file=None, drain_sec=0.0, grace_sec=3.0) -> str:
    """Verify before signaling and after escalation. Never guess when ownership is ambiguous."""
    if type(pid) is not int or not 1 < pid <= 0xffffffff or pid == os.getpid():
        return 'unknown'
    try:
        state, actual = process_identity(pid)
        if state == 'unknown':
            return 'unknown'
        if expected_identity is None:
            expected_identity = actual
        elif (not isinstance(expected_identity, dict) or expected_identity.get('pid') != pid
              or (state == 'alive' and not identity_matches(expected_identity, actual))):
            return 'unknown'
        timing = (graceful_pause_file, drain_sec, grace_sec)
        if IS_WINDOWS:
            return _settle_windows(pid, job_handle if job_handle is not None else job_name,
                                   expected_identity, *timing)
        return _settle_group(pid, pid if pgid is None else pgid, expected_identity, *timing,
                             allow_orphan_group=allow_orphan_group is True)
    except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired):
        return 'unknown'
