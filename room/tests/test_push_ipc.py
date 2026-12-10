"""OS security decisions through seams; real service/ACL proof belongs to G2."""
import io
import json
import os
import struct
import pathlib
import re
import tempfile
import types
import unittest
import sys
import threading
import time
from unittest.mock import Mock, patch

from pushbroker import ipc, policy


class NativeError(Exception):
    def __init__(self, code):
        self.winerror = code


class ACLWindows:
    """Fake handle security retains descriptors from creation through grant readback."""
    def __init__(self, fault=None):
        self.fault, self.calls, self.handles, self.created = fault, [], [], {}
        # Like the installed win32con, this has neither FILE_READ_ATTRIBUTES nor FILE_FLAG_OPEN_REPARSE_POINT.
        self.con = types.SimpleNamespace(READ_CONTROL=0x20000, WRITE_DAC=0x40000,
            FILE_SHARE_READ=1, FILE_SHARE_WRITE=2, OPEN_EXISTING=3, FILE_FLAG_BACKUP_SEMANTICS=0x100,
            FILE_ATTRIBUTE_REPARSE_POINT=0x400, FILE_ATTRIBUTE_DIRECTORY=0x800)
        self.security = types.SimpleNamespace(SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION=1,
            DACL_SECURITY_INFORMATION=4, PROTECTED_DACL_SECURITY_INFORMATION=0x80000000,
            GetSecurityInfo=self.security_info, SetSecurityInfo=self.grant,
            ConvertSidToStringSid=lambda sid: sid,
            ConvertStringSecurityDescriptorToSecurityDescriptor=lambda text, revision: self.descriptor(text))
        self.files = types.SimpleNamespace(CreateFile=self.open, CreateDirectory=self.create,
            GetFileInformationByHandle=self.info, GetFinalPathNameByHandle=self.final)
        self.types = types.SimpleNamespace(error=NativeError, SECURITY_ATTRIBUTES=lambda: types.SimpleNamespace())
        self.api = (None, self.con, self.files, None, self.security, self.types)

    @staticmethod
    def descriptor(text=None, *, owner="S-1-5-32-544", aces=None, protected=True):
        if aces is None:
            aces = [((0, 0), 0x10000000, "S-1-5-32-544")]
            if text:
                for entry in text.split("(A;")[1:]:
                    sid = entry.split(";;;")[1].split(")")[0]
                    if sid not in ("SY", "BA"):
                        aces.append(((0, 0), 0x1200a9 if "FRFX" in entry else 0x10000000, sid))
        acl = None if aces is False else types.SimpleNamespace(GetAceCount=lambda: len(aces), GetAce=lambda i: aces[i])
        return types.SimpleNamespace(GetSecurityDescriptorOwner=lambda: owner,
            GetSecurityDescriptorDacl=lambda: acl, GetSecurityDescriptorControl=lambda: (0x1000 if protected else 0, 1))

    def open(self, path, access, share, sa, disposition, flags, template):
        self.calls.append(("open", path, access, share, flags))
        handle = types.SimpleNamespace(path=path, Close=Mock(), index=len(self.handles) + 1, reads=0)
        self.handles.append(handle)
        return handle

    def create(self, path, sa):
        self.calls.append(("create", path, sa.SECURITY_DESCRIPTOR))
        if self.fault == "collision":
            raise NativeError(183)
        self.created[path] = sa.SECURITY_DESCRIPTOR

    def info(self, handle):
        handle.reads += 1
        attrs = 0 if self.fault == "file" else self.con.FILE_ATTRIBUTE_DIRECTORY
        if self.fault == "reparse":
            attrs |= self.con.FILE_ATTRIBUTE_REPARSE_POINT
        index = handle.index + (1 if self.fault == "identity" and handle.reads > 1 else 0)
        return (attrs, 0, 0, 0, 1, 0, 0, 1, 0, index)

    def final(self, handle, flags):
        return handle.path + ("-alias" if self.fault == "final" else "")

    def security_info(self, handle, *args):
        if self.fault == "owner":
            return self.descriptor(owner="untrusted")
        if self.fault == "control":
            return self.descriptor(aces=[((0, 0), 0x40000, "untrusted")])
        if self.fault == "unsupported":
            return self.descriptor(aces=[((5, 0), 1, "untrusted")])
        return self.created.get(handle.path, self.descriptor())

    def grant(self, handle, object_type, flags, owner, group, acl, sacl):
        self.calls.append(("grant", handle, flags))
        aces = [acl.GetAce(i) for i in range(acl.GetAceCount())]
        self.created[handle.path] = self.descriptor(aces=aces)


class Win32Values(unittest.TestCase):
    def test_constants_pywin32_lacks_are_named_with_their_win32_values(self):
        # CreateFile docs: FILE_READ_ATTRIBUTES 0x80; FILE_FLAG_OPEN_REPARSE_POINT 0x00200000;
        # SECURITY_IDENTIFICATION is SecurityIdentification (1) << 16, beside win32con's SECURITY_SQOS_PRESENT 0x100000.
        self.assertEqual((ipc.FILE_READ_ATTRIBUTES, ipc.FILE_FLAG_OPEN_REPARSE_POINT, ipc.SECURITY_IDENTIFICATION),
                         (0x80, 0x200000, 0x10000))


