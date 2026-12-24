#!/bin/sh
# Offline preview build. Reads maintenance/source, writes only toolchain/builds/ui67-preview and preview-dist.
set -e
cd "$(dirname "$0")/../../.."
D=maintenance/records/ui67_20261224_001; B=maintenance/toolchain/builds/ui67-preview; N="$(pwd -W)/maintenance/toolchain"
rm -rf "$B"; mkdir -p "$B"; cp -r maintenance/source/dashboard "$B/dashboard"
cp $D/overview.tsx $D/overview.css "$B/dashboard/src/"
C:/Python311/python.exe -I -B -X utf8 $D/patch.py "$B/dashboard/src/main.tsx"
cd "$B/dashboard"; "$N/node.exe" "$N/node_modules/typescript/bin/tsc" --noEmit; "$N/node.exe" "$N/node_modules/vite/bin/vite.js" build
cd - >/dev/null; rm -rf $D/preview-dist; cp -r "$B/dashboard/dist" $D/preview-dist
