PREFIX ?= /usr

install:
	install -Dm755 octo-apk.py $(DESTDIR)$(PREFIX)/bin/octo-apk
	install -Dm644 octo-apk.desktop $(DESTDIR)$(PREFIX)/share/applications/octo-apk.desktop
	if [ -f octo-apk.png ]; then \
		install -Dm644 octo-apk.png $(DESTDIR)$(PREFIX)/share/icons/hicolor/128x128/apps/octo-apk.png; \
	fi

uninstall:
	rm -f $(DESTDIR)$(PREFIX)/bin/octo-apk
	rm -f $(DESTDIR)$(PREFIX)/share/applications/octo-apk.desktop
	rm -f $(DESTDIR)$(PREFIX)/share/icons/hicolor/128x128/apps/octo-apk.png

.PHONY: install uninstall
