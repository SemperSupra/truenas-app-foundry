FROM debian:13-slim AS base
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg xz-utils cryptsetup-bin dmsetup util-linux mount \
    ntfs-3g exfatprogs samba smbclient python3 kmod openssl && \
    rm -rf /var/lib/apt/lists/*
FROM base AS legacy
RUN curl -fsSL --retry 3 https://raw.githubusercontent.com/mbroz/cryptsetup/3c3a8210e4927b5ce06481f91468c6ad9779b3aa/tests/tcrypt-images.tar.xz -o /opt/tcrypt-images.tar.xz && \
    sha256sum /opt/tcrypt-images.tar.xz
FROM base AS veracrypt
RUN set -eu; work="$(mktemp -d)"; export GNUPGHOME="$work/gpg"; mkdir -m 700 "$GNUPGHOME"; \
    pkg=veracrypt-console-1.26.31-Debian-13-amd64.deb; cd "$work"; \
    url=https://github.com/veracrypt/VeraCrypt/releases/download/VeraCrypt_1.26.31; \
    curl -fsSL --retry 3 "$url/$pkg" -o "$pkg"; \
    curl -fsSL --retry 3 "$url/$pkg.sig" -o "$pkg.sig"; \
    curl -fsSL --retry 3 https://amcrypto.jp/VeraCrypt/VeraCrypt_PGP_public_key.asc -o pub.asc; \
    test "$(gpg --batch --with-colons --show-keys pub.asc | awk -F: '$1=="fpr"{print $10;exit}')" = 5069A233D55A0EEB174A5FC3821ACD02680D16DE; \
    gpg --batch --import pub.asc; gpg --batch --verify "$pkg.sig" "$pkg"; \
    sha256sum "$pkg"; apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "./$pkg"; \
    rm -rf /var/lib/apt/lists/* "$work"
