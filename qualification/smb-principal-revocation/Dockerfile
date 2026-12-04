FROM debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN set -eu; printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d; \
 apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends samba smbclient python3 iproute2 util-linux python3-pip python3-pyspnego python3-cryptography; \
 apt-get clean; rm -rf /var/lib/apt/lists/* /usr/sbin/policy-rc.d
# Exact public wheel digest; transitive crypto/auth dependencies from signed Debian apt.
RUN printf '%s\n' 'smbprotocol==1.17.0 --hash=sha256:bd1abff5417f5af83ca516a64ab8e5acece3dbdcf58d4e5e23e47f5165a77349' >/tmp/smbprotocol.requirements && \
 python3 -m pip install --break-system-packages --no-deps --require-hashes --no-cache-dir --only-binary=:all: -r /tmp/smbprotocol.requirements && \
 rm /tmp/smbprotocol.requirements && python3 -c 'from smbprotocol.connection import Connection; from smbprotocol.open import Open; from smbprotocol.session import Session' && \
 dpkg-query -W python3-pyspnego python3-cryptography samba smbclient
COPY probe.py /fixture/probe.py
ENTRYPOINT ["python3","/fixture/probe.py"]
