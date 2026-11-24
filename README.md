# Octo-APK

Simple GTK package manager front-end for apk (Alpine Linux).

![screenshot](screenshots/main.png)

## Requirements
Alpine Linux, Python 3, GTK 3, PyGObject, doas:
    doas apk add py3-gobject3 gtk+3.0

## Install
    doas apk add alpine-sdk   # or: git clone + install.sh
Quick way:
    doas sh install.sh
Or via package (recommended on Alpine): see packaging/APKBUILD.

## Uninstall
    doas sh uninstall.sh