@unittest.skipUnless(os.name == "nt", "Windows ACLs and named-pipe identity, exercised through Win32 fakes")
class AdminACL(unittest.TestCase):
    def test_plain_file_and_directory_pass_but_reparse_refuses(self):
        for fault in ("file", None, "reparse"):
            with self.subTest(fault=fault):
                native = ACLWindows(fault)
                reader = Mock(wraps=native.security.GetSecurityInfo)
                native.security.GetSecurityInfo = reader
                with patch.object(ipc, "windows", return_value=native.api):
                    if fault == "reparse":
                        with self.assertRaisesRegex(policy.Refused, "reparse"):
                            ipc.require_admin_code("code")
                        reader.assert_not_called()
                    else:
                        ipc.require_admin_code("code")
                        reader.assert_called_once()
                native.handles[0].Close.assert_called_once()

    def test_delete_child_write_untrusted_owner_null_and_unsupported_grants_refuse(self):
        cases = [("owner", ACLWindows.descriptor(owner="untrusted")),
                 ("null", ACLWindows.descriptor(aces=False)),
                 ("write", ACLWindows.descriptor(aces=[((0, 0), 0x100, "untrusted")])),
                 ("delete child", ACLWindows.descriptor(aces=[((0, 0), 0x40, "untrusted")])),
                 ("callback", ACLWindows.descriptor(aces=[((9, 0), 1, "untrusted")])),
                 ("object", ACLWindows.descriptor(aces=[((5, 0), 1, "untrusted")]))]
        for label, descriptor in cases:
            with self.subTest(case=label):
                native = ACLWindows()
                native.security.GetSecurityInfo = Mock(return_value=descriptor)
                with patch.object(ipc, "windows", return_value=native.api):
                    with self.assertRaises(policy.Refused):
                        ipc.require_admin_code("code")
                native.handles[0].Close.assert_called_once()

    def test_admin_allow_and_plain_deny_positive_controls(self):
        for aces in ([((0, 0), 0x10000000, "S-1-5-18")],
                     [((1, 0), 0x10000000, "untrusted"), ((0, 0), 1, "untrusted")]):
            native = ACLWindows()
            native.security.GetSecurityInfo = Mock(return_value=ACLWindows.descriptor(aces=aces))
            with patch.object(ipc, "windows", return_value=native.api):
                ipc.require_admin_code("code")
            native.handles[0].Close.assert_called_once()


@unittest.skipUnless(os.name == "nt", "Windows ACLs and named-pipe identity, exercised through Win32 fakes")
class AncestorACL(unittest.TestCase):
    """oc#285: an existing ancestor keeps its stock ACEs; fresh and code directories keep the strict mask."""
    PATH = pathlib.Path("C:/ProgramData")
    USERS, SYSTEM = "S-1-5-32-545", "S-1-5-18"

    def open_ancestor(self, aces, *, fresh=False):
        native = ACLWindows()
        native.security.GetSecurityInfo = Mock(return_value=ACLWindows.descriptor(aces=aces))
        with patch.object(ipc, "windows", return_value=native.api):
            tree = ipc.InstallTree("C:/ProgramData/TSaRPush")
            try:
                tree._open(self.PATH, fresh=fresh)
            finally:
                tree.close()

    def test_stock_ancestor_aces_pass(self):
        # Users: FILE_ADD_FILE|ADD_SUBDIRECTORY (CI) and read, WRITE_ATTRIBUTES/EA inherit-only, as ProgramData ships.
        self.open_ancestor([((0, 0), 0x1f01ff, self.SYSTEM),
                            ((0, 0), 0x1200a9, self.USERS),
                            ((0, 0), 0x6, self.USERS),
                            ((0, 0x08 | 0x03), 0x40000000 | 0x10000000 | 0x10000, self.USERS),
                            ((0, 0x08), 0x100 | 0x10, self.USERS)])

    def test_effective_dangerous_grants_to_a_non_admin_refuse_on_an_ancestor(self):
        for label, mask in (("delete", 0x10000), ("delete child", 0x40), ("write dac", 0x40000),
                            ("write owner", 0x80000), ("generic write", 0x40000000),
                            ("generic all", 0x10000000)):
            with self.subTest(grant=label):
                with self.assertRaisesRegex(policy.Refused, "writable outside administrators"):
                    self.open_ancestor([((0, 0), mask, self.USERS)])

    def test_inherit_only_never_excuses_the_fresh_directory_or_the_code_tree(self):
        inherit_only = [((0, 0x08), 0x10000000, "untrusted")]
        native = ACLWindows()
        native.security.GetSecurityInfo = Mock(return_value=ACLWindows.descriptor(aces=inherit_only))
        with patch.object(ipc, "windows", return_value=native.api):
            with self.assertRaises(policy.Refused):
                ipc.require_admin_code("code")
            with self.assertRaises(policy.Refused):
                ipc.InstallTree("C:/x")._open(self.PATH, fresh=True)

    def test_fresh_write_attributes_and_create_rights_still_refuse(self):
        for mask in (0x100, 0x10, 0x2, 0x4):
            with self.subTest(mask=mask):
                with self.assertRaises(policy.Refused):
                    self.open_ancestor([((0, 0), mask, self.USERS)], fresh=True)

    def test_ancestor_owner_null_dacl_and_unsupported_ace_type_still_refuse(self):
        native = ACLWindows()
        for descriptor in (ACLWindows.descriptor(owner="untrusted"), ACLWindows.descriptor(aces=False),
                           ACLWindows.descriptor(aces=[((5, 0x08), 1, "untrusted")])):
            native.security.GetSecurityInfo = Mock(return_value=descriptor)
            with patch.object(ipc, "windows", return_value=native.api):
                with self.assertRaises(policy.Refused):
                    ipc.InstallTree("C:/x")._open(self.PATH)


