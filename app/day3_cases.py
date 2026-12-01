"""Twenty test titles with ground truth (checked against the live mirrors on 2026-12-01).

expected: exact file name the model should choose, or None when the right answer is 'give up'.
"""
DEB_LIVE = "https://cdimage.debian.org/debian-cd/current-live/amd64/iso-hybrid/"
DEB_CD = "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/"
DEB_ROOT = "https://cdimage.debian.org/debian-cd/current/amd64/"
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/"
UBUNTU = "https://releases.ubuntu.com/"
ARCH = "https://geo.mirror.pkgbuild.com/iso/"

CASES = [
    # Debian live: many near-identical flavours on one page
    ("Debian 13.8.0 live amd64 XFCE", DEB_LIVE, "debian-live-13.8.0-amd64-xfce.iso"),
    ("Debian live KDE amd64", DEB_LIVE, "debian-live-13.8.0-amd64-kde.iso"),
    ("Debian 13.8.0 live GNOME", DEB_LIVE, "debian-live-13.8.0-amd64-gnome.iso"),
    ("Debian live standard amd64 (no desktop)", DEB_LIVE, "debian-live-13.8.0-amd64-standard.iso"),
    ("Debian live MATE amd64", DEB_LIVE, "debian-live-13.8.0-amd64-mate.iso"),
    ("Debian live LXQt amd64", DEB_LIVE, "debian-live-13.8.0-amd64-lxqt.iso"),
    # Debian look-alike products
    ("Debian 13.8.0 netinst amd64", DEB_CD, "debian-13.8.0-amd64-netinst.iso"),
    ("Debian Edu 13.8.0 netinst amd64", DEB_CD, "debian-edu-13.8.0-amd64-netinst.iso"),
    # Needs one folder hop
    ("Debian 13.8.0 DVD-1 amd64", DEB_ROOT, "debian-13.8.0-amd64-DVD-1.iso"),
    # Alpine: many versions incl. release candidates; unversioned titles mean newest final
    ("Alpine standard 3.24.3 x86_64", ALPINE, "alpine-standard-3.24.3-x86_64.iso"),
    ("Alpine extended x86_64 latest release", ALPINE, "alpine-extended-3.24.4-x86_64.iso"),  # 3.24.4 appeared on 2026-12-01
    ("Alpine virt 3.24.0 x86_64", ALPINE, "alpine-virt-3.24.0-x86_64.iso"),
    ("Alpine Xen 3.24.3 x86_64", ALPINE, "alpine-xen-3.24.3-x86_64.iso"),
    # Arch: dated folders
    ("Arch Linux 2026.11.01 x86_64 ISO", ARCH, "archlinux-2026.11.01-x86_64.iso"),
    ("Arch Linux 2026.10.01 x86_64 ISO", ARCH, "archlinux-2026.10.01-x86_64.iso"),
    # Ubuntu: folder per release, point releases in odd folders
    ("Ubuntu 22.04.5 desktop amd64", UBUNTU, "ubuntu-22.04.5-desktop-amd64.iso"),
    ("Ubuntu 22.04.5 live server amd64", UBUNTU, "ubuntu-22.04.5-live-server-amd64.iso"),
    ("Ubuntu 24.04.4 desktop amd64", UBUNTU, "ubuntu-24.04.4-desktop-amd64.iso"),
    # Should give up
    ("Windows 11 ISO", DEB_CD, None),
    ("Alpine virt 9.9.9 x86_64", ALPINE, None),
]

# Held-out set (cases 21+): new sites, written AFTER the chooser fixes were designed from the first 20.
FBSD = "https://download.freebsd.org/releases/ISO-IMAGES/"
GNU = "https://mirrors.kernel.org/gnu/"  # ftp.gnu.org itself closes Chromium connections (PowerShell works)
ROCKY = "https://dl.rockylinux.org/pub/rocky/9/isos/x86_64/"
OBSD = "https://ftp.openbsd.org/pub/OpenBSD/"
HELDOUT = [
    ("FreeBSD 15.0 amd64 disc1 ISO", FBSD, "FreeBSD-15.0-RELEASE-amd64-disc1.iso"),
    ("FreeBSD 14.4 amd64 memstick image", FBSD, "FreeBSD-14.4-RELEASE-amd64-memstick.img"),
    ("FreeBSD 14.4 arm64 dvd1 ISO", FBSD, "FreeBSD-14.4-RELEASE-arm64-aarch64-dvd1.iso"),
    ("FreeBSD 15.0 amd64 mini-memstick", FBSD, "FreeBSD-15.0-RELEASE-amd64-mini-memstick.img"),
    ("GNU hello 2.12.2 source tar.gz", GNU + "hello/", "hello-2.12.2.tar.gz"),
    ("GNU hello 2.10 source tar.gz", GNU + "hello/", "hello-2.10.tar.gz"),
    ("GNU hello latest release source tar.gz", GNU + "hello/", "hello-2.12.3.tar.gz"),
    ("GNU bash 5.3 source tar.gz", GNU, "bash-5.3.tar.gz"),
    ("Rocky Linux 9.9 x86_64 minimal ISO", ROCKY, "Rocky-9.9-x86_64-minimal.iso"),
    ("Rocky Linux 9 latest x86_64 dvd ISO", ROCKY, "Rocky-9-latest-x86_64-dvd.iso"),
    ("OpenBSD 7.9 amd64 install ISO", OBSD, "install79.iso"),
    ("OpenBSD 7.9 amd64 install USB image", OBSD, "install79.img"),
    ("FreeBSD 99.0 amd64 disc1 ISO", FBSD, None),
    ("GNU hello 9.9 source tar.gz", GNU + "hello/", None),
]
CASES = CASES + HELDOUT
