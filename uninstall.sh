#!/bin/zsh
PLIST="$HOME/Library/LaunchAgents/com.flightdeals.daemon.plist"
launchctl unload "$PLIST" 2>/dev/null && rm -f "$PLIST"
echo "已停止並移除常駐服務（資料保留在 data/）"
