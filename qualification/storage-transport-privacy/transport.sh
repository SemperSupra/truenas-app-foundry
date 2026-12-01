# Sourced only inside the disposable two-guest lab.
case "$profile" in direct|native-seal|wg|wg-seal|esp) ;; *) return 2;; esac
case "$mode:$profile" in iscsi:native-seal|iscsi:wg-seal|nfs:native-seal|nfs:wg-seal) return 2;; esac
# Report actual enabled offloads; suppress software segmentation/coalescing before packet observation.
ethtool -K "$nic" tso off gso off gro off
ethtool -k "$nic" | awk '/^(tcp-segmentation-offload|generic-segmentation-offload|generic-receive-offload):/ {print "FDY_WIRE OFFLOAD "$1" "$2}'
test "$(ethtool -k "$nic" | awk '/^(tcp-segmentation-offload|generic-segmentation-offload|generic-receive-offload): off/{n++} END{print n+0}')" = 3
if [[ "$role" = server ]]; then peer=192.0.2.2; localinner=198.18.0.1; peerinner=198.18.0.2
else peer=192.0.2.1; localinner=198.18.0.2; peerinner=198.18.0.1; fi
case "$profile" in
 direct|native-seal)
    ip link set "$nic" mtu 1420
    dataaddr="$addr"
    ;;
 wg|wg-seal)
    serveraddr=198.18.0.1; clientaddr=198.18.0.2; dataaddr="$localinner"
    modprobe wireguard
    ip link add fdywg type wireguard
    ip addr add "$localinner/30" dev fdywg
    wg set fdywg private-key "$w/local.key" listen-port 51820 peer "$(cat "$w/peer.pub")" allowed-ips "$peerinner/32" endpoint "$peer:51820"
    ip link set fdywg mtu 1420 up
    rm -f "$w/local.key" "$w/peer.pub"
    ;;
 esp)
    # Ephemeral static-SA benchmark, not an IKEv2 authentication/rekey deployment.
    serveraddr=198.18.0.1; clientaddr=198.18.0.2; dataaddr="$localinner"
    modprobe esp4
    ip addr add "$localinner/32" dev "$nic"
    ip route replace "$peerinner/32" dev "$nic" src "$localinner" mtu 1420
    if [[ "$role" = server ]]; then outspi=0x100; inspi=0x200; outkey="$w/esp-a"; inkey="$w/esp-b"
    else outspi=0x200; inspi=0x100; outkey="$w/esp-b"; inkey="$w/esp-a"; fi
    # Avoid logging xfrm arguments or state dumps, which contain fixture keys.
    ip xfrm state add src "$addr" dst "$peer" proto esp spi "$outspi" reqid 100 mode tunnel aead 'rfc4106(gcm(aes))' "0x$(cat "$outkey")" 128
    ip xfrm state add src "$peer" dst "$addr" proto esp spi "$inspi" reqid 100 mode tunnel aead 'rfc4106(gcm(aes))' "0x$(cat "$inkey")" 128
    ip xfrm policy add src "$localinner/32" dst "$peerinner/32" dir out tmpl src "$addr" dst "$peer" proto esp reqid 100 mode tunnel
    ip xfrm policy add src "$peerinner/32" dst "$localinner/32" dir in tmpl src "$peer" dst "$addr" proto esp reqid 100 mode tunnel
    rm -f "$w/esp-a" "$w/esp-b"
    ;;
esac
