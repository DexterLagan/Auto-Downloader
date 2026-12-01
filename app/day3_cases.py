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
