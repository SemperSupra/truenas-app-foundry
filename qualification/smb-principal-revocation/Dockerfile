FROM debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN set -eu; printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d; \
 apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends samba smbclient python3 iproute2 util-linux; \
 apt-get clean; rm -rf /var/lib/apt/lists/* /usr/sbin/policy-rc.d
COPY probe.py /fixture/probe.py
ENTRYPOINT ["python3","/fixture/probe.py"]
