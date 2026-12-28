#!/bin/bash
# 安装为当前用户的开机自启服务。在 Ubuntu 桌面机上运行，不需要 sudo。
set -euo pipefail
dir="$(cd "$(dirname "$0")" && pwd)"
unit=~/.config/systemd/user/share-clipboard.service
mkdir -p "$(dirname "$unit")"
cat > "$unit" <<UNIT
[Unit]
Description=Ubuntu / iOS shared clipboard
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=/usr/bin/python3 "$dir/share_clipboard.py" serve
Environment=GDK_BACKEND=x11
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target
UNIT
systemctl --user daemon-reload
systemctl --user enable share-clipboard.service
systemctl --user restart share-clipboard.service
sleep 2
systemctl --user --no-pager status share-clipboard.service | head -5
echo
/usr/bin/python3 "$dir/share_clipboard.py" url