@unittest.skipUnless(os.name == "nt", "Windows ACLs and named-pipe identity, exercised through Win32 fakes")
class ExecutableFolderACL(unittest.TestCase):
    """oc#285: Git's cmd and System32\\OpenSSH ship a CREATOR OWNER inherit-only full-control ACE; only the opt-in skips it."""
    USERS, OWNER = "S-1-5-32-545", "S-1-3-0"
    STOCK = [((0, 0), 0x10000000, "S-1-5-32-544"), ((0, 0x08 | 0x03), 0x10000000, OWNER), ((0, 0), 0x1200a9, USERS)]

    def check(self, aces, **options):
        native = ACLWindows()
        native.security.GetSecurityInfo = Mock(return_value=ACLWindows.descriptor(aces=aces))
        with patch.object(ipc, "windows", return_value=native.api):
            ipc.require_admin_code("folder", **options)

    def test_stock_creator_owner_inherit_only_passes_only_when_opted_in(self):
        self.check(self.STOCK, skip_inherit_only=True)
        with self.assertRaisesRegex(policy.Refused, "writable outside administrators"):
            self.check(self.STOCK)

    def test_effective_writes_still_refuse_when_opted_in(self):
        # FILE_ADD_FILE, FILE_ADD_SUBDIRECTORY, FILE_DELETE_CHILD, and an inherited (0x10) effective generic all.
        for label, flags, mask in (("add file", 0, 0x2), ("add subdirectory", 0, 0x4), ("delete child", 0, 0x40),
                                   ("inherited generic all", 0x10, 0x10000000)):
            with self.subTest(grant=label):
                with self.assertRaisesRegex(policy.Refused, "writable outside administrators"):
                    self.check([*self.STOCK, ((0, flags), mask, self.USERS)], skip_inherit_only=True)


@unittest.skipUnless(os.name == "nt", "Windows ACLs on the installation root")
class AdoptRoot(unittest.TestCase):
    """oc#285 Step 5: InstallTree.adopt holds an EXISTING root for an update and never creates, grants or rewrites one."""
    ROOT = "C:/ProgramData/TSaRPush"
    SERVICES = ["S-1-5-80-broker", "S-1-5-80-client"]
    ADMIN = ((0, 0), 0x10000000, "S-1-5-32-544")

    def adopt(self, aces, root=None):
        native = ACLWindows()
        native.security.GetSecurityInfo = Mock(return_value=ACLWindows.descriptor(aces=aces))
        with patch.object(ipc, "windows", return_value=native.api):
            try:
                tree = ipc.InstallTree.adopt(root or self.ROOT, self.SERVICES)
            except policy.Refused:
                self.closed_all(native)
                raise
        return native, tree

    @staticmethod
    def closed_all(native):
        for handle in native.handles:
            handle.Close.assert_called_once()

    def test_root_with_admin_full_control_and_the_two_service_read_grants_is_held_without_any_write(self):
        native, tree = self.adopt([self.ADMIN, *[((0, 0), 0x1200a9, sid) for sid in self.SERVICES]])
        self.assertEqual([call[0] for call in native.calls], ["open"] * len(native.calls))   # no create, no grant
        self.assertIn(pathlib.Path(self.ROOT), tree.handles)
        tree.close()
        self.closed_all(native)

    def test_root_that_lets_a_service_or_anyone_else_write_refuses_and_closes_every_handle(self):
        for label, extra in (("service write", ((0, 0), 0x1f01ff, self.SERVICES[0])),
                             ("user write", ((0, 0), 0x100, "S-1-5-32-545")),
                             ("user read", ((0, 0), 0x1200a9, "S-1-5-32-545"))):
            with self.subTest(case=label), self.assertRaises(policy.Refused):
                self.adopt([self.ADMIN, extra])

    def test_unprotected_root_dacl_refuses(self):
        native = ACLWindows()
        native.security.GetSecurityInfo = Mock(return_value=ACLWindows.descriptor(
            aces=[self.ADMIN, ((0, 0), 0x1200a9, self.SERVICES[0])], protected=False))
        with patch.object(ipc, "windows", return_value=native.api):
            with self.assertRaisesRegex(policy.Refused, "not protected"):
                ipc.InstallTree.adopt(self.ROOT, self.SERVICES)
        self.closed_all(native)

    def test_relative_or_dotdot_root_refuses_before_any_open(self):
        for root in ("relative/TSaRPush", "C:/ProgramData/../TSaRPush"):
            native = ACLWindows()
            with self.subTest(root=root), patch.object(ipc, "windows", return_value=native.api):
                with self.assertRaises(policy.Refused):
                    ipc.InstallTree.adopt(root, self.SERVICES)
            self.assertEqual(native.calls, [])

    def test_children_can_then_be_created_under_the_adopted_root_only(self):
        native, tree = self.adopt([self.ADMIN, *[((0, 0), 0x1200a9, sid) for sid in self.SERVICES]])
        native.security.GetSecurityInfo = native.security_info      # children read back what create() set, as install's do
        with patch.object(ipc, "windows", return_value=native.api):
            tree.create(pathlib.Path(self.ROOT) / "app.new")
            with self.assertRaises(policy.Refused):
                tree.create(pathlib.Path("C:/ProgramData/other"))
        tree.close()


