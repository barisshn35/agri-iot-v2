# MikroTik field access point

hAP lite RB941-2nD, RouterOS 7 with the old `wireless` package (not `wifiwave2`). It is the gateway (.254), the DHCP server and the 2.4 GHz access point of the field LAN 192.168.50.0/24. ether1 is the WAN port to the home modem.

| File | Purpose |
|---|---|
| `agri-field.rsc.example` | RouterOS script with placeholders: bridge, LAN address, DHCP and static leases, wlan1, WAN with NAT, firewall, services, NTP client, users |
| `render_rsc.py` | Fills the example from `experiments/env-field.yml` (`node_macs`, `node_ips`) and the inventory, the SSID, the WPA2 password and the `agri-hub` password from files. Refuses an output inside the repository |
| `mikrotik.conf.example` | `/etc/agri/mikrotik.conf` on the hub, read by `field/ap-mikrotik.sh` |

No real SSID, password or MAC address is in the repository.

## Setup

1. Reset the router without the default configuration: in Winbox, System > Reset Configuration, `No Default Configuration` checked. Connect to it by MAC in Winbox.
2. On the admin machine, with files that hold one line each and live outside the repository:
   ```
   python3 field/mikrotik/render_rsc.py --env experiments/env-field.yml --ssid-file ~/agri/ssid --psk-file ~/agri/psk \
     --user-password-file ~/agri/mikrotik-user --channel 6 --out ~/agri/agri-field.rsc
   ```
   `--channel` is 1 to 13; choose the quietest with Wireless > Freq. Usage on the router.
3. Upload `agri-field.rsc` in Winbox (Files), then in the terminal: `/import file-name=agri-field.rsc`. Delete the file afterwards: `/file remove agri-field.rsc`.
4. Set an admin password for `admin`, or add your own admin user and disable `admin`.
5. On the hub, as the orchestrator user: `ssh-keygen -t ed25519 -f ~/.ssh/agri_mikrotik_ed25519 -N ''`. Upload the `.pub` file and import it: `/user ssh-keys import public-key-file=agri_mikrotik_ed25519.pub user=agri-hub`.
6. Pin the host key on the hub: `ssh-keyscan -t ed25519 192.168.50.254 > ~/.ssh/known_hosts_mikrotik`, compare the fingerprint with `/ip ssh print` on the router. Copy `mikrotik.conf.example` to `/etc/agri/mikrotik.conf` and check the paths.
7. `bash field/ap-mikrotik.sh ready` prints `wlan_running=true`; `bash field/ap-mikrotik.sh stations` lists N1 and N2 once they joined.

## User rights

| Group | Policy | When |
|---|---|---|
| `agri-hub-ro` | `ssh,read` | Default: readiness, registration table, leases, transmit power read. Enough for `weak_method: physical` |
| `agri-hub-rw` | `ssh,read,write` | Only for the `txpower` fallback: `/user set agri-hub group=agri-hub-rw` |

RouterOS cannot limit a user to some commands, so `write` lets the user change any setting. Keep `agri-hub-ro` unless the fallback runs. The user logs in only from 192.168.50.1 (`address=`), with the key; the password from `--user-password-file` is never used by the scripts.

## What the script sets

| Area | Setting |
|---|---|
| LAN | `bridge-lan` with ether2 to ether4 and wlan1, 192.168.50.254/24 |
| Wi-Fi | `ap-bridge`, 2.4 GHz `2ghz-g/n`, 20 MHz, fixed frequency, WPA2-PSK with AES-CCM only, WPS disabled, country turkey |
| DHCP | Pool .100 to .150, lease 1 d, gateway .254, DNS 1.1.1.1, NTP 192.168.50.1; static leases for N1 and N2 outside the pool |
| WAN | DHCP client on ether1, masquerade |
| Firewall | Input: established and related, ICMP, SSH and Winbox from the LAN, DHCP; everything else dropped. Forward: only 192.168.50.1 to the WAN, the nodes have no internet; nothing from the WAN |
| Services | telnet, ftp, www, www-ssl, api, api-ssl off; ssh and winbox only from 192.168.50.0/24; neighbour discovery, MAC server, bandwidth server, DNS server, UPnP, SOCKS off; IPv6 off |
| Time | NTP client of the hub, 192.168.50.1 |
