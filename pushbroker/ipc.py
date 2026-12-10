"""Handles and explicit pipe access: Windows named pipes, or Unix-domain sockets on POSIX; imports do not require pywin32."""
import contextlib
import json
import os
import pathlib
import socket
import stat
import struct
import sys
import time
import threading

from .policy import Refused


POSIX = os.name != "nt"
if POSIX:
    # A Unix-domain socket stands in for the named pipe. The folder is the machine folder's push subfolder
    # (TSAR_PUSH_SOCKET_DIR overrides it); the socket file's 0600 mode is the access control the pipe SDDL is.
    _SOCKET_DIR = pathlib.Path(os.environ.get("TSAR_PUSH_SOCKET_DIR") or (
        pathlib.Path.home() / "Library" / "Application Support" / "TSaR" / "machine" / "push" if sys.platform == "darwin"
        else pathlib.Path.home() / ".local" / "share" / "TSaR" / "machine" / "push"))
    BROKER_PIPE = str(_SOCKET_DIR / "broker.sock")
    CLIENT_PIPE = str(_SOCKET_DIR / "client.sock")
else:
    BROKER_PIPE = r"\\.\pipe\TSaRPushBroker"
    CLIENT_PIPE = r"\\.\pipe\TSaRPushClient"
MAX_FRAME = 64 * 1024
# pywin32's win32con does not define these Win32 values, so they are named here.
FILE_READ_ATTRIBUTES = 0x0080
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
SECURITY_IDENTIFICATION = 0x00010000
# What a client asks of a push pipe: SYNCHRONIZE | READ_CONTROL | FILE_READ_DATA | FILE_WRITE_DATA. READ_CONTROL is for reading
# the pipe's owner. The peer ACE grants that plus FILE_READ_ATTRIBUTES, which a Win32 open adds to its own request; never
# FILE_CREATE_PIPE_INSTANCE (0x4), WRITE_DAC, WRITE_OWNER or DELETE.
PIPE_OPEN_RIGHTS = 0x00120003
PEER_PIPE_RIGHTS = PIPE_OPEN_RIGHTS | FILE_READ_ATTRIBUTES


def remaining(deadline):
    # Compared before anything converts it: an integer too large for a float would raise OverflowError in the arithmetic, not refuse.
    if type(deadline) not in (int, float) or not -sys.float_info.max <= deadline <= sys.float_info.max:       # NaN and inf fail the range
        raise Refused("push submit deadline invalid")
    left = deadline - time.monotonic()
    if left <= 0:
        raise Refused("push submit deadline expired")
    return left


# ---- the POSIX side of the transport --------------------------------------------------------------------------------
def _is_socket(handle):
    """Whether this handle is a Unix-domain socket (the POSIX transport) rather than a Windows pipe handle."""
    return isinstance(handle, socket.socket)


def close(handle):
    """Close a pipe or socket handle, whichever this transport gave."""
    if _is_socket(handle):
        handle.close()
    else:
        handle.Close()


