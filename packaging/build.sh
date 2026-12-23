#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
chmod 0755 "$root"
install -d "$root/DEBIAN" "$root/usr/lib/omv-browser-terminal" \
  "$root/usr/share/openmediavault/engined/rpc" \
  "$root/usr/share/openmediavault/workbench/"{component.d,route.d,navigation.d} \
  "$root/var/www/openmediavault/omv-browser-terminal" \
  "$root/usr/lib/systemd/system" "$root/usr/share/doc/openmediavault-browser-terminal"
install -m 0644 src/{daemon,session,ipc,store}.py "$root/usr/lib/omv-browser-terminal/"
install -m 0644 src/browserterminal.inc "$root/usr/share/openmediavault/engined/rpc/browserterminal.inc"
cp -R web/. "$root/var/www/openmediavault/omv-browser-terminal/"
install -m 0644 packaging/omv-browser-terminal*.service "$root/usr/lib/systemd/system/"
install -m 0644 packaging/control "$root/DEBIAN/control"
for script in postinst prerm postrm; do
  install -m 0755 "packaging/$script" "$root/DEBIAN/$script"
done
install -m 0644 README.md "$root/usr/share/doc/openmediavault-browser-terminal/README.md"
install -m 0644 INSTALL-HE.md "$root/usr/share/doc/openmediavault-browser-terminal/INSTALL-HE.md"
base="$root/usr/share/openmediavault/workbench"
cat > "$base/component.d/omv-services-browser-terminal-launch-page.yaml" <<'YAML'
version: "1.0"
type: component
data:
  name: omv-services-browser-terminal-launch-page
  type: textPage
  config:
    contentFormat: html
    request:
      service: BrowserTerminal
      get:
        method: getLaunch
YAML
cat > "$base/route.d/services.browser-terminal.yaml" <<'YAML'
version: "1.0"
type: route
data:
  url: "/services/browser-terminal"
  title: _("Browser Terminal")
  component: omv-services-browser-terminal-launch-page
YAML
cat > "$base/navigation.d/services.browser-terminal.yaml" <<'YAML'
version: "1.0"
type: navigation-item
data:
  path: "services.browser-terminal"
  text: _("Browser Terminal")
  icon: "mdi:console"
  url: "/services/browser-terminal"
  permissions:
    role:
      - admin
YAML
find "$root/var/www" -type d -exec chmod 0755 {} +
find "$root/var/www" -type f -exec chmod 0644 {} +
mkdir -p dist
version="$(sed -n 's/^Version: //p' packaging/control)"
dpkg-deb --root-owner-group --build "$root" "dist/openmediavault-browser-terminal_${version}_all.deb"
