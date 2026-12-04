#!/usr/bin/env python3
"""Regression tests for module/mirror.sh (run inside a POSIX shell environment)."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.environ.get("MIRROR_SCRIPT") or os.path.normpath(os.path.join(HERE, "..", "module", "mirror.sh"))

CONSTS = {
    "BASE": "/data/local/Droidspaces/Containers",
    "MPB": "/mnt/Droidspaces",
    "MI": "/proc/self/mountinfo",
    "BLK": "/sys/dev/block",
}

SUMMARY = re.compile(r"小结: 完成 (\d+) 跳过 (\d+) 失败 (\d+)")

OS_UBUNTU = 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04.04 LTS"\nID=ubuntu\nVERSION_CODENAME=noble\n'
OS_DEBIAN = 'NAME="Debian GNU/Linux"\nPRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nID=debian\nVERSION_CODENAME=bookworm\n'

UBU_SOURCES = """Types: deb
# http://archive.ubuntu.com/ubuntu/
URIs: http://archive.ubuntu.com/ubuntu/
Suites: noble noble-updates noble-backports
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

Types: deb
URIs: http://security.ubuntu.com/ubuntu/
Suites: noble-security
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
"""

DEB_SOURCES = """Types: deb
URIs: http://deb.debian.org/debian
Suites: bookworm bookworm-updates
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb
URIs: http://security.debian.org/debian-security
Suites: bookworm-security
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
"""

MIXED_LIST = """# official archive
deb http://archive.ubuntu.com/ubuntu/ noble main restricted universe multiverse
deb http://security.ubuntu.com/ubuntu/ noble-security main restricted
deb [arch=arm64 signed-by=/usr/share/keyrings/kubernetes-apt-keyring.gpg] https://pkgs.k8s.io/core:/stable:/v1.30/deb/ /
deb-src http://archive.ubuntu.com/ubuntu/ noble main
deb http://archive.ubuntu.com/ubuntu/ noble-updates main universe custom-backport
"""

DEDUP_LIST = """deb http://deb.debian.org/debian bookworm main
deb http://security.debian.org/debian-security bookworm-security main
deb-src http://deb.debian.org/debian bookworm main
deb [check-valid-until=no] http://deb.debian.org/debian bookworm main
deb https://vendor.example/debian bookworm main
"""

AMB_SOURCES = """Types: deb
URIs: http://deb.debian.org/debian
Suites: bookworm bookworm-updates
Components: main
Architectures: arm64
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
"""

TRAD_DEBIAN = """deb http://deb.debian.org/debian bookworm main contrib non-free-firmware
deb http://security.debian.org/debian-security bookworm-security main
"""


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mirrortest-")
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        self.base = os.path.join(self.root, "Containers")
        self.mpb = os.path.join(self.root, "mnt", "D")
        self.mi = os.path.join(self.root, "mountinfo")
        self.blk = os.path.join(self.root, "blk")
        for d in (self.base, self.mpb, self.blk):
            os.makedirs(d)
        with open(self.mi, "w") as fh:
            fh.write("1 0 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n")
        self.bindir = os.path.join(self.root, "bin")
        os.makedirs(self.bindir)
        self.curlmark = os.path.join(self.root, "curl-was-called")
        self._write(os.path.join(self.bindir, "curl"),
                    '#!/bin/sh\n: > "${MIRROR_TEST_CURL:-/dev/null}"\nexit 127\n')
        os.chmod(os.path.join(self.bindir, "curl"), 0o755)
        text = self._read(SCRIPT).replace("\r\n", "\n")
        self.prod_text = text
        self.missing_consts = []
        for key, prod in CONSTS.items():
            pat = re.compile(r"(?m)^%s=%s\s*$" % (key, re.escape(prod)))
            if not pat.search(text):
                self.missing_consts.append("%s=%s" % (key, prod))
                continue
            text = pat.sub("%s='%s'" % (key, self.__dict__[{"BASE": "base", "MPB": "mpb", "MI": "mi", "BLK": "blk"}[key]]), text)
        self.script = os.path.join(self.root, "mirror.sh")
        self._write(self.script, text)
        self.ctr = 1

    def test_script_constants_overridable(self):
        self.assertEqual(self.missing_consts, [],
                         "mirror.sh must define these path constants so tests can point them at a fixture: %s"
                         % ", ".join(self.missing_consts))

    def test_no_new_network_policy(self):
        for banned in ("Acquire::ForceIPv4", "losetup", "mount ", "umount"):
            self.assertNotIn(banned, self.prod_text, "mirror.sh must not add network/mount policy: %s" % banned)

    # ---------- helpers ----------
    @staticmethod
    def _read(path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    @staticmethod
    def _write(path, text):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def container(self, name, osr=OS_UBUNTU, files=None, config=None, img=False):
        d = os.path.join(self.base, name)
        os.makedirs(d, exist_ok=True)
        self._write(os.path.join(d, "container.config"), config if config is not None else "name=%s\n" % name)
        if img:
            self._write(os.path.join(d, "rootfs.img"), "\0" * 8)
        if files is not None:
            self._write(os.path.join(d, "rootfs", "etc", "os-release"), osr)
        for rel, content in (files or {}).items():
            self._write(os.path.join(d, "rootfs", rel), content)
        return d

    def mount(self, mp, img, fstype="ext4"):
        """Record a loop mount of *img* at *mp* and create the visible tree."""
        os.makedirs(os.path.join(mp, "etc"), exist_ok=True)
        mm = "7:%d" % self.ctr
        self.ctr += 1
        esc = mp.replace("\\", r"\134").replace(" ", r"\040").replace("\t", r"\011").replace("\n", r"\012")
        with open(self.mi, "a") as fh:
            fh.write("36 1 %s / %s rw,relatime shared:2 - %s /dev/loop%d rw\n" % (mm, esc, fstype, self.ctr))
        ld = os.path.join(self.blk, mm, "loop")
        os.makedirs(ld, exist_ok=True)
        self._write(os.path.join(ld, "backing_file"), img + "\n")
        return mp

    def temp_names(self):
        """Every path in the fixture whose name carries the script's temp marker (file or link)."""
        found = set()
        for dirpath, dirs, files in os.walk(self.root):
            for name in list(dirs) + files:
                if ".dsm-tmp" in name:
                    found.add(os.path.join(dirpath, name))
        return found

    def shim(self, name, body):
        """PATH-injected replacement for a coreutils/toolbox command."""
        path = os.path.join(self.bindir, name)
        self._write(path, body)
        os.chmod(path, 0o755)
        return path

    def fail_command(self, name):
        self.shim(name, '#!/bin/sh\necho "shim: refuse %s $*" >&2\nexit 1\n' % name)

    def call(self, *args):
        env = dict(os.environ, PATH=self.bindir + os.pathsep + os.environ["PATH"],
                   MIRROR_TEST_CURL=self.curlmark)
        before = self.temp_names()
        proc = subprocess.run(["sh", self.script, *args], capture_output=True, text=True,
                              timeout=120, env=env)
        self.assertFalse(os.path.exists(self.curlmark),
                         "mirror.sh reached for curl (network speed test) with MIR=%r" % (args,))
        after = self.temp_names()
        created = sorted(after - before)
        self.assertFalse(created, "temporary files created by this run were left behind: %s" % created)
        gone = sorted(before - after)
        self.assertFalse(gone, "pre-existing temporary paths were removed: %s" % gone)
        return proc

    def counts(self, proc):
        m = SUMMARY.search(proc.stdout)
        self.assertIsNotNone(m, "no summary line in:\n%s" % proc.stdout)
        return tuple(int(x) for x in m.groups())

    def apt(self, root):
        return os.path.join(root, "etc", "apt")

    # ---------- val() / list ----------
    def test_val_handles_crlf(self):
        self.container("crlf", osr=OS_UBUNTU.replace("\n", "\r\n"),
                       files={"etc/apt/sources.list": "deb http://archive.ubuntu.com/ubuntu/ noble main\n"})
        p = self.call("list")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Ubuntu 24.04.04 LTS", p.stdout)
        self.assertIn("noble", p.stdout)

    def test_list_distinguishes_dir_unmounted_img_and_residue(self):
        self.container("dirctr", files={"etc/apt/sources.list": TRAD_DEBIAN})
        self.container("imgctr", img=True)
        os.makedirs(os.path.join(self.base, "broken", "rootfs"))
        p = self.call("list")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("容器总数: 3", p.stdout)
        self.assertIn("未挂载", p.stdout)
        self.assertIn("残留", p.stdout)

    def test_list_missing_base(self):
        shutil.rmtree(self.base)
        p = self.call("list")
        self.assertIn("没找到容器", p.stdout)

    # ---------- src ----------
    def test_src_returns_zero_and_shows_both_files(self):
        r = self.container("s1", files={"etc/apt/sources.list": MIXED_LIST,
                                        "etc/apt/sources.list.d/ubuntu.sources": UBU_SOURCES})
        p = self.call("src", "s1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(os.path.join(r, "rootfs", "etc", "apt", "sources.list"), p.stdout)
        self.assertIn("ubuntu.sources", p.stdout)
        self.assertIn("pkgs.k8s.io", p.stdout)

    def test_src_unknown_container_nonzero(self):
        self.container("s1", files={"etc/apt/sources.list": MIXED_LIST})
        p = self.call("src", "nope")
        self.assertNotEqual(p.returncode, 0)

    def test_src_rejects_unmounted_img(self):
        self.container("s2", img=True)
        p = self.call("src", "s2")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("未挂载", p.stdout)

    # ---------- deb822 ----------
    def test_ubuntu_deb822_only_touches_sources(self):
        d = self.container("u", files={"etc/apt/sources.list.d/ubuntu.sources": UBU_SOURCES})
        p = self.call("mirror", "ustc", "u")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.counts(p), (1, 0, 0))
        r = os.path.join(d, "rootfs")
        txt = self._read(os.path.join(self.apt(r), "sources.list.d", "ubuntu.sources"))
        self.assertIn("URIs: https://mirrors.ustc.edu.cn/ubuntu-ports/", txt)
        self.assertNotIn("URIs: http://archive.ubuntu.com", txt)
        self.assertNotIn("URIs: http://security.ubuntu.com", txt)
        self.assertIn("# http://archive.ubuntu.com/ubuntu/", txt)
        self.assertFalse(os.path.exists(os.path.join(self.apt(r), "sources.list")),
                         "a duplicate sources.list must not be created alongside ubuntu.sources")
        self.assertTrue(os.path.exists(os.path.join(self.apt(r), "sources.list.d", "ubuntu.sources.bak")))

    def test_debian_deb822_supported(self):
        d = self.container("dv", osr=OS_DEBIAN, files={"etc/apt/sources.list.d/debian.sources": DEB_SOURCES})
        p = self.call("mirror", "tuna", "dv")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.counts(p), (1, 0, 0))
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list.d", "debian.sources"))
        self.assertIn("URIs: https://mirrors.tuna.tsinghua.edu.cn/debian/", txt)
        self.assertIn("URIs: https://mirrors.tuna.tsinghua.edu.cn/debian-security/", txt)
        self.assertNotIn("deb.debian.org", txt)
        self.assertFalse(os.path.exists(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")))

    def test_traditional_debian_sources_list(self):
        d = self.container("dt", osr=OS_DEBIAN, files={"etc/apt/sources.list": TRAD_DEBIAN})
        p = self.call("mirror", "ali", "dt")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
        self.assertIn("deb https://mirrors.aliyun.com/debian/ bookworm main contrib non-free-firmware", txt)
        self.assertIn("deb https://mirrors.aliyun.com/debian-security/ bookworm-security main", txt)
        self.assertNotIn("deb.debian.org", txt)

    def test_traditional_ubuntu_sources_list(self):
        d = self.container("ut", files={"etc/apt/sources.list": MIXED_LIST})
        p = self.call("mirror", "huawei", "ut")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
        self.assertIn("deb https://repo.huaweicloud.com/ubuntu-ports/ noble main restricted universe multiverse", txt)

    def test_non_target_content_preserved(self):
        d = self.container("mix", files={"etc/apt/sources.list": MIXED_LIST})
        p = self.call("mirror", "ustc", "mix")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
        self.assertIn("deb [arch=arm64 signed-by=/usr/share/keyrings/kubernetes-apt-keyring.gpg] "
                      "https://pkgs.k8s.io/core:/stable:/v1.30/deb/ /\n", txt)
        self.assertIn("# official archive\n", txt)
        self.assertIn("deb-src https://mirrors.ustc.edu.cn/ubuntu-ports/ noble main\n", txt)
        self.assertIn("noble-updates main universe custom-backport\n", txt)
        self.assertEqual(len(re.findall(r"https?://", txt)), 5)

    def test_no_official_lines_appends_once_then_idempotent(self):
        d = self.container("app", files={"etc/apt/sources.list": "deb [trusted=yes] https://extras.example.org/apt ./\n"})
        for i in (1, 2):
            p = self.call("mirror", "ustc", "app")
            self.assertEqual(p.returncode, 0, p.stderr)
            txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
            self.assertIn("https://extras.example.org/apt", txt)
            self.assertEqual(txt.count("deb https://mirrors.ustc.edu.cn/ubuntu-ports/ "), 4,
                             "official block duplicated on run %d" % i)
            self.assertIn("noble main restricted universe multiverse", txt,
                          "appended official line lost its components")

    def test_unsupported_distro_skipped(self):
        d = self.container("al", osr='ID=alpine\nVERSION_CODENAME=\nPRETTY_NAME="Alpine"\n',
                           files={"etc/apt/sources.list": ""})
        p = self.call("mirror", "ustc", "al")
        self.assertEqual(self.counts(p), (0, 1, 0))

    # ---------- write failure injection ----------
    def test_backup_failure_leaves_file_untouched(self):
        d = self.container("bakfail", files={"etc/apt/sources.list": MIXED_LIST})
        s = os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")
        os.makedirs(s + ".bak")
        p = self.call("mirror", "ustc", "bakfail")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p)[2], 1)
        self.assertEqual(self._read(s), MIXED_LIST)
        self.assertNotIn("已写入", p.stdout)

    def test_temp_file_failure_leaves_file_untouched(self):
        d = self.container("tmpfail", files={"etc/apt/sources.list": MIXED_LIST})
        s = os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")
        self.fail_command("mktemp")
        p = self.call("mirror", "ustc", "tmpfail")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p)[2], 1)
        self.assertEqual(self._read(s), MIXED_LIST)
        self.assertFalse(os.path.exists(s + ".bak"))
        self.assertNotIn("已写入", p.stdout)

    def test_destination_not_creatable(self):
        d = os.path.join(self.base, "nowrite")
        os.makedirs(os.path.join(d, "rootfs", "etc", "apt", "sources.list"))
        self._write(os.path.join(d, "container.config"), "name=nowrite\n")
        self._write(os.path.join(d, "rootfs", "etc", "os-release"), OS_UBUNTU)
        p = self.call("mirror", "ustc", "nowrite")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p)[2], 1)
        self.assertNotIn("已写入", p.stdout)

    # ---------- img rootfs identity ----------
    def test_img_verified_mount_used(self):
        d = self.container("img", img=True)
        mp = self.mount(os.path.join(self.mpb, "img"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "img")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.counts(p), (1, 0, 0))
        txt = self._read(os.path.join(mp, "etc", "apt", "sources.list"))
        self.assertIn("https://mirrors.ustc.edu.cn/ubuntu-ports/", txt)
        self.assertFalse(os.path.exists(os.path.join(d, "rootfs")))

    def test_img_wrong_backing_file_rejected(self):
        a = self.container("aa", img=True)
        b = self.container("bb", img=True)
        mp = self.mount(os.path.join(self.mpb, "bb"), os.path.join(a, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "bb")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p), (0, 0, 1))
        self.assertIn("拒绝写入", p.stdout)
        self.assertNotIn("已写入", p.stdout)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(mp, "etc", "apt", "sources.list")))

    def test_img_leftover_mountpoint_rejected(self):
        d = self.container("left", img=True)
        mp = os.path.join(self.mpb, "left")
        os.makedirs(os.path.join(mp, "etc", "apt"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "left")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(mp, "etc", "apt", "sources.list")))

    def test_img_prefix_name_not_confused(self):
        a = self.container("ub", img=True)
        b = self.container("ub2", img=True)
        mp = self.mount(os.path.join(self.mpb, "ub2"), os.path.join(b, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "ub")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(mp, "etc", "apt", "sources.list")))
        self.assertFalse(os.path.exists(os.path.join(self.mpb, "ub")))

    def test_img_config_name_escape_rejected(self):
        d = self.container("esc", img=True, config="name=../../evil\nrootfs_path=/\n")
        evil = os.path.join(self.root, "mnt", "evil")
        os.makedirs(os.path.join(evil, "etc", "apt"))
        self._write(os.path.join(evil, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(evil, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "esc")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(evil, "etc", "apt", "sources.list")))

    def test_img_space_in_name_decoded(self):
        d = self.container("my box", img=True)
        mp = self.mount(os.path.join(self.mpb, "my box"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "my box")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("https://mirrors.ustc.edu.cn/ubuntu-ports/",
                      self._read(os.path.join(mp, "etc", "apt", "sources.list")))

    def test_img_duplicate_mount_entries_rejected(self):
        d = self.container("dup", img=True)
        mp = self.mount(os.path.join(self.mpb, "dup"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        mm = "7:%d" % self.ctr
        self.ctr += 1
        with open(self.mi, "a") as fh:
            fh.write("40 1 %s / %s rw,relatime shared:3 - ext4 /dev/loop%d ro\n" % (mm, mp, self.ctr))
        p = self.call("mirror", "ustc", "dup")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(mp, "etc", "apt", "sources.list")))

    def test_img_without_loop_identity_rejected(self):
        d = self.container("noid", img=True)
        mp = os.path.join(self.mpb, "noid")
        os.makedirs(os.path.join(mp, "etc", "apt"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        mm = "8:%d" % self.ctr
        self.ctr += 1
        with open(self.mi, "a") as fh:
            fh.write("41 1 %s / %s rw,relatime shared:4 - ext4 /dev/sdb1 rw\n" % (mm, mp))
        p = self.call("mirror", "ustc", "noid")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(mp, "etc", "apt", "sources.list")))

    def test_unreadable_mountinfo_rejects_img(self):
        d = self.container("ns", img=True)
        mp = self.mount(os.path.join(self.mpb, "ns"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        os.remove(self.mi)
        p = self.call("mirror", "ustc", "ns")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(mp, "etc", "apt", "sources.list")))

    def test_dir_rootfs_preferred_over_img(self):
        d = self.container("both", files={"etc/apt/sources.list": MIXED_LIST})
        self._write(os.path.join(d, "rootfs.img"), "\0" * 8)
        self.call("mirror", "ustc", "both")
        self.assertIn("https://mirrors.ustc.edu.cn/ubuntu-ports/",
                      self._read(os.path.join(d, "rootfs", "etc", "apt", "sources.list")))
        self.assertFalse(os.path.exists(os.path.join(self.mpb, "both")))

    # ---------- pip / npm ----------
    def test_pip_conf_preserves_user_settings(self):
        d = self.container("py", files={"etc/apt/sources.list": MIXED_LIST,
                                        "etc/pip.conf": "[global]\nindex-url = https://old.example/simple\ntimeout = 60\n\n[install]\nuser-agent = mine\n",
                                        "root/.npmrc": "registry=https://old.example/npm\nfund=false\n"})
        p = self.call("mirror", "ustc", "py")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = os.path.join(d, "rootfs")
        pip = self._read(os.path.join(r, "etc", "pip.conf"))
        self.assertIn("https://pypi.tuna.tsinghua.edu.cn/simple", pip)
        self.assertIn("timeout = 60", pip)
        self.assertIn("user-agent = mine", pip)
        self.assertNotIn("old.example", pip)
        npm = self._read(os.path.join(r, "root", ".npmrc"))
        self.assertIn("registry=https://registry.npmmirror.com", npm)
        self.assertIn("fund=false", npm)
        self.assertTrue(os.path.exists(os.path.join(r, "etc", "pip.conf.bak")))

    def test_pip_conf_created_when_absent(self):
        d = self.container("py2", files={"etc/apt/sources.list": MIXED_LIST})
        p = self.call("mirror", "ali", "py2")
        self.assertEqual(p.returncode, 0, p.stderr)
        pip = self._read(os.path.join(d, "rootfs", "etc", "pip.conf"))
        self.assertIn("index-url = https://mirrors.aliyun.com/pypi/simple", pip)
        self.assertIn("trusted-host = mirrors.aliyun.com", pip)
        self.assertFalse(os.path.exists(os.path.join(d, "rootfs", "etc", "pip.conf.bak")))

    def test_pip_conf_write_failure_counted(self):
        d = self.container("py3", files={"etc/apt/sources.list": MIXED_LIST})
        pip = os.path.join(d, "rootfs", "etc", "pip.conf")
        outside = os.path.join(self.root, "outside-pip.conf")
        os.symlink(outside, pip)
        p = self.call("mirror", "ustc", "py3")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p)[2], 1)
        self.assertNotIn("已配置 pip", p.stdout)
        self.assertFalse(os.path.exists(outside), "symlinked pip.conf was followed outside the container")
        self.assertTrue(os.path.islink(pip), "the pre-existing symlink was not left alone")

    # ---------- dns / all ----------
    def test_dns_writes_and_reports(self):
        d = self.container("dns1", files={"etc/apt/sources.list": MIXED_LIST,
                                          "etc/resolv.conf": "nameserver 127.0.0.53\n"})
        p = self.call("dns", "ustc", "dns1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.counts(p), (1, 0, 0))
        r = os.path.join(d, "rootfs")
        self.assertIn("nameserver 223.5.5.5", self._read(os.path.join(r, "etc", "resolv.conf")))
        self.assertIn("nameserver 127.0.0.53", self._read(os.path.join(r, "etc", "resolv.conf.bak")))
        self.assertIn("precedence ::ffff:0:0/96", self._read(os.path.join(r, "etc", "gai.conf")))
        fast = self._read(os.path.join(r, "etc", "apt", "apt.conf.d", "99fast"))
        self.assertIn('Acquire::Retries "3"', fast)
        self.assertNotIn("ForceIPv4", fast)
        self.assertNotIn("ForceIPv4", self._read(self.script))

    def test_dns_failure_counted(self):
        d = self.container("dns2", files={"etc/apt/sources.list": MIXED_LIST,
                                          "etc/resolv.conf": "nameserver 1.1.1.1\n"})
        os.makedirs(os.path.join(d, "rootfs", "etc", "resolv.conf.bak"))
        p = self.call("dns", "ustc", "dns2")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p)[2], 1)

    def test_all_propagates_mirror_failure(self):
        d = self.container("a1", files={"etc/apt/sources.list": MIXED_LIST})
        s = os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")
        self.fail_command("mktemp")
        p = self.call("all", "ustc", "a1")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(SUMMARY.findall(p.stdout)[0], ("0", "0", "1"))
        self.assertEqual(self._read(s), MIXED_LIST)

    def test_all_success_zero(self):
        self.container("a2", files={"etc/apt/sources.list": MIXED_LIST, "etc/resolv.conf": "x\n"})
        p = self.call("all", "ustc", "a2")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(SUMMARY.findall(p.stdout)), 2)
        for c in SUMMARY.findall(p.stdout):
            self.assertEqual(c, ("1", "0", "0"))

    def test_no_container_selected(self):
        p = self.call("mirror", "ustc")
        self.assertNotEqual(p.returncode, 0)

    def test_only_filter_restricts_targets(self):
        self.container("one", files={"etc/apt/sources.list": MIXED_LIST})
        two = self.container("two", files={"etc/apt/sources.list": MIXED_LIST})
        p = self.call("mirror", "ustc", "one")
        self.assertEqual(self.counts(p), (1, 0, 0))
        self.assertIn("archive.ubuntu.com", self._read(os.path.join(two, "rootfs", "etc", "apt", "sources.list")))

    # ---------- 评审回归：官方源判定 ----------
    def test_debian_security_uri_on_archive_host(self):
        d = self.container("sec1", osr=OS_DEBIAN, files={
            "etc/apt/sources.list": "deb https://deb.debian.org/debian-security bookworm-security main\n"})
        p = self.call("mirror", "ustc", "sec1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("https://mirrors.ustc.edu.cn/debian-security/",
                      self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")))

    def test_debian_security_deb822_uri_maps_to_security(self):
        d = self.container("sec2", osr=OS_DEBIAN,
                           files={"etc/apt/sources.list.d/debian.sources": DEB_SOURCES})
        p = self.call("mirror", "ustc", "sec2")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(d, "rootfs", "etc", "apt", "sources.list.d", "debian.sources"))
        self.assertIn("URIs: https://mirrors.ustc.edu.cn/debian-security/", txt)
        self.assertIn("URIs: https://mirrors.ustc.edu.cn/debian/", txt)

    def test_third_party_debian_path_is_not_official(self):
        third = "deb https://vendor.example/debian bookworm vendor-component\n"
        d = self.container("tpr", osr=OS_DEBIAN, files={
            "etc/apt/sources.list": third + "deb https://deb.debian.org/debian bookworm main\n"})
        p = self.call("mirror", "ustc", "tpr")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
        self.assertIn(third, txt)
        self.assertNotIn("mirrors.ustc.edu.cn/debian bookworm vendor-component", txt)

    def test_third_party_ubuntu_path_is_not_official(self):
        third = "deb http://download.docker.com/linux/ubuntu noble stable\n"
        d = self.container("tpr2", files={
            "etc/apt/sources.list": third + "deb http://archive.ubuntu.com/ubuntu noble main\n"})
        p = self.call("mirror", "ustc", "tpr2")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(third, self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")))

    def test_third_party_deb_src_and_deb822_preserved(self):
        third = """Types: deb
URIs: https://packages.vendor.example/debian
Suites: bookworm
Components: main
Signed-By: /usr/share/keyrings/vendor.gpg
"""
        d = self.container("tpr3", osr=OS_DEBIAN, files={
            "etc/apt/sources.list": "deb-src http://deb.debian.org/debian bookworm main\n"
                                    "deb-src https://vendor.example/debian bookworm main\n",
            "etc/apt/sources.list.d/debian.sources": DEB_SOURCES + "\n" + third})
        p = self.call("mirror", "ustc", "tpr3")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(d, "rootfs", "etc", "apt", "sources.list.d", "debian.sources"))
        self.assertIn(third, txt)
        self.assertIn("deb-src https://vendor.example/debian bookworm main",
                      self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")))

    # ---------- 评审回归：重复官方源 ----------
    def test_duplicate_official_entries_deduped(self):
        d = self.container("dd", osr=OS_DEBIAN, files={
            "etc/apt/sources.list": DEDUP_LIST,
            "etc/apt/sources.list.d/debian.sources": DEB_SOURCES})
        p = self.call("mirror", "ustc", "dd")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
        self.assertNotIn("deb https://mirrors.ustc.edu.cn/debian/ bookworm main\n", txt)
        self.assertNotIn("bookworm-security", txt)
        self.assertIn("deb-src https://mirrors.ustc.edu.cn/debian/ bookworm main", txt)
        self.assertIn("deb [check-valid-until=no] https://mirrors.ustc.edu.cn/debian/ bookworm main", txt)
        self.assertIn("deb https://vendor.example/debian bookworm main", txt)
        self.assertIn("已去掉 2 条", p.stdout)
        p2 = self.call("mirror", "ustc", "dd")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertNotIn("已去掉", p2.stdout)

    def test_ambiguous_duplicate_entries_kept_with_hint(self):
        d = self.container("dd2", osr=OS_DEBIAN, files={
            "etc/apt/sources.list": "deb http://deb.debian.org/debian bookworm main\n",
            "etc/apt/sources.list.d/debian.sources": AMB_SOURCES})
        p = self.call("mirror", "ustc", "dd2")
        self.assertEqual(p.returncode, 0, p.stderr)
        txt = self._read(os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list"))
        self.assertIn("deb https://mirrors.ustc.edu.cn/debian/ bookworm main", txt)
        self.assertIn("无法证明等价", p.stdout)

    # ---------- 评审回归：写入边界 ----------
    def test_dangling_predictable_temp_link_cannot_write_outside(self):
        d = self.container("link1", osr=OS_DEBIAN, files={
            "etc/apt/sources.list": "deb https://deb.debian.org/debian bookworm main\n"})
        outside = os.path.join(self.root, "outside-container")
        os.symlink(outside, os.path.join(d, "rootfs", "etc", "pip.conf.dsm-tmp"))
        p = self.call("mirror", "ustc", "link1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(os.path.exists(outside), "temporary symlink was followed into an outside file")

    def test_parent_dir_symlink_escape_rejected(self):
        d = self.container("link2", files={"etc/apt/sources.list": MIXED_LIST})
        r = os.path.join(d, "rootfs")
        outside = os.path.join(self.root, "outside-apt")
        self._write(os.path.join(outside, "sources.list"), MIXED_LIST)
        shutil.rmtree(os.path.join(r, "etc", "apt"))
        os.symlink(outside, os.path.join(r, "etc", "apt"))
        p = self.call("mirror", "ustc", "link2")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("拒绝写入", p.stdout)
        self.assertEqual(self._read(os.path.join(outside, "sources.list")), MIXED_LIST)

    def test_existing_backup_never_overwritten(self):
        d = self.container("bak3", osr=OS_DEBIAN, files={"etc/apt/sources.list": TRAD_DEBIAN})
        s = os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")
        p = self.call("mirror", "ustc", "bak3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self._read(s + ".bak"), TRAD_DEBIAN)
        p2 = self.call("mirror", "tuna", "bak3")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(self._read(s + ".bak"), TRAD_DEBIAN)

    def test_img_two_valid_mountpoints_rejected(self):
        d = self.container("dual", img=True, config="name=other\n")
        img = os.path.join(d, "rootfs.img")
        for nm in ("other", "dual"):
            mp = self.mount(os.path.join(self.mpb, nm), img)
            self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
            self._write(os.path.join(mp, "etc", "apt", "sources.list"), MIXED_LIST)
        p = self.call("mirror", "ustc", "dual")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("拒绝写入", p.stdout)
        for nm in ("other", "dual"):
            self.assertIn("archive.ubuntu.com",
                          self._read(os.path.join(self.mpb, nm, "etc", "apt", "sources.list")))

    def test_img_unmounted_before_write_rejected(self):
        d = self.container("race", img=True)
        mp = self.mount(os.path.join(self.mpb, "race"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        src = os.path.join(mp, "etc", "apt", "sources.list")
        self._write(src, MIXED_LIST)
        flag = os.path.join(self.root, "sabotaged")
        self.shim("mktemp", '#!/bin/sh\nif [ ! -e "%s" ]; then : > "%s"; : > "%s"; fi\nexec /bin/mktemp "$@"\n'
                  % (flag, self.mi, flag))
        p = self.call("mirror", "ustc", "race")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("挂载记录已消失", p.stdout)
        self.assertEqual(self._read(src), MIXED_LIST)
        self.assertFalse(os.path.exists(src + ".bak"))

    # ---------- 评审回归：DNS 写入失败安全 ----------
    def test_dns_keeps_resolv_symlink_when_write_fails(self):
        d = self.container("dns3", files={"etc/apt/sources.list": MIXED_LIST,
                                          "etc/resolv.host": "nameserver 1.1.1.1\n"})
        r = os.path.join(d, "rootfs")
        link = os.path.join(r, "etc", "resolv.conf")
        target = os.path.join(r, "etc", "resolv.host")
        os.symlink(target, link)
        self.fail_command("mktemp")
        p = self.call("dns", "ustc", "dns3")
        self.assertNotEqual(p.returncode, 0)
        self.assertTrue(os.path.islink(link), "resolv.conf link was dropped before the replacement was ready")
        self.assertEqual(os.readlink(link), target)
        self.assertFalse(os.path.exists(link + ".bak"))

    def test_dns_resolv_symlink_backed_up_as_link(self):
        d = self.container("dns5", files={"etc/apt/sources.list": MIXED_LIST,
                                          "etc/resolv.host": "nameserver 1.1.1.1\n"})
        r = os.path.join(d, "rootfs")
        link = os.path.join(r, "etc", "resolv.conf")
        os.symlink(os.path.join(r, "etc", "resolv.host"), link)
        p = self.call("dns", "ustc", "dns5")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.islink(link + ".bak"), "the symlink itself was not backed up")
        self.assertFalse(os.path.islink(link))
        self.assertIn("nameserver 223.5.5.5", self._read(link))

    def test_dns_gai_append_failure_counted(self):
        d = self.container("dns4", files={"etc/apt/sources.list": MIXED_LIST,
                                          "etc/resolv.conf": "x\n",
                                          "etc/gai.conf": "precedence ::1/128 50\n"})
        r = os.path.join(d, "rootfs")
        os.makedirs(os.path.join(r, "etc", "gai.conf.bak"))
        p = self.call("dns", "ustc", "dns4")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.counts(p), (0, 0, 1))
        self.assertNotIn("precedence ::ffff:0:0/96", self._read(os.path.join(r, "etc", "gai.conf")))
        self.assertNotIn("已设置 IPv4 优先", p.stdout)
        self.assertNotIn("99fast", p.stdout)

    # ---------- 收尾回归 1：备份原子发布 ----------
    def test_torn_backup_copy_blocks_rewrite(self):
        d = self.container("bak1", files={"etc/apt/sources.list": MIXED_LIST})
        s = os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")
        # 半截内容写进备份暂存文件却返回成功，实现必须靠内容校验识破，且不得发布
        self.shim("cp", '#!/bin/sh\ndst=""\nfor arg; do dst=$arg; done\n'
                        'case "$dst" in *.bak.dsm-tmp.*) printf broken > "$dst"; exit 0 ;; esac\n'
                        'exec /bin/cp "$@"\n')
        p = self.call("mirror", "ustc", "bak1")
        self.assertNotEqual(p.returncode, 0, "a torn backup was accepted")
        self.assertEqual(self._read(s), MIXED_LIST)
        self.assertFalse(os.path.exists(s + ".bak"), "a torn backup was published as the real one")

    def test_backup_publish_never_overwrites_existing_target(self):
        d = self.container("bak2", files={"etc/apt/sources.list": MIXED_LIST})
        apt = self.apt(os.path.join(d, "rootfs"))
        s = os.path.join(apt, "sources.list")
        # 复制备份期间并发出现了一个 .bak：发布必须失败，且绝不覆盖它
        self.shim("cp", '#!/bin/sh\n'
                        'dst=""\nfor arg; do dst=$arg; done\n/bin/cp "$@"; rc=$?\n'
                        'case "$dst" in\n'
                        '  *.bak.dsm-tmp.*) d="${dst%/*}"; printf stolen > "$d/sources.list.bak" ;;\n'
                        'esac\nexit $rc\n')
        p = self.call("mirror", "ustc", "bak2")
        self.assertNotEqual(p.returncode, 0, "publishing over an existing backup was allowed")
        self.assertEqual(self._read(s), MIXED_LIST)
        self.assertEqual(self._read(os.path.join(apt, "sources.list.bak")), "stolen")

    def test_partial_backup_failure_blocks_rewrite(self):
        d = self.container("cpfail", files={"etc/apt/sources.list": MIXED_LIST})
        s = os.path.join(self.apt(os.path.join(d, "rootfs")), "sources.list")
        # 注入点随实现移到备份暂存文件：备份复制失败必须让整次写入失败
        self.shim("cp", '#!/bin/sh\nfor arg; do dst=$arg; done\n'
                        'case "$dst" in *.bak.dsm-tmp.*) printf broken > "$dst"; exit 1 ;; esac\n'
                        'exec /bin/cp "$@"\n')
        p = self.call("mirror", "ustc", "cpfail")
        self.assertNotEqual(p.returncode, 0, "partial backup failure was ignored")
        self.assertEqual(self._read(s), MIXED_LIST)
        self.assertFalse(os.path.exists(s + ".bak"), "a partial backup was left for later runs to trust")

    def test_dns_rerun_keeps_own_link_backup(self):
        d = self.container("dns6", files={"etc/apt/sources.list": MIXED_LIST,
                                          "etc/resolv.host": "nameserver 1.1.1.1\n"})
        r = os.path.join(d, "rootfs")
        link = os.path.join(r, "etc", "resolv.conf")
        target = os.path.join(r, "etc", "resolv.host")
        os.symlink(target, link)
        p1 = self.call("dns", "ustc", "dns6")
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertTrue(os.path.islink(link + ".bak"))
        p2 = self.call("dns", "ustc", "dns6")
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual(os.readlink(link + ".bak"), target, "the first-round link backup was clobbered")
        self.assertIn("nameserver 223.5.5.5", self._read(link))

    def test_other_targets_still_reject_symlinked_backup(self):
        d = self.container("bak4", files={"etc/apt/sources.list": MIXED_LIST})
        apt = self.apt(os.path.join(d, "rootfs"))
        s = os.path.join(apt, "sources.list")
        os.symlink(os.path.join(self.root, "elsewhere.list"), s + ".bak")
        p = self.call("mirror", "ustc", "bak4")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self._read(s), MIXED_LIST)

    # ---------- 收尾回归 3：mkdir 前必须校验父目录 ----------
    def test_dns_no_mkdir_side_effect_through_symlinked_apt_dir(self):
        d = self.container("dns7", files={"etc/apt/sources.list": MIXED_LIST, "etc/resolv.conf": "x\n"})
        r = os.path.join(d, "rootfs")
        outside = os.path.join(self.root, "outside-apt-dns")
        os.makedirs(outside)
        shutil.rmtree(os.path.join(r, "etc", "apt"))
        os.symlink(outside, os.path.join(r, "etc", "apt"))
        p = self.call("dns", "ustc", "dns7")
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(outside, "apt.conf.d")),
                         "mkdir -p escaped through a symlinked parent into the external tree")

    def test_dns_no_mkdir_side_effect_through_symlinked_confdir(self):
        d = self.container("dns8", files={"etc/apt/sources.list": MIXED_LIST, "etc/resolv.conf": "x\n",
                                          "etc/apt/keep": "x\n"})
        r = os.path.join(d, "rootfs")
        outside = os.path.join(self.root, "outside-tree")
        os.makedirs(outside)
        os.symlink(os.path.join(outside, "apt.conf.d"), os.path.join(r, "etc", "apt", "apt.conf.d"))
        p = self.call("dns", "ustc", "dns8")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(os.listdir(outside), [], "the external tree got side effects: %s" % os.listdir(outside))

    # ---------- 收尾回归 2：写入跟随被持有的 root，而不是路径字符串 ----------
    def test_writes_follow_pinned_root_not_renamed_path(self):
        d = self.container("ren", files={"etc/apt/sources.list": MIXED_LIST})
        r = os.path.join(d, "rootfs")
        moved = os.path.join(d, "rootfs.moved")
        flag = os.path.join(self.root, "renamed")
        decoy_src = os.path.join(r, "etc", "apt", "sources.list")
        self.shim("mktemp", '#!/bin/sh\n'
                            'if [ ! -e "%s" ]; then : > "%s"; mv "%s" "%s"; mkdir -p "%s/etc/apt"; '
                            'cp "%s/etc/apt/sources.list" "%s"; fi\nexec /bin/mktemp "$@"\n'
                  % (flag, flag, r, moved, r, moved, decoy_src))
        p = self.call("mirror", "ustc", "ren")
        self.assertNotIn("mirrors.ustc.edu.cn", self._read(decoy_src), "wrote into the substitute tree")
        self.assertEqual(self._read(os.path.join(moved, "etc", "apt", "sources.list")), MIXED_LIST,
                         "the pinned root was rewritten after the path was stolen")
        self.assertNotEqual(p.returncode, 0)

    def test_mirror_writes_land_in_verified_img_root(self):
        d = self.container("pin1", img=True)
        mp = self.mount(os.path.join(self.mpb, "pin1"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        src = os.path.join(mp, "etc", "apt", "sources.list")
        self._write(src, MIXED_LIST)
        p = self.call("mirror", "ustc", "pin1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("mirrors.ustc.edu.cn/ubuntu-ports/", self._read(src))
        self.assertTrue(os.path.exists(os.path.join(mp, "etc", "pip.conf")))

    # ---------- 收尾回归 4：npath 不允许不安全回退 ----------
    def test_npath_failure_refuses_instead_of_guessing(self):
        d = self.container("np", img=True)
        mp = self.mount(os.path.join(self.mpb, "np"), os.path.join(d, "rootfs.img"))
        self._write(os.path.join(mp, "etc", "os-release"), OS_UBUNTU)
        src = os.path.join(mp, "etc", "apt", "sources.list")
        self._write(src, MIXED_LIST)
        self.shim("realpath", '#!/bin/sh\nexit 1\n')
        self.shim("readlink", '#!/bin/sh\nexit 1\n')
        p = self.call("mirror", "ustc", "np")
        self.assertNotEqual(p.returncode, 0, "an unresolvable path was treated as safe")
        self.assertIn("无法正规化", p.stdout)
        self.assertEqual(self._read(src), MIXED_LIST)

    def test_dns_never_copies_symlink_target(self):
        d = self.container("dns-link", files={"etc/apt/sources.list": MIXED_LIST})
        outside = os.path.join(self.root, "outside-resolver")
        self._write(outside, "private resolver data\n")
        os.symlink(outside, os.path.join(d, "rootfs", "etc", "resolv.conf"))
        marker = os.path.join(self.root, "followed-link")
        self.shim("cp", '#!/bin/sh\nfor arg; do if [ -L "$arg" ]; then : > "' + marker + '"; exit 1; fi; done\nexec /bin/cp "$@"\n')
        p = self.call("dns", "ustc", "dns-link")
        self.assertFalse(os.path.exists(marker), "DNS copied the symlink target")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self._read(outside), "private resolver data\n")

    def test_dns_never_moves_into_symlinked_directory(self):
        d = self.container("dns-dir-link", files={"etc/apt/sources.list": MIXED_LIST})
        outside = os.path.join(self.root, "outside-directory")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(d, "rootfs", "etc", "resolv.conf"))
        self.call("dns", "ustc", "dns-dir-link")
        self.assertEqual(os.listdir(outside), [], "DNS moved a file into the linked directory")

    def test_backup_publish_never_follows_racing_directory_link(self):
        d = self.container("backup-dir-link", files={"etc/apt/sources.list": MIXED_LIST})
        source = os.path.join(d, "rootfs", "etc", "apt", "sources.list")
        outside = os.path.join(self.root, "outside-backup-directory")
        os.makedirs(outside)
        self.shim("cp", '#!/bin/sh\nfor arg; do dst=$arg; done\n/bin/cp "$@" || exit $?\n'
                  'case "$dst" in *.bak.dsm-tmp.*) '
                  'ln -s "' + outside + '" "' + source + '.bak" ;; esac\n')
        p = self.call("mirror", "ustc", "backup-dir-link")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(os.listdir(outside), [], "backup publication followed a directory link")
        self.assertEqual(self._read(source), MIXED_LIST)


if __name__ == "__main__":
    unittest.main(verbosity=2)
