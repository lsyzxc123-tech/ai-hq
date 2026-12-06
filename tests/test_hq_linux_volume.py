"""Phase 1B-4 Linux 실행 환경: 검증된 로컬 볼륨만 허용 (fail-closed) (Claude, 2026-12-06)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hq_core import queue
from hq_core.queue import Queue

LINUX = os.name != "nt" and os.uname().sysname == "Linux"


@unittest.skipUnless(LINUX, "Linux 전용")
class LinuxVolume(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def fake_mount(self, fstype="ext4", source="/dev/vda", options=("rw", "relatime"), dev=None):
        st = os.stat(self.dir).st_dev if dev is None else dev
        return mock.patch.object(queue, "_mount_of", return_value=(1, st, fstype, source, list(options)))

    def test_real_temp_directory_is_classified(self):
        _, _, fstype, source, options = queue._mount_of(self.dir)
        allowed = fstype in queue.LINUX_LOCAL_FS and source.startswith("/dev/") and "rw" in options
        if allowed:
            self.assertTrue(str(queue._queue_path(self.dir)).endswith("synthetic-queue.sqlite3"))
        else:
            with self.assertRaises(ValueError):
                queue._queue_path(self.dir)

    def test_refuses_network_memory_overlay_and_fuse(self):
        for fstype, source in (("nfs4", "srv:/x"), ("cifs", "//srv/x"), ("tmpfs", "tmpfs"),
                               ("overlay", "overlay"), ("fuse.sshfs", "u@h:/x"), ("btrfs", "/dev/vdb"),
                               ("ext4", "/dev/loop3"), ("ext4", "/dev/nbd0"), ("xfs", "/dev/rbd1")):
            with self.subTest(fstype=fstype), self.fake_mount(fstype, source):
                with self.assertRaises(ValueError):
                    queue._queue_path(self.dir)

    def test_refuses_read_only_and_non_block_source(self):
        with self.fake_mount(options=("ro",)), self.assertRaises(ValueError):
            queue._queue_path(self.dir)
        with self.fake_mount(source="none"), self.assertRaises(ValueError):
            queue._queue_path(self.dir)

    def test_refuses_device_mismatch(self):
        with self.fake_mount(dev=os.makedev(250, 99)), self.assertRaises(ValueError):
            queue._queue_path(self.dir)

    def test_refusal_happens_before_any_file_is_created(self):
        with self.fake_mount("nfs4", "srv:/x"), self.assertRaises(ValueError):
            Queue(self.dir)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_mountinfo_longest_prefix_and_escapes(self):
        table = "\n".join([
            "28 1 254:0 / / rw,relatime - ext4 /dev/vda rw",
            r"40 28 0:50 / /data\040dir rw,relatime - nfs4 srv:/x rw",
            "41 40 254:16 / /data\\040dir/local rw - xfs /dev/vdb rw",
        ])
        with mock.patch.object(Path, "read_text", return_value=table):
            self.assertEqual(queue._mount_of(Path("/data dir/local/q"))[2], "xfs")
            self.assertEqual(queue._mount_of(Path("/data dir/other"))[2], "nfs4")
            self.assertEqual(queue._mount_of(Path("/srv"))[2], "ext4")

    def test_non_utf8_mount_name_elsewhere_is_tolerated(self):
        table = "28 1 254:0 / / rw - ext4 /dev/vda rw\n29 28 0:5 / /m\udcff rw - tmpfs tmpfs rw"
        with mock.patch.object(Path, "read_text", return_value=table):
            self.assertEqual(queue._mount_of(Path("/srv"))[2], "ext4")

    def test_unreadable_mount_table_fails_closed(self):
        with mock.patch.object(Path, "read_text", return_value="garbage line"):
            with self.assertRaises(ValueError):
                queue._mount_of(Path("/srv"))

    def test_symlinked_database_refused(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        (self.dir / "synthetic-queue.sqlite3").symlink_to(Path(other.name) / "x")
        with self.assertRaises(ValueError):
            queue._queue_path(self.dir)


class UnsupportedPlatform(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX 에서만 흉내")
    def test_other_posix_refused(self):
        fake = os.uname_result(("Darwin", "h", "1", "1", "x"))
        with mock.patch.object(os, "uname", return_value=fake), tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                queue._queue_path(d)


if __name__ == "__main__":
    unittest.main()