def _peer_uid(handle):
    """The uid on the other end of a connected Unix-domain socket: getpeereid on macOS/BSD, SO_PEERCRED on Linux."""
    if hasattr(handle, "getpeereid"):
        return handle.getpeereid()[0]
    if hasattr(socket, "SO_PEERCRED"):
        raw = handle.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.unpack("3i", raw)[1]
    import ctypes       # macOS's libc getpeereid, which this Python does not wrap
    libc = ctypes.CDLL(None, use_errno=True)
    uid, gid = ctypes.c_uint(), ctypes.c_uint()
    if libc.getpeereid(handle.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
        raise Refused(f"push IPC peer credentials unavailable ({ctypes.get_errno()})")
    return uid.value


def _recv_exact(handle, count, deadline, stop=None):
    """Exactly `count` bytes from the socket, or Refused: stopped, past the deadline, or disconnected."""
    value = bytearray()
    while len(value) < count:
        if stop is not None and stop.is_set():
            raise Refused("push IPC bounded timeout or service stopped")
        handle.settimeout(max(0.01, remaining(deadline)) if deadline is not None else 0.5)
        try:
            chunk = handle.recv(count - len(value))
        except socket.timeout:
            if deadline is not None and time.monotonic() >= deadline:
                raise Refused("push IPC bounded deadline expired after possible IO") from None
            continue
        except OSError:
            raise Refused("push IPC disconnected") from None
        if not chunk:
            raise Refused("push IPC disconnected")
        value.extend(chunk)
    return bytes(value)


class _IOPool:
    def __init__(self, start=None):
        self.slots = threading.BoundedSemaphore(16)
        self.lock = threading.Lock()
        self.drains = {}
        self.running = self.failed = False
        self.start = start or (lambda fn: threading.Thread(target=fn, daemon=True,
                                                           name="push-io-drain").start())

    def acquire(self):
        with self.lock:
            if self.failed:
                raise Refused("push IPC drain unavailable")
            if not self.slots.acquire(blocking=False):
                raise Refused("push IPC operation capacity exhausted")

    def retain(self, operation):
        with self.lock:
            self.drains[id(operation)] = operation
            if not self.running and not self.failed:
                self.running = True
                try:
                    self.start(self._reap)
                except Exception:
                    self.failed = True
                    self.running = False

    def drain_once(self):
        with self.lock:
            entries = list(self.drains.items())
        for key, operation in entries:
            status = operation.events.WaitForSingleObject(operation.overlapped.hEvent, 0)
            if status == 0:
                with self.lock:
                    if self.drains.get(key) is operation:
                        operation.release()
                        del self.drains[key]
            elif status != 258:
                raise Refused("push IPC drain completion unavailable")

    def _reap(self):
        try:
            while True:
                self.drain_once()
                with self.lock:
                    if not self.drains:
                        self.running = False
                        return
                time.sleep(.1)
        except Exception:
            with self.lock:
                self.failed = True
                self.running = False


def cancel_io(handle, types):
    """Cancel all pending I/O on this pipe handle from any thread; pywin32 only has per-thread CancelIo."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CancelIoEx.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
    kernel.CancelIoEx.restype = wintypes.BOOL
    if not kernel.CancelIoEx(int(handle), None):
        code = ctypes.get_last_error()
        if code != 1168:  # ERROR_NOT_FOUND: nothing pending, which is cancelled enough
            raise types.error(code, "CancelIoEx", ctypes.FormatError(code))


class _IOOperation:
    def __init__(self, pool, handle, operation, events, types):
        self.pool, self.handle, self.operation, self.events = pool, handle, operation, events
        self.overlapped = types.OVERLAPPED()
        self.overlapped.hEvent = events.CreateEvent(None, True, False, None)

    def release(self):
        self.overlapped.hEvent.Close()
        self.pool.slots.release()

    def cancel(self, types):
        try:
            cancel_io(self.handle, types)
        except types.error:
            pass  # Even ERROR_NOT_FOUND is not completion proof.
        finally:
            try:
                completed = self.events.WaitForSingleObject(self.overlapped.hEvent, 0) == 0
            except Exception:
                completed = False
            if not completed:
                self.pool.retain(self)
        return not completed


_io_pool = _IOPool()


def _overlapped(handle, operation, timeout, stop=None, *, connect=False, deadline=None):
    import win32event
    _, _, files, _, _, types = windows()
    end = deadline
    if end is None and timeout is not None:
        end = time.monotonic() + timeout
    def check():
        if stop is not None and stop.is_set():
            raise Refused("push IPC bounded timeout or service stopped")
        if end is not None and time.monotonic() >= end:
            raise Refused("push IPC bounded deadline expired after possible IO")
    check()
    pool = _io_pool
    pool.acquire()
    try:
        owned = _IOOperation(pool, handle, operation, win32event, types)
    except BaseException:
        pool.slots.release()
        raise
    pending = retained = False
    try:
        check()
        try:
            returned = operation(owned.overlapped)
        except types.error as error:
            if error.winerror not in ((997, 535) if connect else (997,)):
                raise
            returned = error.winerror
        status = returned[0] if isinstance(returned, tuple) else returned
        pending = status == 997
        if connect and status in (0, 535):
            result = 0
        elif status == 0:
            result = (returned[1] if isinstance(returned, tuple) and type(returned[1]) is int else
                      files.GetOverlappedResult(handle, owned.overlapped, False))
        elif pending:
            while True:
                check()
                wait_ms = 100 if end is None else max(1, min(100, int((end - time.monotonic()) * 1000)))
                wait = win32event.WaitForSingleObject(owned.overlapped.hEvent, wait_ms)
                if wait == 0:
                    pending = False
                    result = files.GetOverlappedResult(handle, owned.overlapped, False)
                    break
                if wait != 258:
                    raise Refused("push IPC completion wait unavailable")
        else:
            # Unsupported status cannot establish that native IO has relinquished its buffer.
            pending = True
            raise Refused("push IPC unsupported completion status")
        check()
        return result
    finally:
        if pending:
            retained = owned.cancel(types)
        if not retained:
            owned.release()


def accept(handle, stop):
    """Wait for one client. A Windows pipe keeps the same handle; a POSIX socket listener -> the connected socket,
    which the caller reads and writes from then on."""
    if _is_socket(handle):
        end = time.monotonic() + 3600
        handle.settimeout(1.0)
        while True:
            if stop is not None and stop.is_set():
                raise Refused("push IPC bounded timeout or service stopped")
            if time.monotonic() >= end:
                raise Refused("push IPC bounded deadline expired after possible IO")
            try:
                conn, _ = handle.accept()
                handle.close()                # one client per instance, as the Windows pipe: the caller owns the connection
                return conn
            except socket.timeout:
                continue
            except OSError:
                raise Refused("push IPC accept failed") from None
    pipes = windows()[3]
    _overlapped(handle, lambda ov: pipes.ConnectNamedPipe(handle, ov), 3600, stop, connect=True)


def windows():
    try:
        import win32api
        import win32con
        import win32file
        import win32pipe
        import win32security
        import pywintypes
    except ImportError:
        raise Refused("pywin32 required for protected Windows push services") from None
    return win32api, win32con, win32file, win32pipe, win32security, pywintypes


def sid(account):
    if os.name != "nt":                  # no service accounts: every process is the one user, and its identity is the uid
        return str(os.getuid())
    return windows()[4].ConvertSidToStringSid(windows()[4].LookupAccountName(None, account)[0])


def pipe_sddl(client_sid):
    if not client_sid.startswith("S-1-") or any(c not in "S0123456789-" for c in client_sid):
        raise Refused("pipe peer SID invalid")
    # Include FILE_READ_ATTRIBUTES for Win32 client opens; native A/B 470105 exposed the missing right. Include READ_CONTROL so
    # the client can read the pipe's owner, which is how it identifies the server. Exclude FILE_CREATE_PIPE_INSTANCE 0x4.
    return f"D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;{PEER_PIPE_RIGHTS:#010x};;;{client_sid})"


def attributes(sddl):
    *_, security, types = windows()
    value = types.SECURITY_ATTRIBUTES()
    value.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, 1)
    return value


ADMIN_SIDS = {"S-1-5-18", "S-1-5-32-544",
              "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}
CODE_WRITES = 0x40000000 | 0x10000000 | 0x000D0156
# An existing ancestor (C:\, C:\ProgramData) is nonempty and protected, so its stock create/attribute
# rights cannot swap the install path; only delete, delete-child, DAC, owner and generic writes count.
ANCESTOR_WRITES = 0x40000000 | 0x10000000 | 0x000D0040
ACE_INHERIT_ONLY = 0x08


def _handle_acl(handle, writes=CODE_WRITES, allowed=None, readers=None, skip_inherit_only=False):
    security = windows()[4]
    descriptor = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
    owner = security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    acl = descriptor.GetSecurityDescriptorDacl()
    if owner not in ADMIN_SIDS or acl is None:
        raise Refused("installed executable/runtime owner or DACL invalid")
    allowed = ADMIN_SIDS if allowed is None else allowed
    for i in range(acl.GetAceCount()):
        ace = acl.GetAce(i)
        if ace[0][0] == 1:
            continue  # A plain deny never grants mutation authority.
        if ace[0][0] != 0:
            raise Refused("installed code has unsupported access grant")
        if skip_inherit_only and ace[0][1] & ACE_INHERIT_ONLY:
            continue  # Inherit-only applies to the object's children, never to the object itself (ACE_HEADER).
        principal = security.ConvertSidToStringSid(ace[2])
        if ace[1] & writes and principal not in allowed:
            raise Refused("installed code writable outside administrators")
        if readers is not None and principal not in readers:
            raise Refused("fresh protected directory has unexpected access grant")
    return descriptor


class InstallTree:
    """Hold checked ancestors and exclusively created protected directories until publication."""
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.handles = {}
        self.identities = {}

    def _open(self, path, *, fresh=False, service_sid=None):
        _, con, files, _, _, _ = windows()
        handle = files.CreateFile(str(path), FILE_READ_ATTRIBUTES | con.READ_CONTROL |
            (con.WRITE_DAC if fresh else 0), con.FILE_SHARE_READ | con.FILE_SHARE_WRITE, None,
            con.OPEN_EXISTING, con.FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
        self.handles[path] = handle
        expected = identity(handle)
        self.identities[path] = expected
        self._check(path, fresh=fresh, service_sid=service_sid)
        return handle

    def _check(self, path, *, fresh=False, service_sid=None, readers=None):
        _, con, files, _, _, _ = windows()
        handle = self.handles[path]
        info = files.GetFileInformationByHandle(handle)
        if info[0] & con.FILE_ATTRIBUTE_REPARSE_POINT or not info[0] & con.FILE_ATTRIBUTE_DIRECTORY:
            raise Refused("installation ancestor is not a plain directory")
        if (_final(handle) != os.path.normcase(os.path.normpath(str(path)))
                or identity(handle) != self.identities[path]):
            raise Refused("installation directory handle identity or final path changed")
        allowed = ADMIN_SIDS | ({service_sid} if service_sid else set())
        descriptor = _handle_acl(handle, CODE_WRITES if fresh else ANCESTOR_WRITES,
                                 allowed, (allowed if readers is None else readers) if fresh else None,
                                 skip_inherit_only=not fresh)
        if fresh and not descriptor.GetSecurityDescriptorControl()[0] & 0x1000:
            raise Refused("fresh installation directory DACL is not protected")
        return descriptor

    def __enter__(self):
        try:
            if not self.root.is_absolute() or ".." in self.root.parts:
                raise Refused("installation root must be absolute and canonical")
            if os.path.lexists(self.root):
                raise Refused("installation root already exists; explicit recovery required")
            for path in reversed(self.root.parents):
                self._open(path)
            self.create(self.root)
            return self
        except BaseException:
            self.close()
            raise

    @classmethod
    def adopt(cls, root, service_sids):
        """Hold an EXISTING installation root for an update: checked ancestors, then the root itself, whose only grants beyond
        the administrators are the services' read ones. The caller closes it (contextlib.closing); it never creates the root."""
        tree = cls(root)
        try:
            if not tree.root.is_absolute() or ".." in tree.root.parts:
                raise Refused("installation root must be absolute and canonical")
            for path in (*reversed(tree.root.parents), tree.root):
                tree._open(path)
            tree._check(tree.root, fresh=True, readers=ADMIN_SIDS | set(service_sids))
            return tree
        except BaseException:
            tree.close()
            raise

    def create(self, path, service_sid=None):
        path = pathlib.Path(path)
        if ".." in path.parts or (path != self.root and
                (self.root not in path.parents or path.parent not in self.handles)):
            raise Refused("installation child has no pinned parent")
        extra = f"(A;OICI;FA;;;{service_sid})" if service_sid else ""
        descriptor = attributes("O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)" + extra)
        _, _, files, _, _, types = windows()
        try:
            files.CreateDirectory(str(path), descriptor)
            return self._open(path, fresh=True, service_sid=service_sid)
        except types.error:
            raise Refused("fresh protected installation directory unavailable; no reuse") from None

    def grant_code_read(self, paths, service_sids):
        security = windows()[4]
        extra = "".join(f"(A;OICI;FRFX;;;{principal})" for principal in service_sids)
        descriptor = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)" + extra, 1)
        for path in paths:
            self._check(path, fresh=True)
            security.SetSecurityInfo(self.handles[path], security.SE_FILE_OBJECT,
                security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
                None, None, descriptor.GetSecurityDescriptorDacl(), None)
            observed = self._check(path, fresh=True, readers=ADMIN_SIDS | set(service_sids))
            acl = observed.GetSecurityDescriptorDacl()
            granted = set()
            for i in range(acl.GetAceCount()):
                ace = acl.GetAce(i)
                principal = security.ConvertSidToStringSid(ace[2])
                if principal in service_sids:
                    if ace[0][0] == 1:
                        raise Refused("service code read grant has an unexpected denial")
                    if ace[1] & 0x1200a9 == 0x1200a9:
                        granted.add(principal)
            if granted != set(service_sids):
                raise Refused("service code read grant was not echoed")

    def close(self):
        for handle in reversed(list(self.handles.values())):
            handle.Close()
        self.handles.clear()

    def __exit__(self, *args):
        self.close()