@unittest.skipUnless(os.name == "nt", "kernel32.CancelIoEx is Windows")
class CancelIo(unittest.TestCase):
    """cancel_io calls kernel32.CancelIoEx on the handle with a NULL overlapped (all I/O on it)."""
    def run_cancel(self, returned, last_error=0):
        kernel = types.SimpleNamespace(CancelIoEx=Mock(return_value=returned))
        errors = types.SimpleNamespace(error=lambda code, *rest: NativeError(code))
        with patch("ctypes.WinDLL", return_value=kernel) as dll, \
             patch("ctypes.get_last_error", return_value=last_error):
            ipc.cancel_io(7, errors)
        return dll, kernel

    def test_success_calls_cancelioex_with_the_handle_and_null_overlapped(self):
        dll, kernel = self.run_cancel(1)
        dll.assert_called_once_with("kernel32", use_last_error=True)
        kernel.CancelIoEx.assert_called_once_with(7, None)

    def test_nothing_pending_is_success(self):
        self.run_cancel(0, 1168)

    def test_failure_maps_to_the_handled_error_type(self):
        with self.assertRaises(NativeError) as caught:
            self.run_cancel(0, 6)
        self.assertEqual(caught.exception.winerror, 6)


class OverlappedIO(unittest.TestCase):
    def setUp(self):
        self.clock = [0.0]
        self.handles = []
        self.cancel = Mock()
        self.result = Mock(return_value=3)
        self.events = types.SimpleNamespace(CreateEvent=self.event, WaitForSingleObject=self.wait)
        self.files = types.SimpleNamespace(GetOverlappedResult=self.result)
        self.enterContext(patch.object(ipc, "cancel_io", self.cancel))
        self.pool = ipc._IOPool(start=lambda fn: None)
        self.enterContext(patch.object(ipc, "_io_pool", self.pool))
        self.enterContext(patch.object(ipc, "windows", return_value=(None, None, self.files, None, None,
            types.SimpleNamespace(error=NativeError, OVERLAPPED=lambda: types.SimpleNamespace()))))
        self.enterContext(patch.dict(sys.modules, {"win32event": self.events}))
        self.enterContext(patch.object(ipc.time, "monotonic", side_effect=lambda: self.clock[0]))

    def event(self, *args):
        event = Mock(signaled=False)
        self.handles.append(event)
        return event

    def wait(self, event, milliseconds):
        self.clock[0] += milliseconds / 1000
        return 0 if event.signaled else 258

    def test_connect_immediate_and_early_peer_never_wait_or_read_result(self):
        for status in (0, 535):
            with self.subTest(status=status):
                pipes = types.SimpleNamespace(ConnectNamedPipe=Mock(return_value=status))
                with patch.object(ipc, "windows", return_value=(None, None, self.files, pipes, None,
                    types.SimpleNamespace(error=NativeError, OVERLAPPED=lambda: types.SimpleNamespace()))):
                    ipc.accept("pipe", threading.Event())
                self.handles[-1].Close.assert_called_once()
        self.assertEqual(self.clock[0], 0)
        self.result.assert_not_called()
        self.cancel.assert_not_called()

    def test_pending_return_and_exception_use_kernel_completion(self):
        for raised in (False, True):
            def operation(ov):
                ov.hEvent.signaled = True
                if raised:
                    raise NativeError(997)
                return 997
            self.assertEqual(ipc._overlapped("pipe", operation, 1), 3)
            self.handles[-1].Close.assert_called_once()
        self.assertEqual(self.result.call_count, 2)
        self.assertFalse(self.pool.drains)

    def test_sync_read_valid_count_and_sync_write_count_are_distinct_from_status(self):
        self.assertEqual(ipc._overlapped("pipe", lambda ov: (0, bytearray(9)), 1), 3)
        self.assertEqual(ipc._overlapped("pipe", lambda ov: (0, 7), 1), 7)
        self.assertEqual(self.result.call_count, 1)
        self.assertEqual(self.clock[0], 0)

    def test_timeout_retains_event_operation_and_slot_until_delayed_signal(self):
        operation = Mock(return_value=997)
        self.cancel.side_effect = NativeError(6)  # a failed cancel still keeps the unsignaled operation
        with self.assertRaisesRegex(policy.Refused, "bounded"):
            ipc._overlapped("pipe", operation, .2)
        self.cancel.assert_called_once()
        self.handles[0].Close.assert_not_called()
        retained = next(iter(self.pool.drains.values()))
        self.assertIs(retained.operation, operation)
        self.clock[0] += 2
        self.pool.drain_once()
        self.handles[0].Close.assert_not_called()
        self.handles[0].signaled = True
        self.pool.drain_once()
        self.pool.drain_once()
        self.handles[0].Close.assert_called_once()
        self.assertFalse(self.pool.drains)
        self.result.assert_not_called()

    def test_stop_cancel_completion_is_discarded_and_late_sync_never_succeeds(self):
        stop = threading.Event()
        def pending(ov):
            stop.set()
            return 997
        self.cancel.side_effect = lambda handle, types: setattr(self.handles[-1], "signaled", True)
        with self.assertRaisesRegex(policy.Refused, "stopped"):
            ipc._overlapped("pipe", pending, 1, stop)
        self.handles[-1].Close.assert_called_once()
        self.assertFalse(self.pool.drains)
        def late(ov):
            self.clock[0] += 2
            return (0, 3)
        with self.assertRaisesRegex(policy.Refused, "deadline"):
            ipc._overlapped("pipe", late, 1)
        self.handles[-1].Close.assert_called_once()

    def test_sixteen_pending_slots_refuse_before_seventeenth_io(self):
        for _ in range(16):
            with self.assertRaises(policy.Refused):
                ipc._overlapped("pipe", lambda ov: 997, .01)
        operation = Mock(return_value=0)
        with self.assertRaisesRegex(policy.Refused, "capacity"):
            ipc._overlapped("pipe", operation, 1)
        operation.assert_not_called()
        self.assertEqual(len(self.pool.drains), 16)
        for event in self.handles:
            event.signaled = True
        self.pool.drain_once()
        self.assertEqual(ipc._overlapped("pipe", lambda ov: (0, 2), 1), 2)

    def test_reaper_start_failure_keeps_refs_and_closes_new_admission(self):
        self.pool.start = Mock(side_effect=RuntimeError("thread unavailable"))
        with self.assertRaises(policy.Refused):
            ipc._overlapped("pipe", lambda ov: 997, .01)
        self.assertEqual(len(self.pool.drains), 1)
        self.handles[0].Close.assert_not_called()
        operation = Mock()
        with self.assertRaisesRegex(policy.Refused, "drain unavailable"):
            ipc._overlapped("pipe", operation, 1)
        operation.assert_not_called()

    def test_native_preissue_error_releases_and_unknown_status_never_admits_frame(self):
        with self.assertRaises(NativeError):
            ipc._overlapped("pipe", Mock(side_effect=NativeError(5)), 1)
        self.handles[-1].Close.assert_called_once()
        self.cancel.assert_not_called()
        with self.assertRaisesRegex(policy.Refused, "status"):
            ipc._overlapped("pipe", lambda ov: (234, bytearray(3)), 1)
        self.assertEqual(ipc._overlapped("pipe", lambda ov: (0, 1), 1), 1)

    def test_actual_read_write_adapters_use_completed_byte_counts(self):
        self.files.WriteFile = Mock(return_value=(0, 1))
        with self.assertRaisesRegex(policy.Refused, "partial write"):
            ipc.send("pipe", {}, deadline=1)
        packet_size = len(struct.pack("!I", 2) + b"{}")
        self.files.WriteFile.return_value = (0, packet_size)
        ipc.send("pipe", {}, deadline=1)
        packet = bytearray(struct.pack("!I", 2) + b"{}")
        self.files.AllocateReadBuffer = lambda size: bytearray(size)
        def read(handle, buffer, ov):
            buffer[0] = packet.pop(0)
            return (0, buffer)
        self.files.ReadFile = read
        self.result.return_value = 1
        self.assertEqual(ipc.receive("pipe", deadline=1), {})
        self.assertEqual(self.result.call_count, 6)

    def test_raised_early_connection_checks_stop_and_never_waits(self):
        pipes = types.SimpleNamespace(ConnectNamedPipe=Mock(side_effect=NativeError(535)))
        with patch.object(ipc, "windows", return_value=(None, None, self.files, pipes, None,
            types.SimpleNamespace(error=NativeError, OVERLAPPED=lambda: types.SimpleNamespace()))):
            ipc.accept("pipe", threading.Event())
        self.result.assert_not_called()
        self.assertEqual(self.clock[0], 0)

    def test_idle_read_keeps_one_owned_operation_until_first_byte_then_reads_frame(self):
        packet = bytearray(struct.pack("!I", 2) + b"{}")
        pending = []
        self.files.AllocateReadBuffer = lambda size: bytearray(size)
        def read(handle, buffer, ov):
            if not pending:
                pending.append((buffer, ov))
                self.assertEqual(len(buffer), 1)
                return 997
            size = min(len(buffer), len(packet))
            buffer[:size] = packet[:size]
            del packet[:size]
            return (0, size)
        def wait(event, milliseconds):
            self.clock[0] += milliseconds / 1000
            if self.clock[0] >= 60 and not event.signaled:
                pending[0][0][0] = packet.pop(0)
                event.signaled = True
            return 0 if event.signaled else 258
        self.files.ReadFile = Mock(side_effect=read)
        self.events.WaitForSingleObject = wait
        self.result.return_value = 1
        self.assertEqual(ipc.receive("pipe", timeout=30, stop=threading.Event(), wait_idle=True), {})
        self.assertGreaterEqual(self.clock[0], 60)
        self.assertEqual([len(call.args[1]) for call in self.files.ReadFile.call_args_list], [1, 3, 2])
        self.cancel.assert_not_called()
        self.assertFalse(self.pool.drains)
        for event in self.handles:
            event.Close.assert_called_once()

    def test_idle_frame_partial_header_and_payload_timeout_keep_cancelled_owner(self):
        for prefix in (1, 2, 4, 5):
            with self.subTest(prefix=prefix):
                self.clock[0] = 0
                packet = bytearray((struct.pack("!I", 2) + b"{}")[:prefix])
                self.files.AllocateReadBuffer = lambda size: bytearray(size)
                def read(handle, buffer, ov):
                    if not packet:
                        return 997
                    size = min(len(buffer), len(packet))
                    buffer[:size] = packet[:size]
                    del packet[:size]
                    return (0, size)
                self.files.ReadFile = Mock(side_effect=read)
                with self.assertRaisesRegex(policy.Refused, "deadline"):
                    ipc.receive("pipe", timeout=30, wait_idle=True)
                self.assertGreaterEqual(self.clock[0], 30)
                self.assertLess(self.clock[0], 30.01)
                owned = next(iter(self.pool.drains.values()))
                self.assertIs(owned.handle, "pipe")
                owned.overlapped.hEvent.Close.assert_not_called()
                self.assertEqual(self.files.ReadFile.call_args_list[0].args[1][0], 0)
                owned.overlapped.hEvent.signaled = True
                self.pool.drain_once()
                owned.overlapped.hEvent.Close.assert_called_once()
                self.assertFalse(self.pool.drains)
        self.assertEqual(self.cancel.call_count, 4)

    def test_idle_stop_retains_read_buffer_until_delayed_cancel_completion(self):
        stop = threading.Event()
        self.files.AllocateReadBuffer = lambda size: bytearray(size)
        self.files.ReadFile = Mock(return_value=997)
        def wait(event, milliseconds):
            self.clock[0] += milliseconds / 1000
            if self.clock[0] >= 45:
                stop.set()
            return 0 if event.signaled else 258
        self.events.WaitForSingleObject = wait
        with self.assertRaisesRegex(policy.Refused, "stopped"):
            ipc.receive("pipe", timeout=30, stop=stop, wait_idle=True)
        self.files.ReadFile.assert_called_once()
        self.cancel.assert_called_once()
        self.result.assert_not_called()
        owned = next(iter(self.pool.drains.values()))
        owned.overlapped.hEvent.Close.assert_not_called()
        self.assertEqual(len(self.files.ReadFile.call_args.args[1]), 1)
        owned.overlapped.hEvent.signaled = True
        self.pool.drain_once()
        self.pool.drain_once()
        owned.overlapped.hEvent.Close.assert_called_once()

    def test_idle_completed_zero_and_native_error_are_not_quiet_idle(self):
        self.files.AllocateReadBuffer = lambda size: bytearray(size)
        self.files.ReadFile = Mock(return_value=(0, 0))
        with self.assertRaisesRegex(policy.Refused, "disconnected"):
            ipc.receive("pipe", wait_idle=True)
        for error in (NativeError(109), NativeError(5)):
            self.files.ReadFile.side_effect = error
            with self.assertRaises(NativeError):
                ipc.receive("pipe", wait_idle=True)
        self.cancel.assert_not_called()
        self.assertFalse(self.pool.drains)

    def test_idle_cannot_replace_explicit_request_deadline(self):
        self.files.ReadFile = Mock()
        with self.assertRaisesRegex(policy.Refused, "idle"):
            ipc.receive("pipe", deadline=10, wait_idle=True)
        self.files.ReadFile.assert_not_called()


