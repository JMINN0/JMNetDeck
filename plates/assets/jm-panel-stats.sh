#!/bin/bash
# jm-panel-stats: 面板用的一次性状态采集（只读，输出单个 JSON）
HOST=$(hostname)
UP=$(cut -d. -f1 /proc/uptime)
LOAD=$(cut -d' ' -f1-3 /proc/loadavg)
CPUS=$(nproc)
read MT MU MA <<< $(free -m | awk 'NR==2{print $2, $3, $7}')
read DT DU DA <<< $(df -m / | awk 'NR==2{print $2, $3, $4}')
DP=$(df -P / | awk 'NR==2{gsub("%","",$5); print $5}')
IFACE=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $5; exit}')
if [ -z "$IFACE" ]; then IFACE=$(ls /sys/class/net | grep -v lo | head -1); fi
read RX TX <<< $(awk -v i="$IFACE" '$0 ~ i":" {gsub(":"," "); print $2, $10}' /proc/net/dev)
SBOX=$(systemctl is-active sing-box 2>/dev/null)
NGX=$(systemctl is-active nginx 2>/dev/null)
F2B=$(systemctl is-active fail2ban 2>/dev/null)
SSHD=$(systemctl is-active ssh 2>/dev/null)
B_SSHD=$(fail2ban-client status sshd 2>/dev/null | sed -n 's/.*Currently banned:[[:space:]]*//p' | head -1)
T_BAN=$(fail2ban-client banned 2>/dev/null | grep -o "'[0-9.]*'" | sort -u | wc -l)
SSHN=$(ss -Htn state established '( sport = :22 )' 2>/dev/null | wc -l)
LISTEN=$(ss -Htln 2>/dev/null | awk '{print $4}' | sed 's/.*://' | sort -un | tr '\n' ',' | sed 's/,$//')
SUBF=$(ls /var/www/sub/*/status.json 2>/dev/null | head -1)
if [ -n "$SUBF" ]; then SUB=$(tr -d '\n' < "$SUBF"); else SUB="{}"; fi
printf '{"host":"%s","uptime_s":%s,"load":"%s","cpu_count":%s,"mem":{"total_mb":%s,"used_mb":%s,"avail_mb":%s},"disk":{"total_mb":%s,"used_mb":%s,"avail_mb":%s,"pct":%s},"net":{"iface":"%s","rx_bytes":%s,"tx_bytes":%s},"services":{"sing-box":"%s","nginx":"%s","fail2ban":"%s","sshd":"%s"},"f2b":{"sshd":%s,"unique_banned":%s},"ssh_sessions":%s,"listeners":"%s","sub":%s,"ts":%s}\n' "$HOST" "$UP" "$LOAD" "$CPUS" "$MT" "$MU" "$MA" "$DT" "$DU" "$DA" "$DP" "$IFACE" "${RX:-0}" "${TX:-0}" "$SBOX" "$NGX" "$F2B" "$SSHD" "${B_SSHD:-0}" "${T_BAN:-0}" "${SSHN:-0}" "$LISTEN" "$SUB" "$(date +%s)"