def protected_directory(path, service_sid, tree):
    return tree.create(path, service_sid)


def identity(handle):
    if _is_socket(handle):
        st = os.fstat(handle.fileno())
        return st.st_dev, st.st_ino
    info = windows()[2].GetFileInformationByHandle(handle)
    return info[4], (info[8] << 32) | info[9]


def directory_identity(path):
    if os.name != "nt":
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise Refused("enrollment directory is a reparse point")
        if not stat.S_ISDIR(st.st_mode):
            raise Refused("enrollment directory is not a directory")
        return st.st_dev, st.st_ino
    _, con, files, _, _, _ = windows()
    handle = files.CreateFile(str(path), FILE_READ_ATTRIBUTES, con.FILE_SHARE_READ, None,
                              con.OPEN_EXISTING, con.FILE_FLAG_BACKUP_SEMANTICS |
                              FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        if files.GetFileInformationByHandle(handle)[0] & con.FILE_ATTRIBUTE_REPARSE_POINT:
            raise Refused("enrollment directory is a reparse point")
        return identity(handle)
    finally:
        handle.Close()


def require_protected(path, allowed_sids):
    if os.name != "nt":                 # the owner is the allowed one (or root) and nobody else may write
        st = os.stat(path, follow_symlinks=False)
        allowed = {str(value) for value in allowed_sids} | {str(os.getuid()), "0"}
        if str(st.st_uid) not in allowed or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise Refused("protected runtime owner or DACL invalid")
        return
    security = windows()[4]
    descriptor = security.GetFileSecurity(str(path), security.DACL_SECURITY_INFORMATION |
                                         security.OWNER_SECURITY_INFORMATION)
    allowed = set(allowed_sids) | {"S-1-5-18", "S-1-5-32-544"}
    owner = security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    acl = descriptor.GetSecurityDescriptorDacl()
    if owner not in allowed or acl is None:
        raise Refused("protected runtime owner or DACL invalid")
    for i in range(acl.GetAceCount()):
        ace = acl.GetAce(i)
        if ace[0][0] != 0 or security.ConvertSidToStringSid(ace[2]) not in allowed:
            raise Refused("protected runtime has an unexpected access ACE")


def current_sid():
    if os.name != "nt":
        return str(os.getuid())
    import win32api
    security = windows()[4]
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), security.TOKEN_QUERY)
    try:
        return security.ConvertSidToStringSid(security.GetTokenInformation(token, security.TokenUser)[0])
    finally:
        token.Close()


