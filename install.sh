#!/bin/sh
set -e

PREFIX="${PREFIX:-/usr}"

install -Dm755 octo-apk.py "$PREFIX"/bin/octo-apk
install -Dm644 octo-apk.desktop \
	"$PREFIX"/share/applications/octo-apk.desktop

if [ -f octo-apk.png ]; then
	install -Dm644 octo-apk.png \
		"$PREFIX"/share/icons/hicolor/128x128/apps/octo-apk.png
fi

echo "Installed. Run 'octo-apk' or use your application menu."
echo "Dependencies (if missing): doas apk add py3-gobject3 gtk+3.0"
