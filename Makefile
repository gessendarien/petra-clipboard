PREFIX ?= /usr/local
APP_ID ?= io.github.gessendarien.petra-clipboard

.PHONY: all install

all:

install:
	install -Dm755 petra.sh "$(DESTDIR)$(PREFIX)/bin/petra"
	install -d "$(DESTDIR)$(PREFIX)/share/petra"
	cp -r src icons global-version.txt "$(DESTDIR)$(PREFIX)/share/petra/"
	find "$(DESTDIR)$(PREFIX)/share/petra" -name '__pycache__' -type d -exec rm -rf {} +
	install -Dm644 "$(APP_ID).desktop" -t "$(DESTDIR)$(PREFIX)/share/applications/"
	install -Dm644 "$(APP_ID).metainfo.xml" -t "$(DESTDIR)$(PREFIX)/share/metainfo/"
	install -Dm644 icons/petra-512.png "$(DESTDIR)$(PREFIX)/share/icons/hicolor/512x512/apps/$(APP_ID).png"