def require_admin_code(path, *, skip_inherit_only=False):
    """`skip_inherit_only` is for a stock folder that holds an executable (Git's cmd, System32\\OpenSSH): Windows ships it with a
    CREATOR OWNER inherit-only full-control ACE. The code tree stays strict."""
    if os.name != "nt":                 # root's or our own code, and nobody else may write it
        st = os.stat(path, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode):
            raise Refused("installed code reparse point refused")
        if st.st_uid not in (0, os.getuid()) or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise Refused("installed executable/runtime owner or DACL invalid")
        return
    _, con, files, _, _, _ = windows()
    path = pathlib.Path(os.path.abspath(path))
    handle = files.CreateFile(str(path), FILE_READ_ATTRIBUTES | con.READ_CONTROL, con.FILE_SHARE_READ,
        None, con.OPEN_EXISTING, con.FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        if files.GetFileInformationByHandle(handle)[0] & con.FILE_ATTRIBUTE_REPARSE_POINT:
            raise Refused("installed code reparse point refused")
        _handle_acl(handle, skip_inherit_only=skip_inherit_only)
    finally:
        handle.Close()


@contextlib.contextmanager
def bot_lock(path):
    file = pathlib.Path(path).open("a+b")
    try:
        if os.name != "nt":
            import fcntl
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Refused("broker approval bot already has a poller") from None
        else:
            import msvcrt
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise Refused("broker approval bot already has a poller") from None
        yield
    finally:
        file.close()


def _final(handle):
    path = windows()[2].GetFinalPathNameByHandle(handle, 0)
    return os.path.normcase(os.path.normpath(path.removeprefix("\\\\?\\")))


class Source:
    def __init__(self, source, expected, workspace):
        _, con, files, _, _, types = windows()
        self.handles = []
        self.handle = None
        source, workspace = pathlib.Path(source), pathlib.Path(workspace)
        try:
            if not source.is_absolute() or not workspace.is_absolute() or ".." in source.parts:
                raise Refused("capture path must be an enrolled absolute path")
            for path in reversed(source.parents):
                h = files.CreateFile(str(path), FILE_READ_ATTRIBUTES, con.FILE_SHARE_READ, None,
                                     con.OPEN_EXISTING, con.FILE_FLAG_BACKUP_SEMANTICS |
                                     FILE_FLAG_OPEN_REPARSE_POINT, None)
                self.handles.append(h)
                if files.GetFileInformationByHandle(h)[0] & con.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise Refused("capture ancestor is a reparse point")
                if _final(h) != os.path.normcase(os.path.normpath(str(path))):
                    raise Refused("capture ancestor final path mismatch")
                if path == workspace and identity(h) != tuple(expected):
                    raise Refused("enrolled workspace identity changed")
            if workspace not in source.parents:
                raise Refused("capture escaped enrolled workspace")
            self.handle = files.CreateFile(str(source), con.GENERIC_READ, con.FILE_SHARE_READ, None,
                                           con.OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, None)
            self.handles.append(self.handle)
            attrs = files.GetFileInformationByHandle(self.handle)[0]
            if attrs & (con.FILE_ATTRIBUTE_REPARSE_POINT | con.FILE_ATTRIBUTE_DIRECTORY):
                raise Refused("capture source is not a regular file")
            if _final(self.handle) != os.path.normcase(os.path.normpath(str(source))):
                raise Refused("capture final handle path mismatch")
        except types.error as e:
            self.close()
            if e.winerror == 32:
                raise Refused("capture sharing violation; source not reopened") from None
            raise Refused("capture source unavailable or access refused") from None
        except BaseException:
            self.close()
            raise

    def read(self, amount):
        try:
            return windows()[2].ReadFile(self.handle, amount)[1]
        except windows()[5].error as e:
            if e.winerror == 38:
                return b""
            raise Refused("capture read failed") from None

    def close(self):
        for handle in reversed(self.handles):
            handle.Close()
        self.handles = []


def capture(source, destination, directory_id, workspace, *, opener=Source,
            max_bytes=512 * 1024 * 1024, timeout=60, now=time.monotonic):
    started, size = now(), 0
    with contextlib.closing(opener(source, directory_id, workspace)) as opened:
        # Destination is fresh under the broker-only staging directory, never a chair path.
        with pathlib.Path(destination).open("xb") as output:
            while True:
                if now() - started >= timeout:
                    raise Refused("capture bounded timeout")
                data = opened.read(1024 * 1024)
                if not data:
                    break
                size += len(data)
                if size > max_bytes:
                    raise Refused("capture size limit exceeded")
                output.write(data)
            output.flush()
            os.fsync(output.fileno())
    return size


def spawn(argv, cwd, env, stdout, stderr):
    """Assign a suspended Windows process to its kill job before it can spawn SSH."""
    if os.name != "nt":
        import subprocess
        # A new session is the POSIX kill unit: process_job needs no handle, and closing it reaps nothing
        # the group does not already contain.
        return subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=stdout,
                                stderr=stderr, start_new_session=True), None
    import msvcrt
    import subprocess
    import win32api
    import win32process
    import win32event
    _, con, files, _, _, _ = windows()
    startup = win32process.STARTUPINFO()
    startup.dwFlags = con.STARTF_USESTDHANDLES
    nul = files.CreateFile("NUL", con.GENERIC_READ, con.FILE_SHARE_READ | con.FILE_SHARE_WRITE,
                           None, con.OPEN_EXISTING, 0, None)
    output_handles = [msvcrt.get_osfhandle(f.fileno()) for f in (stdout, stderr)]
    inherited = [int(nul)] + output_handles
    for handle in inherited:
        win32api.SetHandleInformation(handle, con.HANDLE_FLAG_INHERIT, con.HANDLE_FLAG_INHERIT)
    startup.hStdInput, startup.hStdOutput, startup.hStdError = inherited
    process = thread = job = None
    try:
        process, thread, _, _ = win32process.CreateProcess(str(argv[0]), subprocess.list2cmdline(argv),
            None, None, True, con.CREATE_SUSPENDED | con.CREATE_NO_WINDOW, env, str(cwd), startup)
        job = process_job(process)
        win32process.ResumeThread(thread)
        class Child:
            def poll(self):
                if win32event.WaitForSingleObject(process, 0) == 258:
                    return None
                return win32process.GetExitCodeProcess(process)

            @property
            def returncode(self):
                return self.poll()

            def kill(self):
                win32api.TerminateProcess(process, 1)

            def wait(self):
                win32event.WaitForSingleObject(process, 10000)
                return self.poll()

            def close(self):
                process.Close()
        return Child(), job
    except BaseException:
        if process is not None:
            win32api.TerminateProcess(process, 1)
            process.Close()
        if job is not None:
            job.Close()
        raise
    finally:
        for handle in output_handles:
            win32api.SetHandleInformation(handle, con.HANDLE_FLAG_INHERIT, 0)
        nul.Close()
        if thread is not None:
            thread.Close()