class Deadlines(unittest.TestCase):
    def test_a_deadline_that_is_not_a_finite_number_refuses_by_name_and_never_overflows(self):
        for bad in (10 ** 400, -(10 ** 400), float("inf"), float("-inf"), float("nan"), True, "5", None):
            with self.subTest(bad=bad), self.assertRaisesRegex(policy.Refused, "^push submit deadline invalid$"):
                ipc.remaining(bad)
        with self.assertRaisesRegex(policy.Refused, "^push submit deadline expired$"):
            ipc.remaining(0)
        self.assertGreater(ipc.remaining(time.monotonic() + 10), 0)


@unittest.skipUnless(os.name == "nt", "Windows ACLs and named-pipe identity, exercised through Win32 fakes")
class ConnectStages(unittest.TestCase):
    """ipc.connect names the Win32 stage that failed and the numeric winerror, never the cause's message, and still closes the handle."""

    SENTINEL = "C:/secret/pipe-detail"
    STAGES = ("wait", "open", "owner")

    def fake(self, fail=None, owner="S-1-5-80-1"):
        def step(stage, value=None):
            def call(*args):
                self.calls.append((stage, args))
                if stage == fail:
                    raise NativeError(5)
                return value
            return call
        self.calls, self.handle = [], Mock()
        descriptor = types.SimpleNamespace(GetSecurityDescriptorOwner=lambda: "owner-sid-object")
        con = types.SimpleNamespace(OPEN_EXISTING=3, SECURITY_SQOS_PRESENT=0x100000, FILE_FLAG_OVERLAPPED=0x40000000)
        pipes = types.SimpleNamespace(WaitNamedPipe=step("wait"))
        files = types.SimpleNamespace(CreateFile=step("open", self.handle))
        security = types.SimpleNamespace(SE_KERNEL_OBJECT=6, OWNER_SECURITY_INFORMATION=1,
            GetSecurityInfo=step("owner", descriptor), ConvertSidToStringSid=lambda sid: owner)
        return patch.multiple(ipc, windows=lambda: (None, con, files, pipes, security, None))

    def connect(self, **kwargs):
        with self.fake(**kwargs):
            return ipc.connect("\\\\.\\pipe\\TSaRPushClient", "S-1-5-80-1", deadline=time.monotonic() + 10)

    def test_each_stage_names_itself_with_the_winerror_and_leaks_nothing_else(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                with self.assertRaises(ipc.ConnectStageError) as raised:
                    self.connect(fail=stage)
                self.assertEqual((raised.exception.stage, raised.exception.winerror, str(raised.exception)), (stage, 5, stage))
                self.assertEqual(self.handle.Close.called, stage == "owner")      # the pipe handle exists only after the open stage

    def test_the_server_is_identified_by_the_owner_of_the_opened_pipe_and_never_by_its_process(self):
        self.assertIs(self.connect(), self.handle)
        self.handle.Close.assert_not_called()
        open_args = dict(self.calls)["open"]
        self.assertEqual((open_args[1], open_args[2]), (ipc.PIPE_OPEN_RIGHTS, 0))          # access, share
        self.assertEqual(ipc.PIPE_OPEN_RIGHTS, 0x00120003)
        self.assertEqual(dict(self.calls)["owner"], (self.handle, 6, 1))                   # this handle, kernel object, OWNER only
        self.assertEqual([stage for stage, _ in self.calls], ["wait", "open", "owner"])

    def test_a_pipe_owned_by_anyone_else_is_a_refusal_not_a_stage_and_closes_the_handle(self):
        for owner in ("S-1-5-18", "S-1-5-21-1-2-3-1001", "S-1-5-80-2"):
            with self.subTest(owner=owner), self.assertRaisesRegex(ipc.Refused, "identity mismatch"):
                self.connect(owner=owner)
            self.handle.Close.assert_called_once()

    def test_an_owner_that_cannot_be_read_is_refused_and_closes_the_handle(self):
        with self.assertRaises(ipc.ConnectStageError) as raised:
            self.connect(fail="owner")
        self.assertEqual(raised.exception.stage, "owner")
        self.handle.Close.assert_called_once()


class Capture(unittest.TestCase):
    def test_frame_fragments_share_one_deadline_not_a_fresh_timeout(self):
        clock = [0.0]
        packet = bytearray(struct.pack("!I", 2) + b"{}")
        def read(handle, buffer, ov):
            buffer[0] = packet.pop(0)
        files = types.SimpleNamespace(AllocateReadBuffer=lambda count: bytearray(count), ReadFile=read)
        bounds = []
        def overlapped(handle, operation, timeout, stop=None, *, deadline=None):
            self.assertEqual(deadline, 10)
            bounds.append(timeout)
            operation(None)
            clock[0] += 3.5
            return 1
        with patch.object(ipc, "windows", return_value=(None, None, files, None, None, None)), \
             patch.object(ipc.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(ipc, "_overlapped", side_effect=overlapped):
            with self.assertRaisesRegex(policy.Refused, "deadline"):
                ipc.receive(None, deadline=10)
        self.assertEqual(bounds, [10, 6.5, 3.0])

    def test_a_frame_nested_too_deep_is_invalid_json_and_the_next_frame_still_reads(self):
        deep = b"[" * 30000 + b"]" * 30000
        self.assertLessEqual(len(deep), ipc.MAX_FRAME)
        try:
            json.loads(deep)
        except RecursionError:
            pass
        else:      # a newer scanner parses it iteratively: nothing under MAX_FRAME can nest too deep any more
            self.skipTest("this interpreter's JSON scanner does not recurse on nested arrays")
        packet = bytearray(struct.pack("!I", len(deep)) + deep + struct.pack("!I", 2) + b"{}")
        def read(handle, buffer, ov):
            buffer[:], packet[:] = packet[:len(buffer)], packet[len(buffer):]
            return len(buffer)
        files = types.SimpleNamespace(AllocateReadBuffer=bytearray, ReadFile=read)
        with patch.object(ipc, "windows", return_value=(None, None, files, None, None, None)), \
             patch.object(ipc, "_overlapped", side_effect=lambda handle, operation, *a, **k: operation(None)):
            with self.assertRaisesRegex(policy.Refused, "^push IPC invalid JSON$"):
                ipc.receive(None)
            self.assertEqual(ipc.receive(None), {})

    def test_copies_the_single_open_handle_and_never_reopens_mutable_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "captured.bundle"
            source = io.BytesIO(b"captured bytes")
            opener = Mock(return_value=source)
            ipc.capture("mutable", target, (1, 2), pathlib.Path(tmp), opener=opener)
            opener.assert_called_once()
            self.assertEqual(target.read_bytes(), b"captured bytes")

    def test_sharing_violation_does_not_retry_and_capture_limits_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            opener = Mock(side_effect=policy.Refused("capture sharing violation"))
            with self.assertRaisesRegex(policy.Refused, "sharing"):
                ipc.capture("mutable", pathlib.Path(tmp) / "x", (1, 2), pathlib.Path(tmp), opener=opener)
            self.assertEqual(opener.call_count, 1)
            with self.assertRaisesRegex(policy.Refused, "size"):
                ipc.capture("mutable", pathlib.Path(tmp) / "y", (1, 2), pathlib.Path(tmp),
                            opener=lambda *a: io.BytesIO(b"123"), max_bytes=2)

    def test_pipe_acl_never_grants_generic_write_or_everyone(self):
        value = ipc.pipe_sddl("S-1-5-80-123")
        self.assertNotIn("GW", value)
        self.assertNotIn("WD)", value)
        self.assertIn("S-1-5-80-123", value)

    def test_pipe_acl_peer_ace_is_exactly_the_open_rights_without_create_instance(self):
        value = ipc.pipe_sddl("S-1-5-80-123")
        self.assertEqual(value, "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x00120083;;;S-1-5-80-123)")
        peer_mask = int(re.search(r"\(A;;(0x[0-9a-f]+);;;S-1-5-80-123\)", value).group(1), 16)
        self.assertTrue(peer_mask & 0x80)       # FILE_READ_ATTRIBUTES, which a Win32 open needs
        self.assertTrue(peer_mask & 0x20000)    # READ_CONTROL, to read the pipe's owner
        self.assertTrue(peer_mask & ipc.PIPE_OPEN_RIGHTS == ipc.PIPE_OPEN_RIGHTS)       # everything the client asks for
        self.assertFalse(peer_mask & (0x4 | 0x40000 | 0x80000 | 0x10000))              # CREATE_PIPE_INSTANCE, WRITE_DAC, WRITE_OWNER, DELETE

    def test_source_accepts_regular_pinned_handle_and_refuses_each_identity_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = pathlib.Path(tmp)
            source = workspace / "_scratch" / "input.bundle"
            con = types.SimpleNamespace(FILE_SHARE_READ=1, OPEN_EXISTING=3,
                FILE_FLAG_BACKUP_SEMANTICS=0x100,
                FILE_ATTRIBUTE_REPARSE_POINT=0x400, FILE_ATTRIBUTE_DIRECTORY=0x800, GENERIC_READ=0x1000)
            for mode, reason in (("ok", None), ("ancestor", "ancestor"), ("final", "final handle"), ("identity", "identity changed")):
                with self.subTest(mode=mode):
                    handles = []
                    class Handle:
                        def __init__(self, path):
                            self.path, self.closed = pathlib.Path(path), False
                            handles.append(self)

                        def Close(self):
                            self.closed = True
                    def info(handle):
                        attrs = con.FILE_ATTRIBUTE_REPARSE_POINT if mode == "ancestor" and handle.path == workspace else 0
                        index = 3 if mode == "identity" and handle.path == workspace else 2
                        return (attrs, 0, 0, 0, 1, 0, 0, 1, 0, index)
                    files = types.SimpleNamespace(CreateFile=lambda path, *a: Handle(path), GetFileInformationByHandle=info)
                    def final(handle):
                        value = workspace / "other" if mode == "final" and handle.path == source else handle.path
                        return os.path.normcase(os.path.normpath(str(value)))
                    with patch.object(ipc, "windows", return_value=(None, con, files, None, None, types.SimpleNamespace(error=OSError))), \
                         patch.object(ipc, "_final", side_effect=final):
                        if reason:
                            with self.assertRaisesRegex(policy.Refused, reason):
                                ipc.Source(source, (1, 2), workspace)
                        else:
                            opened = ipc.Source(source, (1, 2), workspace)
                            opened.close()
                    self.assertTrue(handles)
                    self.assertTrue(all(handle.closed for handle in handles))
                    self.assertLessEqual(sum(handle.path == source for handle in handles), 1)


if __name__ == "__main__":
    unittest.main()
