#!/bin/bash
# Executed by cloud-init in a disposable, newly built Debian guest only.
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
exec > >(tee /dev/ttyS0) 2>&1
trap 'echo FOUNDRY_BUILD_FAILED' ERR
test -f /run/cloud-init/instance-data.json
mkdir -p /run/fdy-seed
mount -o ro /dev/disk/by-label/cidata /run/fdy-seed || mount -o ro /dev/disk/by-label/CIDATA /run/fdy-seed
install -m 0644 /run/fdy-seed/fixture-probe /usr/local/sbin/fdy-fixture-probe
chmod 0755 /usr/local/sbin/fdy-fixture-probe
install -m 0644 /run/fdy-seed/fixture-probe.service /etc/systemd/system/fdy-fixture-probe.service
install -m 0644 /run/fdy-seed/fixture-nonce /etc/fdy-fixture-nonce
install -m 0644 /run/fdy-seed/fixture-retained.json /etc/fdy-fixture-retained.json
install -d -m 0755 /usr/share/fdy-fixtures
install -m 0644 /run/fdy-seed/tcrypt-images.tar.xz /usr/share/fdy-fixtures/tcrypt-images.tar.xz
umount /run/fdy-seed
apt-get update -qq
apt-get install -y --no-install-recommends cryptsetup-bin dmsetup ntfs-3g exfatprogs fuse3 samba smbclient linux-image-amd64 python3 openssl xz-utils
! command -v veracrypt >/dev/null
# This artifact is deliberately a locked, non-serving substrate. No credential or
# private product source is present. The observation service is fixture-only.
for service in smbd.service nmbd.service samba-ad-dc.service ssh.service ssh.socket; do
    systemctl disable --now "$service" >/dev/null 2>&1 || true
    systemctl mask "$service" >/dev/null
done
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
swapoff -a
sed -i '/[[:space:]]swap[[:space:]]/d' /etc/fstab
mkdir -p /etc/systemd/coredump.conf.d /etc/systemd/journald.conf.d /etc/security/limits.d
printf '[Coredump]\nStorage=none\nProcessSizeMax=0\n' >/etc/systemd/coredump.conf.d/99-fixture.conf
printf '[Journal]\nStorage=volatile\n' >/etc/systemd/journald.conf.d/99-fixture.conf
printf '* hard core 0\n' >/etc/security/limits.d/99-fixture.conf
systemctl daemon-reload
systemctl enable fdy-fixture-probe.service
dpkg-query -W > /etc/fdy-fixture-package-manifest
for pkg in samba smbclient cryptsetup-bin ntfs-3g exfatprogs linux-image-amd64; do
    dpkg-query -W "$pkg"
done
apt-get clean
rm -rf /var/lib/apt/lists/*
# No SSH credentials were injected; remove any automatically generated host keys.
rm -f /etc/ssh/ssh_host_* /root/.ssh/authorized_keys /home/debian/.ssh/authorized_keys
passwd -l root >/dev/null
if id debian >/dev/null 2>&1; then passwd -l debian >/dev/null; fi
touch /etc/cloud/cloud-init.disabled
cloud-init clean --logs --machine-id
sync
echo FOUNDRY_BUILD_PASS
systemctl poweroff --no-wall