def process_job(process_handle):
    if os.name != "nt":
        return None               # the child already leads its own session (spawn)
    import win32job
    job = win32job.CreateJobObject(None, "")
    settings = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    settings["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, settings)
    try:
        win32job.AssignProcessToJobObject(job, int(process_handle))
    except BaseException:
        job.Close()
        raise
    return job


def send(handle, body, deadline=None):
    deadline = time.monotonic() + 10 if deadline is None else deadline
    payload = json.dumps(body).encode("utf-8")
    if len(payload) > MAX_FRAME:
        raise Refused("push IPC frame too large")
    packet = struct.pack("!I", len(payload)) + payload
    if _is_socket(handle):
        try:
            handle.settimeout(remaining(deadline))
            handle.sendall(packet)
        except socket.timeout:
            raise Refused("push IPC bounded deadline expired after possible IO") from None
        except OSError:
            raise Refused("push IPC disconnected") from None
        return
    count = _overlapped(handle, lambda ov: windows()[2].WriteFile(handle, packet, ov), remaining(deadline),
                        deadline=deadline)
    if count != len(packet):
        raise Refused("push IPC partial write")


def receive(handle, timeout=10, stop=None, deadline=None, *, wait_idle=False):
    if wait_idle and deadline is not None:
        raise Refused("push IPC idle wait cannot replace a request deadline")
    if not wait_idle and deadline is None:
        deadline = time.monotonic() + timeout
    if _is_socket(handle):
        if wait_idle:
            # Only the authenticated persistent connection waits without a frame deadline.
            first = _recv_exact(handle, 1, None, stop)
            deadline = time.monotonic() + timeout
            header = first + _recv_exact(handle, 3, deadline, stop)
        else:
            header = _recv_exact(handle, 4, deadline, stop)
        size = struct.unpack("!I", header)[0]
        if size > MAX_FRAME:
            raise Refused("push IPC frame too large")
        try:
            return json.loads(_recv_exact(handle, size, deadline, stop))
        except (ValueError, UnicodeError, RecursionError):      # a frame under MAX_FRAME can still nest too deep to parse
            raise Refused("push IPC invalid JSON") from None
    files = windows()[2]
    def read(count):
        value = bytearray()
        while len(value) < count:
            buffer = files.AllocateReadBuffer(count - len(value))
            received = _overlapped(handle, lambda ov: files.ReadFile(handle, buffer, ov), remaining(deadline), stop,
                                   deadline=deadline)
            if not received:
                raise Refused("push IPC disconnected")
            value.extend(bytes(buffer[:received]))
        return bytes(value)
    if wait_idle:
        # Only the authenticated persistent connection waits without a frame deadline.
        buffer = files.AllocateReadBuffer(1)
        received = _overlapped(handle, lambda ov: files.ReadFile(handle, buffer, ov), None, stop)
        if not received:
            raise Refused("push IPC disconnected")
        deadline = time.monotonic() + timeout
        header = bytes(buffer[:received]) + read(3)
    else:
        header = read(4)
    size = struct.unpack("!I", header)[0]
    if size > MAX_FRAME:
        raise Refused("push IPC frame too large")
    try:
        return json.loads(read(size))
    except (ValueError, UnicodeError, RecursionError):      # a frame under MAX_FRAME can still nest too deep to parse
        raise Refused("push IPC invalid JSON") from None


def peer_sid(handle):
    if _is_socket(handle):                 # the POSIX identity is the peer's uid, spelled like sid() spells it
        return str(_peer_uid(handle))
    security = windows()[4]
    security.ImpersonateNamedPipeClient(handle)
    try:
        import win32api
        token = security.OpenThreadToken(win32api.GetCurrentThread(), security.TOKEN_QUERY, True)
        try:
            user = security.GetTokenInformation(token, security.TokenUser)[0]
            return security.ConvertSidToStringSid(user)
        finally:
            token.Close()
    finally:
        security.RevertToSelf()


def pipe_server(path, client_sid):
    if os.name != "nt":
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            mode = os.stat(path).st_mode
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(mode):
                raise Refused("push IPC socket path exists and is not a socket")
            os.unlink(path)               # a stale socket from a broker that ended
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            old = os.umask(0o177)          # the bind's own mode: owner only, never a window for another user
            try:
                server.bind(str(path))
            finally:
                os.umask(old)
            os.chmod(path, 0o600)
            server.listen(1)
        except BaseException:
            server.close()
            raise
        return server
    _, con, _, pipes, _, _ = windows()
    return pipes.CreateNamedPipe(path, pipes.PIPE_ACCESS_DUPLEX | 0x00080000 | con.FILE_FLAG_OVERLAPPED,
        pipes.PIPE_TYPE_BYTE | pipes.PIPE_READMODE_BYTE | pipes.PIPE_WAIT | 0x8,
        1, MAX_FRAME + 4, MAX_FRAME + 4, 1000, attributes(pipe_sddl(client_sid)))


class ConnectStageError(Exception):
    """connect() failed at one named Win32 stage. Carries the stage and the numeric winerror (None when the cause has none),
    never the cause's message, a handle or a token."""
    def __init__(self, stage, cause):
        super().__init__(stage)
        self.stage = stage
        self.winerror = getattr(cause, "winerror", None)


def _stage(stage, call, *args):
    try:
        return call(*args)
    except Refused:
        raise
    except Exception as error:
        raise ConnectStageError(stage, error) from None


def connect(path, expected_sid, deadline=None):
    deadline = time.monotonic() + 10 if deadline is None else deadline
    if os.name != "nt":
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            while True:
                try:
                    sock.connect(path)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if time.monotonic() >= deadline:
                        raise ConnectStageError("wait", TimeoutError()) from None
                    time.sleep(0.05)
                except OSError as error:
                    raise ConnectStageError("open", error) from None
            try:
                owner = str(_peer_uid(sock))
            except Exception as error:
                raise ConnectStageError("owner", error) from None
            if owner != expected_sid:
                raise Refused("push pipe server identity mismatch")
            remaining(deadline)
            return sock
        except BaseException:
            sock.close()
            raise
    _, con, files, pipes, security, _ = windows()
    _stage("wait", pipes.WaitNamedPipe, path, max(1, min(1000, int(remaining(deadline) * 1000))))
    handle = _stage("open", files.CreateFile, path, PIPE_OPEN_RIGHTS, 0, None, con.OPEN_EXISTING,
                    con.SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION | con.FILE_FLAG_OVERLAPPED, None)
    try:
        # The server's identity is the OWNER of the pipe object we just opened: its creator's token supplied it, and a creator
        # without the service SID cannot assign it. Opening the service process instead is denied to this caller (winerror 5).
        owner = _stage("owner", lambda: security.ConvertSidToStringSid(security.GetSecurityInfo(
            handle, security.SE_KERNEL_OBJECT, security.OWNER_SECURITY_INFORMATION).GetSecurityDescriptorOwner()))
        if owner != expected_sid:
            raise Refused("push pipe server identity mismatch")
        remaining(deadline)
        return handle
    except BaseException:
        handle.Close()
        raise
