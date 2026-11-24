# Octo-APK

Simple GTK package manager front-end for apk (Alpine Linux).

![screenshot](screenshots/main.png)

## Requirements
Alpine Linux, Python 3, GTK 3, PyGObject, doas:

    doas apk add py3-gobject3 gtk+3.0

## Install

### Quick way:

Clone git repository (or manually download as a zip).
Then go into its directory and install:

    doas sh install.sh

### Via package (recommended on Alpine): see packaging/APKBUILD.

    doas apk add alpine-sdk  
    
## Uninstall
    doas sh uninstall.sh
