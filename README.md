# !!! DISCLAIMER !!!

This GUI package manager was made for my personal usage, it is rough and not that user-fiendly, but it works. Use at your own risk!

# Octo-APK

Simple GTK package manager front-end for apk (Alpine Linux).

![screenshot](screenshots/main.png)

## Requirements
Alpine Linux, Python 3, GTK 3, PyGObject, doas:

    doas apk add py3-gobject3 gtk+3.0

## Installing / Uninstalling

Clone git repository (or manually download as a zip).
Then go into its directory and run below to install:

    doas sh install.sh

In order to remove it, run the following:

    doas sh uninstall.sh
    
